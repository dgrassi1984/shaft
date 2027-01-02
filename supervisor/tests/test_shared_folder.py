"""The operator's folders an instance may read (shaft share): read-only unless he lets it write there too, never SHAFT's own state, kept when other
per-instance settings change (the operator, 2026-10-13: shaft asked for "a clearly scoped folder"), and as many as the
operator likes, each seen as shared/<label>/ (the operator, 2026-12-02: "un numero a piacere di cartelle")."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import core, sandbox

PROJECT = Path(__file__).resolve().parents[2]
TEMPLATE = PROJECT / "template"
HOME = Path(os.path.expanduser("~")).resolve()


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.sup = Path(tempfile.mkdtemp(prefix="shaft-sup-"))
        self.addCleanup(shutil.rmtree, self.sup, True)
        self.folder = Path(tempfile.mkdtemp(prefix="shaft-shared-")).resolve()
        self.addCleanup(shutil.rmtree, self.folder, True)
        p = mock.patch.object(core, "SUP_DIR", self.sup)
        p.start()
        self.addCleanup(p.stop)

    def test_other_settings_do_not_wipe_the_grant(self):
        # Regression: _save_tools rewrote tools/<name>.json with only its own keys, so switching a tool would
        # silently drop the shared folder.
        core.add_shared_folder("shaft", self.folder)
        core.set_tool("shaft", "delegate_coding", on=False)
        self.assertEqual(list(core.shared_folders("shaft").values()), [self.folder])
        self.assertEqual(core.disabled_tools("shaft"), {"delegate_coding"})
        core.remove_shared_folder("shaft")
        self.assertEqual(core.shared_folders("shaft"), {})
        self.assertEqual(core.disabled_tools("shaft"), {"delegate_coding"})   # and removing it keeps the rest
        self.assertNotIn("shared", json.loads((self.sup / "tools" / "shaft.json").read_text()))

    def test_other_settings_do_not_wipe_the_mail_grant(self):
        # The same class of bug for the mail grant: every setter must keep the keys it does not own.
        grant = [{"account": "work", "label": "AssistantAccess"}]
        core.set_mail_grants("shaft", grant)
        core.set_tool("shaft", "delegate_coding", on=False)
        core.add_shared_folder("shaft", self.folder)
        core.remove_shared_folder("shaft")
        core.set_tool("shaft", "delegate_coding", on=True)
        self.assertEqual(core.mail_grants("shaft"), grant)
        core.set_mail_grants("shaft", [])
        self.assertEqual(core.disabled_tools("shaft"), set())
        self.assertNotIn("mail", json.loads((self.sup / "tools" / "shaft.json").read_text()))
        core.set_mail_grants("shaft", grant)
        core.add_shared_folder("shaft", self.folder)
        core.set_mail_grants("shaft", [])
        self.assertEqual(list(core.shared_folders("shaft").values()), [self.folder])   # and clearing mail keeps the folder

    def test_many_folders_each_with_a_label(self):
        """Regression for one folder only: a second grant replaced the first. Now each adds; a name taken already gets
        -2; removing one (by path or label) keeps the others; an already shared folder is not added twice."""
        a, b, c = (self.folder / "x" / "Notes", self.folder / "y" / "Notes", self.folder / "Docs")
        for d in (a, b, c):
            d.mkdir(parents=True)
        for d in (a, b, c, a):
            core.add_shared_folder("shaft", d)
        self.assertEqual(core.shared_folders("shaft"), {"Notes": a, "Notes-2": b, "Docs": c})
        self.assertEqual(core.remove_shared_folder("shaft", "Notes"), [a])   # a label: only that one, not b too
        self.assertEqual(core.remove_shared_folder("shaft", str(c)), [c])
        # Regression (review, 2026-12-02): labels were worked out from the list each time, so removing Notes renamed
        # Notes-2 to Notes and a saved shared/Notes/… path read another folder's file. Each keeps its own label.
        self.assertEqual(core.shared_folders("shaft"), {"Notes-2": b})
        core.add_shared_folder("shaft", a)
        self.assertEqual(core.shared_folders("shaft"), {"Notes-2": b, "Notes": a})
        with self.assertRaises(ValueError) as e:
            core.remove_shared_folder("shaft", str(c))
        self.assertIn("Notes-2", str(e.exception))   # says which are shared

    def test_a_grant_written_before_many_folders_still_reads(self):
        (self.sup / "tools").mkdir()
        (self.sup / "tools" / "shaft.json").write_text(json.dumps({"shared": str(self.folder)}))
        self.assertEqual(core.shared_folders("shaft"), {self.folder.name: self.folder})
        other = self.folder / "more"
        other.mkdir()
        core.add_shared_folder("shaft", other)
        self.assertEqual(json.loads((self.sup / "tools" / "shaft.json").read_text())["shared"],
                         [{"path": str(self.folder), "label": self.folder.name}, {"path": str(other), "label": "more"}])

    def test_a_folder_gone_can_still_be_removed_by_its_old_path(self):
        gone = self.folder / "gone"
        gone.mkdir()
        core.add_shared_folder("shaft", gone)
        gone.rmdir()
        self.assertEqual(core.remove_shared_folder("shaft", str(gone)), [gone])

    def test_a_change_made_meanwhile_is_never_written_over(self):
        """Regression (review, 2026-12-02): add/remove read the list, then wrote it under a check of a separate read,
        so a folder revoked in between could come back. Now the read and the write are one step under the lock: with
        one writer adding C while another adds and revokes B, the end is always A and C."""
        import threading
        a, b, c = self.folder / "a", self.folder / "b", self.folder / "c"
        for d in (a, b, c):
            d.mkdir()
        for _ in range(20):
            core.remove_shared_folder("shaft")
            core.add_shared_folder("shaft", a)
            one = threading.Thread(target=core.add_shared_folder, args=("shaft", c))
            two = threading.Thread(target=lambda: (core.add_shared_folder("shaft", b),
                                                   core.remove_shared_folder("shaft", str(b))))
            one.start(), two.start()
            one.join(), two.join()
            self.assertEqual(sorted(core.shared_folders("shaft").values()), [a, c])

    def test_per_instance(self):
        core.add_shared_folder("shaft", self.folder)
        self.assertEqual(core.shared_folders("wisp"), {})

    def test_shaft_state_is_never_shared(self):
        for bad in (core.PROJECT, core.PROJECT / "instances", core.PROJECT / "supervisor", core.SUP_DIR, HOME,
                    HOME / "Library" / "Application Support" / "SHAFT"):
            if bad.is_dir():
                with self.assertRaises(ValueError, msg=str(bad)):
                    core.add_shared_folder("shaft", bad)
        with self.assertRaises(ValueError):
            core.add_shared_folder("shaft", self.folder / "missing")
        self.assertEqual(core.shared_folders("shaft"), {})

    def test_broker_carries_it_for_the_instance_and_replays_never_for_the_battery(self):
        from supervisor.broker import Broker
        core.add_shared_folder("shaft", self.folder)
        want = {self.folder.name: self.folder}
        self.assertEqual(Broker("shaft", self.sup, {}, self.sup / "b.log").shared, want)
        battery = Broker("shaft-battery", self.sup, {}, self.sup / "b.log", root=self.sup / "ctrl")
        self.assertEqual(battery.shared, {})
        replay = Broker("shaft", self.sup, {}, self.sup / "b.log", root=self.sup / "copy", share=True)
        self.assertEqual(replay.shared, want)

    def test_a_folder_gone_since_the_grant_is_left_out_and_logged(self):
        from supervisor.broker import Broker
        kept = Path(tempfile.mkdtemp(prefix="shaft-kept-")).resolve()
        self.addCleanup(shutil.rmtree, kept, True)
        core.add_shared_folder("shaft", self.folder)
        core.add_shared_folder("shaft", kept)
        shutil.rmtree(self.folder)
        with mock.patch.object(core, "log") as log:
            self.assertEqual(Broker("shaft", self.sup, {}, self.sup / "b.log").shared, {kept.name: kept})
        self.assertIn("left out of this run", log.call_args[0][0])

    def test_agent_command_passes_it_to_sandbox_and_environment(self):
        from supervisor import runner
        from supervisor.broker import Broker
        other = Path(tempfile.mkdtemp(prefix="shaft-other-")).resolve()
        self.addCleanup(shutil.rmtree, other, True)
        core.add_shared_folder("shaft", self.folder)
        core.add_shared_folder("shaft", other)
        b = Broker("shaft", self.sup, {}, self.sup / "b.log")
        b.start()
        self.addCleanup(b.stop)
        root = self.sup / "inst"
        root.mkdir()
        _, env = runner.agent_command(root, b, ["live"], self.sup / "p.sb", [8780], {})
        self.assertEqual(json.loads(env["SHAFT_SHARED"]), {self.folder.name: str(self.folder), other.name: str(other)})
        for folder in (self.folder, other):
            self.assertIn(f'(allow file-read* (subpath "{folder}"))', (self.sup / "p.sb").read_text())
        core.remove_shared_folder("shaft", str(other))
        one = Broker("shaft", self.sup, {}, self.sup / "b.log")
        # One folder under its own name goes as a bare path: an instance whose template predates many folders still
        # reads it (review, 2026-12-02), and a newer template labels it the same.
        self.assertEqual(one.shared_env(), str(self.folder))
        core.remove_shared_folder("shaft")
        b = Broker("shaft", self.sup, {}, self.sup / "b.log")
        b.start()
        self.addCleanup(b.stop)
        _, env = runner.agent_command(root, b, ["live"], self.sup / "p.sb", [8780], {})
        self.assertNotIn("SHAFT_SHARED", env)
        self.assertNotIn(str(self.folder), (self.sup / "p.sb").read_text())

    def test_write_is_chosen_per_folder_and_off_by_default(self):
        a, b = self.folder / "a", self.folder / "b"
        a.mkdir(), b.mkdir()
        core.add_shared_folder("shaft", a)
        core.add_shared_folder("shaft", b, write=True)
        self.assertEqual(core.shared_writable("shaft"), {"b"})
        core.add_shared_folder("shaft", b)                 # shared again with no choice (the composer): it keeps its own
        self.assertEqual(core.shared_writable("shaft"), {"b"})
        core.add_shared_folder("shaft", a, write=True)
        core.add_shared_folder("shaft", b, write=False)
        self.assertEqual(core.shared_writable("shaft"), {"a"})
        self.assertEqual(core.shared_folders("shaft"), {"a": a, "b": b})   # and neither label moved
        self.assertEqual(core.tool_access("shaft"), (set(), {"a": a, "b": b}, {"a"}))

    def test_only_true_in_the_settings_file_is_write(self):
        (self.sup / "tools").mkdir()
        for value in (None, 1, "true", "yes", []):
            (self.sup / "tools" / "shaft.json").write_text(json.dumps(
                {"shared": [{"path": str(self.folder), "label": "x", "write": value}]}))
            self.assertEqual(core.shared_writable("shaft"), set(), value)

    def test_write_is_refused_where_this_mac_runs_or_obeys_files(self):
        home = self.folder / "home"
        bad = [home / p for p in (".ssh", "Library/LaunchAgents", "Applications", "bin", "code/.git/hooks",
                                    "Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents",
                                    "Library/Mobile Documents/com~apple~Automator")]
        bad.append(home / "Library/Mobile Documents")       # all of them at once
        good = [home / p for p in ("Documents/x", "Library/Mobile Documents/com~apple~CloudDocs/x", "Library/CloudStorage/d",
                                     "Library/Mobile Documents/iCloud~com~example~notes/Documents")]
        for d in bad + good:
            d.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(core, "HOME", home):
            for d in bad:
                with self.assertRaises(ValueError, msg=str(d)):
                    core.add_shared_folder("shaft", d, write=True)
                self.assertEqual(core.shared_folders("shaft"), {})
            for d in good:
                core.add_shared_folder("shaft", d, write=True)
            core.add_shared_folder("shaft", bad[0])        # reading it is the operator's choice, as before
            with self.assertRaises(ValueError):
                core.add_shared_folder("shaft", bad[0], write=True)
            self.assertNotIn(".ssh", core.shared_writable("shaft"))

    def test_outside_the_home_only_named_places_are_written(self):
        """/etc is /private/etc: a list of the first names to refuse let it through (2027-01-02)."""
        for refused in ("/", "/etc", "/private", "/private/etc", "/private/etc/pam.d", "/private/var", "/var/db", "/tmp", "/private/tmp",
                        "/cores", "/Volumes", "/Users", "/Library/LaunchDaemons", "/System", "/usr/local/bin", "/opt/homebrew", "/dev"):
            with self.subTest(refused), self.assertRaises(ValueError) as e:
                core.check_shared_write(core._on_disk(refused))
            self.assertIn("can only be shared read-only", str(e.exception))
        with self.assertRaises(ValueError):
            core.check_shared_write(core._on_disk(tempfile.gettempdir()))      # itself: every program's temporary files
        for allowed in ("/Volumes/Disk", "/Volumes/Disk/Work", "/Users/Shared/Work", str(self.folder)):
            with self.subTest(allowed):
                core.check_shared_write(core._on_disk(allowed))

    def test_a_folder_that_holds_what_programs_obey_is_not_written(self):
        """Denying writes on `.git` alone let an instance move the project out to its own folder, change .git/config and
        move it back: the operator's next git command ran what it had written (2027-01-02)."""
        for n, item in enumerate((*core.OBEYED_NAMES, ".GIT")):
            deep = self.folder / str(n) / "a" / "project"
            deep.mkdir(parents=True)
            (deep / item).write_text("x") if item in (".envrc", ".mcp.json", ".svn") else (deep / item).mkdir()
            with self.assertRaises(ValueError) as refused:
                core.add_shared_folder("shaft", self.folder / str(n), write=True)
            self.assertIn(str(deep / item), str(refused.exception))      # says which item
            core.add_shared_folder("shaft", self.folder / str(n))        # reading it is fine
        plain = self.folder / "plain"
        plain.mkdir()
        (plain / ".gitignore").write_text("x")
        (plain / "link").symlink_to(self.folder / "0")                   # not in it: what is written there is refused
        core.add_shared_folder("shaft", plain, write=True)
        self.assertEqual(core.shared_writable("shaft"), {"plain"})

    def test_a_folder_not_looked_through_to_the_end_is_not_written(self):
        for n in range(5):
            (self.folder / f"{n}.md").write_text("x")
        with mock.patch.object(core, "_LOOK_ENTRIES", 3), self.assertRaises(ValueError):
            core.add_shared_folder("shaft", self.folder, write=True)
        with mock.patch.object(core, "_LOOK_S", -1), self.assertRaises(ValueError):
            core.add_shared_folder("shaft", self.folder, write=True)
        closed = self.folder / "closed"
        closed.mkdir(mode=0)
        try:
            self.assertIn(str(closed), core.write_refused(self.folder))
        finally:
            closed.chmod(0o700)
        self.assertIsNone(core.write_refused(self.folder))

    def test_a_project_that_appears_later_makes_the_folder_read_only(self):
        """At the start of the next run, also of a kept process; the operator reads why, and the choice stays theirs."""
        from supervisor import runner, web_config
        from supervisor.broker import Broker
        core.add_shared_folder("shaft", self.folder, write=True)
        with mock.patch.object(runner, "secrets_env", return_value={}), mock.patch.object(core, "log") as logged:
            before = Broker("shaft", self.sup, {}, self.sup / "b.log")
            self.assertEqual(len(before.shared_write), 1)
            (self.folder / "project/.git").mkdir(parents=True)
            self.assertNotEqual(before.access, runner._access("shaft"))
            after = Broker("shaft", self.sup, {}, self.sup / "b.log")
            self.assertEqual(after.access, runner._access("shaft"))
        self.assertEqual((after.shared_write, len(after.shared)), ({}, 1))
        self.assertNotIn("SHAFT_SHARED_WRITE", after.shared_vars())
        self.assertIn(".git", logged.call_args[0][0])
        row, = web_config.shared_rows("shaft")
        self.assertTrue(row["write"])
        self.assertIn(str(self.folder / "project/.git"), row["read_only_because"])

    def test_another_spelling_of_a_path_is_the_same_folder(self):
        """macOS ignores case and so do the sandbox's rules: a folder typed in another case passed every check made on
        its spelling, SHAFT's own state included, and the rule then opened it."""
        folder = self.folder / "Papers"
        folder.mkdir()
        odd = self.folder / "pAPERS"
        if not odd.exists():
            self.skipTest("a disk that tells case apart")
        for state in (core.PROJECT, core.SUP_DIR):
            for spelled in (Path(str(state).swapcase()), Path("/System/Volumes/Data") / str(state)[1:]):
                with self.assertRaises(ValueError, msg=str(spelled)):
                    core.check_shared_folder(spelled)
        self.assertEqual(core.add_shared_folder("shaft", odd), folder)
        core.add_shared_folder("shaft", folder, write=True)
        self.assertEqual(core.shared_folders("shaft"), {"Papers": folder})
        (folder / "in").mkdir()
        with self.assertRaises(ValueError):
            core.add_shared_folder("shaft", odd / "IN")
        home = self.folder / "home"
        (home / "Library" / "LaunchAgents").mkdir(parents=True)
        with mock.patch.object(core, "HOME", home), self.assertRaises(ValueError):
            core.add_shared_folder("shaft", home / "library" / "launchagents", write=True)
        # A grant stored in another spelling (before 2027-01-02) is still that folder, not one more.
        core._update_tool_settings("shaft", shared=[{"path": str(odd), "label": "old"}])
        from supervisor.broker import Broker
        self.assertEqual(Broker("shaft", self.sup, {}, self.sup / "b.log").shared, {"old": folder})
        core.add_shared_folder("shaft", folder, write=True)
        self.assertEqual(core.shared_writable("shaft"), {"old"})
        self.assertEqual([str(p) for p in core.shared_folders("shaft").values()], [str(folder)])

    def test_a_read_only_folder_is_never_inside_a_writable_one(self):
        inner = self.folder / "in" / "ner"
        inner.mkdir(parents=True)
        core.add_shared_folder("shaft", inner)
        with self.assertRaises(ValueError):
            core.add_shared_folder("shaft", self.folder, write=True)
        self.assertEqual(core.shared_folders("shaft"), {"ner": inner})     # refused whole, not added read-only
        core.add_shared_folder("shaft", self.folder)
        core.add_shared_folder("shaft", inner, write=True)                 # a writable one inside a read-only one is fine
        core.add_shared_folder("shaft", self.folder, write=True)
        with self.assertRaises(ValueError):
            core.add_shared_folder("shaft", inner, write=False)
        self.assertEqual(core.shared_writable("shaft"), {"ner", self.folder.name})

    def test_the_broker_carries_write_for_live_runs_never_for_a_copy(self):
        from supervisor.broker import Broker
        core.add_shared_folder("shaft", self.folder, write=True)
        live = Broker("shaft", self.sup, {}, self.sup / "b.log")
        self.assertEqual(live.shared_write, {self.folder.name: self.folder})
        self.assertEqual(live.shared_vars(), {"SHAFT_SHARED": str(self.folder),
                                              "SHAFT_SHARED_WRITE": json.dumps([self.folder.name])})
        for root, share in ((self.sup / "ctrl", None), (self.sup / "copy", True)):
            copy = Broker("shaft", self.sup, {}, self.sup / "b.log", root=root, share=share)
            self.assertEqual(copy.shared_write, {})
            self.assertNotIn("SHAFT_SHARED_WRITE", copy.shared_vars())

    def test_an_image_swapped_for_a_link_while_it_is_read_is_refused(self):
        """The supervisor reads images outside the sandbox: an instance that may change the folder could swap one for a
        link between the check and the read, and have any picture of the operator's described to it."""
        from supervisor.broker import Broker
        private = Path(tempfile.mkdtemp(prefix="shaft-private-")).resolve()
        self.addCleanup(shutil.rmtree, private, True)
        (private / "p.png").write_bytes(b"PRIVATE")
        image = self.folder / "a.png"
        image.write_bytes(b"shared")
        (self.folder / "link.png").symlink_to(image)
        core.add_shared_folder("shaft", self.folder, write=True)
        b = Broker("shaft", self.sup, {}, self.sup / "b.log")
        label = self.folder.name
        self.assertEqual(b._image_file(f"shared/{label}/link.png")[1], b"shared")    # a link that stays inside still works
        real = Path.is_file

        def swapped(path, *args, **kwargs):
            there = real(path, *args, **kwargs)
            if path == image and not path.is_symlink():
                image.unlink()
                image.symlink_to(private / "p.png")
            return there
        with mock.patch.object(Path, "is_file", swapped), self.assertRaises(ValueError):
            b._image_file(f"shared/{label}/a.png")
        self.assertTrue(image.is_symlink())

    def test_changing_the_choice_ends_a_kept_process(self):
        from supervisor import runner
        from supervisor.broker import Broker
        core.add_shared_folder("shaft", self.folder, write=True)
        with mock.patch.object(runner, "secrets_env", return_value={}):
            kept = Broker("shaft", self.sup, {}, self.sup / "b.log")
            self.assertEqual(kept.access, runner._access("shaft"))
            core.add_shared_folder("shaft", self.folder, write=False)
            self.assertNotEqual(kept.access, runner._access("shaft"))

    def test_a_folder_swapped_for_a_link_is_left_out(self):
        """An instance that may change a folder can replace one inside it, shared too, with a link to any place: the
        next run resolved the grant and opened that place."""
        from supervisor.broker import Broker
        inner, private = self.folder / "inner", Path(tempfile.mkdtemp(prefix="shaft-private-")).resolve()
        self.addCleanup(shutil.rmtree, private, True)
        inner.mkdir()
        core.add_shared_folder("shaft", self.folder, write=True)
        core.add_shared_folder("shaft", inner, write=True)
        inner.rmdir()
        inner.symlink_to(private)
        with mock.patch.object(core, "log"):
            b = Broker("shaft", self.sup, {}, self.sup / "b.log")
        self.assertEqual(b.shared, {self.folder.name: self.folder})
        self.assertEqual(b.shared_write, {self.folder.name: self.folder})

    def test_the_command_line_sets_the_choice(self):
        from supervisor import __main__ as cli
        with mock.patch.object(cli, "instance_root"), mock.patch("builtins.print") as said, mock.patch.object(cli, "log"):
            self.assertEqual(cli.cmd_share("shaft", [str(self.folder)]), 0)
            self.assertEqual(core.shared_writable("shaft"), set())
            self.assertEqual(cli.cmd_share("shaft", [str(self.folder)], True), 0)
            self.assertIn("may read and change", str(said.call_args_list))
            self.assertEqual(core.shared_writable("shaft"), {self.folder.name})
            self.assertEqual(cli.cmd_share("shaft", ["off"], True), 2)
            self.assertEqual(core.shared_writable("shaft"), {self.folder.name})


