import contextlib
from datetime import datetime, timezone
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "clean-worktrees"
LOADER = importlib.machinery.SourceFileLoader("clean_worktrees", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
cleanup = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = cleanup
LOADER.exec_module(cleanup)

OLD_DATE = "2001-01-01T00:00:00+00:00"


class CleanWorktreesTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp).resolve()
        self.origin = self.root / "origin.git"
        self.primary = self.root / "primary"
        self.thread = self.root / "thread"
        self.git(self.root, "init", "--bare", "--initial-branch=main", self.origin)
        self.git(self.root, "clone", self.origin, self.primary)
        (self.primary / ".gitignore").write_text(
            "/template/\n/build/\n/private/\n/.supervisor/\n__pycache__/\n/apps/shaft/build/\n"
        )
        self.git(self.primary, "add", ".gitignore")
        self.commit(self.primary)
        self.git(self.primary, "branch", "template")
        self.git(self.primary, "push", "origin", "main", "template")
        self.git(self.primary, "worktree", "add", "-b", "thread", self.thread)
        self.gh = self.enterContext(patch.object(cleanup, "merged_prs", return_value={}))

    def git(self, cwd, *args, env=None):
        return subprocess.check_output(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *map(str, args)],
            cwd=cwd,
            env=env,
            text=True,
            stderr=subprocess.PIPE,
        ).strip()

    def commit(self, path, date=OLD_DATE):
        self.git(path, "commit", "--allow-empty", "-m", "test commit",
                 env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})

    def age_index(self, path, hours=48):
        index = self.git(path, "rev-parse", "--git-path", "index")
        timestamp = time.time() - hours * 3600
        os.utime(path / index, (timestamp, timestamp))

    def nested(self, *args):
        path = self.thread / "template"
        self.git(self.thread, "worktree", "add", *args, path, "origin/template")
        return path

    def run_cleanup(self, *args, cwd=None, expected_exit=0):
        previous = Path.cwd()
        output = io.StringIO()
        try:
            os.chdir(cwd or self.primary)
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                result = cleanup.main(list(args))
        finally:
            os.chdir(previous)
        self.assertEqual(result, expected_exit, output.getvalue())
        return output.getvalue()

    def assert_kept(self, output, reason):
        self.assertIn("KEPT", output)
        self.assertIn(reason, output)
        self.assertTrue(self.thread.is_dir())
        self.assertIn("thread", self.git(self.primary, "branch", "--list", "thread"))

    def test_idle_merged_worktree_and_nested_branch_are_removed(self):
        nested = self.nested("-b", "thread-template")
        for root, name in (
            (self.thread, ".supervisor/x"),
            (self.thread, "apps/shaft/build/x"),
            (nested, "supervisor/__pycache__/a.pyc"),
        ):
            path = root / name
            path.parent.mkdir(parents=True)
            path.touch()
        self.age_index(self.thread)
        sha = self.git(self.thread, "rev-parse", "HEAD")
        output = self.run_cleanup("--apply")
        self.assertIn("REMOVED", output)
        self.assertIn("MB freed", output)
        self.assertFalse(nested.exists())
        self.assertFalse(self.thread.exists())
        self.assertEqual(self.git(self.primary, "branch", "--list", "thread*"), "")
        listed = self.git(self.primary, "worktree", "list", "--porcelain")
        self.assertNotIn(str(self.thread), listed)
        self.assertEqual(
            (self.primary / ".git" / "deleted-branches.log").read_text().splitlines(),
            [f"thread-template {sha}", f"thread {sha}"],
        )
        self.assertNotIn("REMOVED", self.run_cleanup("--apply"))

    def test_fresh_worktree_at_origin_main_is_kept(self):
        self.assert_kept(self.run_cleanup("--apply"), "idle only")

    def test_recent_tip_keeps_worktree_with_old_index(self):
        date = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.commit(self.thread, date=date)
        self.git(self.thread, "push", "origin", "thread:main")
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply"), "idle only")

    def test_dirty_worktree_is_kept(self):
        self.age_index(self.thread)
        (self.thread / "scratch").write_text("untracked")
        self.assert_kept(self.run_cleanup("--apply"), "dirty: 1 files")

    def test_ignored_private_notes_keep_clean_worktree(self):
        notes = self.thread / "private" / "notes.md"
        notes.parent.mkdir()
        notes.write_text("design notes")
        self.assertEqual(self.git(self.thread, "status", "--porcelain"), "")
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--no-fetch"), "ignored files: private/")
        self.assert_kept(self.run_cleanup("--apply"), "ignored files: private/")
        self.assertEqual(notes.read_text(), "design notes")

    def test_ignored_private_notes_in_nested_template_keep_parent(self):
        nested = self.nested("--detach")
        notes = nested / "private" / "notes.md"
        notes.parent.mkdir()
        notes.write_text("design notes")
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply"), "template: ignored files: private/")
        self.assertEqual(notes.read_text(), "design notes")

    def test_ignored_file_created_during_apply_blocks_removal(self):
        self.age_index(self.thread)
        notes = self.thread / "private" / "notes.md"
        run = cleanup.run

        def write_before_removal(*args, **kwargs):
            if args[0] == "du":
                notes.parent.mkdir()
                notes.write_text("design notes")
            return run(*args, **kwargs)

        with patch.object(cleanup, "run", side_effect=write_before_removal):
            output = self.run_cleanup("--apply", expected_exit=1)
        self.assert_kept(output, "changed before removal (ignored files: private/)")
        self.assertEqual(notes.read_text(), "design notes")

    def test_unmerged_worktree_is_kept_when_gh_fails(self):
        self.commit(self.thread)
        self.age_index(self.thread)
        self.gh.side_effect = cleanup.PRLookupError("gh lookup failed")
        output = self.run_cleanup("--apply")
        self.assert_kept(output, "unmerged: 1 commits not on origin/main")
        self.assertIn("gh lookup failed", output)
        self.gh.assert_called_once_with("thread")

    def test_keep_marker_keeps_worktree(self):
        (self.thread / ".keep-worktree").touch()
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply"), "keep marker")

    def test_dirty_nested_template_keeps_parent(self):
        nested = self.nested("--detach")
        (nested / "scratch").write_text("untracked")
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply"), "template dirty")
        self.assertTrue(nested.is_dir())

    def test_aliased_nested_template_keeps_parent_and_primary_template(self):
        primary_template = self.primary / "template"
        self.git(self.primary, "worktree", "add", "--detach", "template")
        nested = self.nested("--detach")
        admin = self.primary / ".git" / "worktrees" / "template"
        (nested / ".git").write_text(f"gitdir: {admin}\n")
        before = self.git(self.primary, "worktree", "list", "--porcelain")
        self.assertIn(f"worktree {primary_template}", before.splitlines())
        tip = self.git(self.primary, "rev-parse", "refs/heads/template")
        self.age_index(self.thread)

        output = self.run_cleanup("--apply", "--branches")

        self.assertIn(f"  KEPT {self.thread} (registration mismatch)", output)
        self.assertEqual(self.git(self.primary, "worktree", "list", "--porcelain"), before)
        self.assertEqual(self.git(self.primary, "rev-parse", "refs/heads/template"), tip)
        self.assertTrue(nested.is_dir())

    def test_registration_changed_after_assessment_keeps_worktree(self):
        primary_template = self.primary / "template"
        self.git(self.primary, "worktree", "add", "--detach", primary_template)
        admin = self.primary / ".git" / "worktrees" / "template"
        self.age_index(self.thread)
        run = cleanup.run

        def alias_before_removal(*args, **kwargs):
            if args[0] == "du":
                (self.thread / ".git").write_text(f"gitdir: {admin}\n")
            return run(*args, **kwargs)

        with patch.object(cleanup, "run", side_effect=alias_before_removal):
            output = self.run_cleanup("--apply", expected_exit=1)
        self.assertIn(f"  KEPT {self.thread} (registration mismatch)", output)
        self.assertTrue(self.thread.is_dir())
        listed = self.git(self.primary, "worktree", "list", "--porcelain")
        self.assertIn(f"worktree {primary_template}", listed.splitlines())

    def test_cleanup_stops_when_protected_registration_disappears(self):
        nested = self.nested("--detach")
        protected = self.primary / "template"
        self.git(self.primary, "worktree", "add", "--detach", protected)
        self.git(self.primary, "branch", "idle")
        self.age_index(self.thread)
        git = cleanup.git

        def remove_protected_with_nested(*args, **kwargs):
            result = git(*args, **kwargs)
            if args == ("worktree", "remove", "--force", str(nested)):
                self.git(self.primary, "worktree", "remove", "--force", protected)
            return result

        with patch.object(cleanup, "git", side_effect=remove_protected_with_nested):
            output = self.run_cleanup("--apply", "--branches", expected_exit=1)
        self.assertIn(f"protected worktree disappeared: {protected}", output)
        self.assertFalse(nested.exists())
        self.assertTrue(self.thread.is_dir())
        self.assertEqual(self.git(self.primary, "branch", "--list", "idle"), "idle")

    def test_unmerged_nested_template_keeps_parent(self):
        nested = self.nested("--detach")
        self.commit(nested)
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply"), "template unmerged")
        self.assertTrue(nested.is_dir())

    def test_current_directory_keeps_worktree(self):
        self.age_index(self.thread)
        build = self.thread / "build"
        build.mkdir()
        self.assert_kept(self.run_cleanup("--apply", cwd=build), "current dir")

    def test_explicit_keep_nested_template_keeps_parent(self):
        nested = self.nested("--detach")
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply", "--keep", str(nested)), "template: --keep")
        self.assertTrue(nested.is_dir())

    def test_locked_nested_template_keeps_parent(self):
        nested = self.nested("--detach")
        self.git(self.primary, "worktree", "lock", nested)
        self.age_index(self.thread)
        self.assert_kept(self.run_cleanup("--apply"), "template: locked")

    def test_dry_run_changes_nothing(self):
        self.age_index(self.thread)
        before = self.git(self.primary, "worktree", "list", "--porcelain")
        self.assertIn("REMOVABLE", self.run_cleanup("--no-fetch", "--branches"))
        self.assertEqual(self.git(self.primary, "worktree", "list", "--porcelain"), before)
        self.assertIn("thread", self.git(self.primary, "branch", "--list", "thread"))
        self.assertFalse((self.primary / ".git" / "deleted-branches.log").exists())

    def test_matching_pr_is_removable_without_idle_wait(self):
        self.commit(self.thread)
        sha = self.git(self.thread, "rev-parse", "HEAD")
        self.gh.return_value = {sha: 42}
        other = self.root / "other"
        self.git(self.primary, "worktree", "add", "--detach", other)
        self.assertIn("MERGED PR #42", self.run_cleanup("--apply", cwd=other))
        self.assertFalse(self.thread.exists())
        self.assertTrue(other.is_dir())
        self.gh.assert_called_once_with("thread")

    def test_branch_sweep_checks_tip_age_and_pr_head(self):
        self.git(self.primary, "branch", "idle")
        self.git(self.primary, "branch", "instance/example")
        self.git(self.primary, "branch", "checked-out")
        self.git(self.primary, "worktree", "add", self.root / "other", "checked-out")
        self.git(self.primary, "switch", "-c", "old-pr")
        self.commit(self.primary)
        pr_tip = self.git(self.primary, "rev-parse", "HEAD")
        self.git(self.primary, "branch", "wrong-pr")
        self.git(self.primary, "switch", "main")
        self.git(self.primary, "switch", "-c", "recent")
        self.commit(self.primary, date=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.git(self.primary, "push", "origin", "recent:main")
        self.git(self.primary, "switch", "main")
        self.gh.side_effect = lambda branch: {
            "old-pr": {pr_tip: 42},
            "wrong-pr": {"different-head": 43},
        }.get(branch, {})
        self.run_cleanup("--apply", "--branches")
        remaining = self.git(self.primary, "for-each-ref", "--format=%(refname:short)", "refs/heads")
        self.assertEqual(remaining.splitlines(), [
            "checked-out", "instance/example", "main", "recent", "template", "thread", "wrong-pr",
        ])
        main_tip = self.git(self.primary, "rev-parse", "main")
        self.assertEqual(
            (self.primary / ".git" / "deleted-branches.log").read_text().splitlines(),
            [f"idle {main_tip}", f"old-pr {pr_tip}"],
        )

    def test_branch_sweep_preserves_unchecked_template_ancestor(self):
        tip = self.git(self.primary, "rev-parse", "refs/heads/template")
        self.git(self.primary, "branch", "idle", tip)
        self.commit(self.thread)
        self.git(self.thread, "push", "origin", "thread:template")
        self.assertNotEqual(self.git(self.primary, "rev-parse", "origin/template"), tip)
        self.git(self.primary, "merge-base", "--is-ancestor", tip, "origin/template")
        listed = self.git(self.primary, "worktree", "list", "--porcelain")
        self.assertNotIn("branch refs/heads/template", listed.splitlines())

        self.run_cleanup("--apply", "--branches")

        self.assertEqual(self.git(self.primary, "rev-parse", "refs/heads/template"), tip)
        self.assertEqual(self.git(self.primary, "branch", "--list", "idle"), "")