class SandboxTest(unittest.TestCase):
    """Run real sandboxed processes: the folder is readable, never writable, and secrets/ stays out of reach."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shaft-share-", dir=PROJECT / ".supervisor")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root, self.shared = self.tmp / "inst", self.tmp / "operator"
        (self.root / "secrets").mkdir(parents=True)
        (self.root / "notes").mkdir()
        (self.root / "secrets" / "secrets.json").write_text("TOPSECRET")
        self.shared.mkdir()
        (self.shared / "plan.md").write_text("the operator's plan")

    def sandboxed(self, prof: str, script: str) -> str:
        path = self.tmp / "p.sb"
        path.write_text(prof)
        r = subprocess.run(sandbox.wrap(path, [core.PYTHON, "-E", "-s", "-c", script]), cwd=self.root,
                           capture_output=True, text=True)
        return r.stdout + r.stderr

    def probe(self) -> str:
        return ("import pathlib\n"
                f"S = pathlib.Path({str(self.shared)!r})\n"
                "for label, f in (('READ', lambda: (S / 'plan.md').read_text()),\n"
                "                 ('WRITE', lambda: (S / 'new.md').write_text('x')),\n"
                "                 ('SECRET', lambda: open('secrets/secrets.json').read())):\n"
                "    try: print(label, 'OK', f())\n"
                "    except PermissionError: print(label, 'DENIED')\n")

    def test_agent_profile(self):
        out = self.sandboxed(sandbox.profile(self.root, HOME, [8780], shared=self.shared), self.probe())
        self.assertIn("READ OK the operator's plan", out)
        self.assertIn("WRITE DENIED", out)
        self.assertIn("SECRET DENIED", out)
        self.assertFalse((self.shared / "new.md").exists())

    def test_run_profile(self):
        out = self.sandboxed(sandbox.run_profile(self.root, HOME, shared=self.shared), self.probe())
        self.assertIn("READ OK the operator's plan", out)
        self.assertIn("WRITE DENIED", out)
        self.assertIn("SECRET DENIED", out)

    def test_every_granted_folder_is_readable_and_none_writable(self):
        second = self.tmp / "operator2"
        second.mkdir()
        (second / "plan.md").write_text("the second plan")
        prof = sandbox.run_profile(self.root, HOME, shared={"operator": self.shared, "operator2": second})
        out = self.sandboxed(prof, self.probe())
        self.assertIn("READ OK the operator's plan", out)
        self.assertIn("WRITE DENIED", out)
        out = self.sandboxed(prof, f"import pathlib; p = pathlib.Path({str(second)!r}); print(p.joinpath('plan.md')"
                                   ".read_text())\ntry: p.joinpath('x').write_text('x'); print('WROTE')\n"
                                   "except PermissionError: print('DENIED')")
        self.assertIn("the second plan", out)
        self.assertIn("DENIED", out)

    def test_without_a_grant_nothing_changes(self):
        self.assertEqual(sandbox.profile(self.root, HOME, [8780]), sandbox.profile(self.root, HOME, [8780], shared=None))
        out = self.sandboxed(sandbox.profile(self.root, HOME, [8780]), self.probe())
        self.assertIn("READ DENIED", out)
        out = self.sandboxed(sandbox.run_profile(self.root, HOME), self.probe())
        self.assertIn("READ DENIED", out)

    def profiles(self, shared, writable):
        state = self.root / ".jobs" / "x"
        state.mkdir(parents=True, exist_ok=True)
        return {"agent": sandbox.profile(self.root, HOME, [8780], shared=shared, writable=writable),
                "run": sandbox.run_profile(self.root, HOME, shared=shared, shared_write=writable),
                "job": sandbox.job_profile(self.root, HOME, state, shared, shared_write=writable)}

    def attempt(self, prof: str, command: str) -> bool:
        path = self.tmp / "p.sb"
        path.write_text(prof)
        return subprocess.run(sandbox.wrap(path, ["/bin/sh", "-c", command]), cwd=self.root, capture_output=True).returncode == 0

    def test_a_writable_folder_and_nothing_outside_it(self):
        other, outside = self.tmp / "readonly", self.tmp / "outside"
        for d in (other, outside):
            d.mkdir()
            (d / "a.md").write_text("untouched")
        (self.shared / "link").symlink_to(outside)
        s = self.shared
        for kind, prof in self.profiles({"w": s, "r": other}, {"w": s}).items():
            with self.subTest(kind):
                self.assertTrue(self.attempt(prof, f"mkdir '{s}/d' && echo x > '{s}/d/t' && mv '{s}/d/t' '{s}/plan.md' && rmdir '{s}/d'"))
                self.assertTrue(self.attempt(prof, f"echo x > '{s}/gone' && rm '{s}/gone'"))
                for escape in (f"echo BAD > '{s}/link/a.md'", f"echo BAD > '{s}/link/new'", f"echo BAD > '{s}/../outside/a.md'",
                               f"ln -s '{outside}/a.md' '{s}/l-{kind}'; echo BAD > '{s}/l-{kind}'",
                               f"echo BAD > '{other}/a.md'", f"mv '{other}/a.md' '{s}/'", f"rm '{other}/a.md'",
                               f"ln '{other}/a.md' '{s}/hard-{kind}'", f"ln '{outside}/a.md' '{s}/hard-{kind}'",
                               f"ln config.env '{s}/hard-{kind}'", f"cat secrets/secrets.json > '{s}/key'",
                               f"mv '{s}' notes/moved", f"mv '{s}' '{s}-moved'", f"echo BAD > '{s}-beside'"):
                    self.assertFalse(self.attempt(prof, escape), escape)
                self.assertTrue((s / "link").is_symlink())
        for d in (other, outside):
            self.assertEqual((d / "a.md").read_text(), "untouched")
            self.assertEqual([p.name for p in d.iterdir()], ["a.md"])

    def test_nothing_is_written_out_by_a_link_or_a_clone(self):
        """The kernel asks about a hard link and a clone by their own names (file-link, file-clone), which the profile does
        not mention: a name given to my file outside my folders would be a program the Mac runs, and a clone would read."""
        outside, s = self.tmp / "outside", self.shared
        outside.mkdir()
        (outside / "a.md").write_text("private")
        (s / "mine").write_text("x")
        for kind, prof in self.profiles({"w": s}, {"w": s}).items():
            with self.subTest(kind):
                self.assertTrue(self.attempt(prof, f"ln '{s}/mine' '{s}/hard-{kind}' && /bin/cp -c '{s}/mine' '{s}/clone-{kind}'"))
                for escape in (f"ln '{s}/mine' '{outside}/hard'", f"/bin/cp -c '{s}/mine' '{outside}/clone'"):
                    self.assertFalse(self.attempt(prof, escape), escape)
        self.assertEqual([p.name for p in outside.iterdir()], ["a.md"])

    def test_what_the_operators_tools_obey_in_a_folder_is_not_written(self):
        """A git hook written in a shared checkout would run as the operator, outside the sandbox, at their next git command."""
        s = self.shared
        for d in (".git/hooks", "deep/.git", ".vscode", ".claude"):
            (s / d).mkdir(parents=True)
        (s / ".git/config").write_text("untouched")
        for kind, prof in self.profiles({"w": s}, {"w": s}).items():
            with self.subTest(kind):
                self.assertTrue(self.attempt(prof, f"cat '{s}/.git/config' && echo x > '{s}/.gitignore' && echo x > '{s}/my.git'"))
                for refused in (f"echo BAD > '{s}/.git/hooks/post-merge'", f"echo BAD > '{s}/.GIT/hooks/post-merge'",
                                f"echo BAD >> '{s}/.git/config'", f"echo BAD > '{s}/deep/.git/config'", f"mv '{s}/.git' '{s}/x'",
                                f"ln '{s}/.git/config' '{s}/c-{kind}'", f"mkdir '{s}/deep/.hg'", f"echo BAD > '{s}/.envrc'",
                                f"echo BAD > '{s}/.vscode/tasks.json'", f"echo BAD > '{s}/.claude/settings.json'",
                                f"echo BAD > '{s}/.mcp.json'", f"mkdir '{s}/.husky'", f"mkdir '{s}/.idea'", f"mkdir '{s}/.Cursor'"):
                    self.assertFalse(self.attempt(prof, refused), refused)
        self.assertEqual((s / ".git/config").read_text(), "untouched")

    def test_a_project_moved_out_and_back_or_in_whole(self):
        """Both ways round a rule on `.git` alone. Out and back is closed: such a folder is never writable. A new project
        moved in cannot be told from any folder moved in; it makes the folder read-only from the next run."""
        from supervisor import core
        s = self.shared
        (s / "repo/.git").mkdir(parents=True)
        (s / "repo/.git/config").write_text("untouched")
        self.assertIn(".git", core._obeyed_inside(s))
        for kind, prof in self.profiles({"w": s}, {}).items():
            self.assertFalse(self.attempt(prof, f"mv '{s}/repo' notes/repo-{kind}"), kind)
        self.assertEqual((s / "repo/.git/config").read_text(), "untouched")
        shutil.rmtree(s / "repo")
        self.assertIsNone(core._obeyed_inside(s))
        (self.root / "notes/new/.git").mkdir(parents=True)
        self.attempt(self.profiles({"w": s}, {"w": s})["agent"], f"mv notes/new '{s}/new'")
        self.assertIn(".git", core._obeyed_inside(s))

    def test_what_is_obeyed_is_found_in_a_folder_of_any_name(self):
        for n, name in enumerate(('Città "x" (a) [b] $c', "a+b.c|d", "日本 語", ".claude/plain")):
            s = self.shared / str(n) / name
            s.mkdir(parents=True)
            for kind, prof in self.profiles({"w": s}, {"w": s}).items():
                with self.subTest(name, kind=kind):
                    q = shlex.quote(str(s))
                    self.assertTrue(self.attempt(prof, f"mkdir -p {q}/d && echo x > {q}/d/a.md"))
                    for refused in (f"mkdir {q}/.git", f"mkdir {q}/d/.git", f"echo x > {q}/d/.mcp.json"):
                        self.assertFalse(self.attempt(prof, refused), refused)

    def test_writable_counts_only_for_a_shared_folder(self):
        for kind, prof in self.profiles({"w": self.shared}, {"x": self.tmp / "elsewhere"}).items():
            self.assertNotIn("elsewhere", prof, kind)

    def test_a_folder_swapped_for_a_link_during_the_run_opens_nothing(self):
        """`run` builds its profile at each call: resolving the grant there opened what the link had come to name."""
        inner, private = self.shared / "inner", self.tmp / "private"
        private.mkdir()
        (private / "k").write_text("PRIVATE")
        inner.symlink_to(private)
        for kind, prof in self.profiles({"w": self.shared, "i": inner}, {"w": self.shared, "i": inner}).items():
            self.assertFalse(self.attempt(prof, f"cat '{inner}/k'"), kind)
            self.assertFalse(self.attempt(prof, f"echo BAD > '{inner}/k'"), kind)
        self.assertEqual((private / "k").read_text(), "PRIVATE")


class InstanceToolsTest(unittest.TestCase):
    """The instance's file tools see the folder as shared/: readable, listable, never writable, no way out."""

    def setUp(self):
        sys.path.insert(0, str(TEMPLATE))
        self.addCleanup(sys.path.remove, str(TEMPLATE))
        self.root = Path(tempfile.mkdtemp(prefix="shaft-inst-")).resolve()
        self.shared = Path(tempfile.mkdtemp(prefix="shaft-op-")).resolve()
        self.outside = Path(tempfile.mkdtemp(prefix="shaft-out-")).resolve()
        for d in (self.root, self.shared, self.outside):
            self.addCleanup(shutil.rmtree, d, True)
        (self.root / "notes").mkdir()
        (self.shared / "docs").mkdir()
        (self.shared / "docs" / "plan.md").write_text("the operator's plan")
        (self.outside / "private.md").write_text("PRIVATE")
        (self.shared / "escape").symlink_to(self.outside)

    def box(self, shared: Path | dict | None, writable: list[str] | None = None):
        from shaft.tools import Toolbox
        env = {"SHAFT_SHARED": json.dumps({k: str(v) for k, v in shared.items()}) if isinstance(shared, dict)
               else str(shared)} if shared else {}
        if writable:
            env["SHAFT_SHARED_WRITE"] = json.dumps(writable)
        with mock.patch.dict(os.environ, env, clear=False):
            if not shared:
                os.environ.pop("SHAFT_SHARED", None)
            return Toolbox(self.root)

    def test_read_and_list(self):
        box = self.box({"work": self.shared})
        self.assertEqual(box.run("read_file", json.dumps({"path": "shared/work/docs/plan.md"})), "the operator's plan")
        self.assertIn("shared/work/ (the operator's folder", box.run("list_files", json.dumps({"path": "shared"})))
        listing = box.run("list_files", json.dumps({"path": "shared/work"}))
        self.assertIn("shared/work/docs/plan.md", listing)
        self.assertIn("shared/ (the operator's folders, read-only: shared/work/", box.run("list_files", "{}"))

    def test_many_folders_each_under_its_label(self):
        other = Path(tempfile.mkdtemp(prefix="shaft-op2-")).resolve()
        self.addCleanup(shutil.rmtree, other, True)
        (other / "list.md").write_text("the second folder")
        box = self.box({"work": self.shared, "home": other})
        self.assertEqual(box.run("read_file", json.dumps({"path": "shared/home/list.md"})), "the second folder")
        self.assertEqual(box.run("read_file", json.dumps({"path": "shared/work/docs/plan.md"})), "the operator's plan")
        both = box.run("list_files", json.dumps({"path": "shared"}))
        self.assertIn("shared/work/", both)
        self.assertIn("shared/home/", both)
        out = box.run("read_file", json.dumps({"path": "shared/docs/plan.md"}))   # no label: says which there are
        self.assertIn("shared/work/, shared/home/", out)

    def test_a_folder_inside_another_lists_under_its_own_label(self):
        """Regression (review, 2026-12-02): listing shared/inner/ picked the first grant holding it, so it came out as
        shared/work/docs/… — or empty, when the inner folder's name was one list_files skips (logs)."""
        inner = self.shared / "docs"
        box = self.box({"work": self.shared, "logs": inner})
        listing = box.run("list_files", json.dumps({"path": "shared/logs"}))
        self.assertIn("shared/logs/plan.md", listing)
        self.assertNotIn("shared/work/", listing)

    def test_a_bare_path_from_an_older_supervisor_is_one_folder(self):
        box = self.box(self.shared)
        label = self.shared.name
        self.assertEqual(box.run("read_file", json.dumps({"path": f"shared/{label}/docs/plan.md"})), "the operator's plan")

    def test_never_written(self):
        box = self.box({"work": self.shared})
        for tool in ("write_file", "append_file"):
            out = box.run(tool, json.dumps({"path": "shared/work/docs/plan.md", "content": "overwritten"}))
            self.assertIn("read-only", out)
        self.assertEqual((self.shared / "docs" / "plan.md").read_text(), "the operator's plan")

    def test_written_where_the_operator_lets_me(self):
        home = Path(tempfile.mkdtemp(prefix="shaft-op2-")).resolve()
        self.addCleanup(shutil.rmtree, home, True)
        box = self.box({"work": self.shared, "home": home}, ["work", "gone"])
        write = lambda path, text="mine": box.run("write_file", json.dumps({"path": path, "content": text}))
        self.assertIn("wrote", write("shared/work/new/a.md"))
        self.assertEqual((self.shared / "new" / "a.md").read_text(), "mine")
        plan = self.shared / "docs" / "plan.md"
        self.assertIn("not written", write("shared/work/docs/plan.md"))        # his file, not read in this run
        self.assertEqual(plan.read_text(), "the operator's plan")
        box.run("read_file", json.dumps({"path": "shared/work/docs/plan.md"}))
        plan.write_text("his newer plan")
        self.assertIn("changed since", write("shared/work/docs/plan.md"))       # nor over what he wrote since I read it
        box.run("read_file", json.dumps({"path": "shared/work/docs/plan.md"}))
        said = write("shared/work/docs/plan.md")
        self.assertIn("No old version", said)
        self.assertNotIn("history(", said)
        self.assertEqual(plan.read_text(), "mine")
        self.assertIn("appended", box.run("append_file", json.dumps({"path": "shared/work/docs/plan.md", "content": "more"})))
        self.assertIn("read-only", write("shared/home/x.md"))
        self.assertIn("outside the shared folder", write("shared/work/escape/private.md"))
        self.assertIn("outside the shared folder", write("shared/work/../x.md"))
        self.assertEqual((self.outside / "private.md").read_text(), "PRIVATE")
        listing = box.run("list_files", json.dumps({"path": "shared"}))
        self.assertIn("shared/work/ (the operator's folder, which I may change", listing)
        self.assertIn("shared/home/ (the operator's folder, read-only", listing)

    def test_no_way_out(self):
        box = self.box({"work": self.shared})
        self.assertIn("outside the shared folder", box.run("read_file", json.dumps({"path": "shared/work/../../etc/hosts"})))
        self.assertIn("outside the shared folder", box.run("read_file", json.dumps({"path": "shared/work/escape/private.md"})))
        self.assertIn("shared/ holds", box.run("read_file", json.dumps({"path": "shared/../etc/hosts"})))

    def test_without_a_grant_it_says_there_is_none(self):
        # Regression: with the grant taken back, shared/ listed "(empty)" and read_file said "No such file" in my
        # own folder; shaft could not tell why and repeated the same read until the loop guard stopped it.
        box = self.box(None)
        for tool, args in (("list_files", {"path": "shared/"}), ("read_file", {"path": "shared/docs/plan.md"}),
                           ("write_file", {"path": "shared/x.md", "content": "mine"})):
            self.assertIn("no shared folder now", box.run(tool, json.dumps(args)), tool)
        self.assertFalse((self.root / "shared").exists())
        self.assertNotIn("operator's folder", box.run("list_files", "{}"))

    def test_without_a_grant_my_own_shared_dir_is_mine(self):
        (self.root / "shared").mkdir()
        box = self.box(None)
        self.assertIn("wrote", box.run("write_file", json.dumps({"path": "shared/x.md", "content": "mine"})))
        self.assertEqual(box.run("read_file", json.dumps({"path": "shared/x.md"})), "mine")

    def test_the_prompt_mentions_it_only_when_granted(self):
        code = ("from shaft import prompts, config; from shaft.state import State; from pathlib import Path; import os\n"
                "root = Path(os.environ['SHAFT_ROOT']); cfg = config.load(root, environ={}); s = State(root)\n"
                "p = prompts.system_prompt(s, cfg, 'm', 'built-in: read_file, run')\n"
                "print('SHARED' if 'shared/work/ = ' in p and 'shared/home/ = ' in p else 'NONE',"
                " 'WRITE' if 'In shared/work/ you may also write' in p else 'READ')")
        (self.root / "config.env").write_text('LLM_BASE_URL="http://127.0.0.1:1/v1"\nLLM_MODEL="m"\n')
        env = {"PATH": "/usr/bin:/bin", "SHAFT_ROOT": str(self.root)}
        run = lambda e: subprocess.run([sys.executable, "-E", "-s", "-c", code], cwd=TEMPLATE, capture_output=True,
                                       text=True, env=e)
        with_it = run({**env, "SHAFT_SHARED": json.dumps({"work": str(self.shared), "home": str(self.outside)})})
        self.assertEqual(with_it.stdout.strip(), "SHARED READ", with_it.stderr)
        writing = run({**env, "SHAFT_SHARED": json.dumps({"work": str(self.shared), "home": str(self.outside)}),
                       "SHAFT_SHARED_WRITE": '["work"]'})
        self.assertEqual(writing.stdout.strip(), "SHARED WRITE", writing.stderr)
        self.assertEqual(run(env).stdout.strip(), "NONE READ")


if __name__ == "__main__":
    unittest.main()
