"""Portable archive folders through the same store and command paths used by the operator."""
from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import threading
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from supervisor import archive, archive_folder, core, doc_comments, doc_history, doc_search, docs
from supervisor.__main__ import main
from supervisor.tests.test_archive import Base


def tree(root):
    listing = {}
    if root.is_dir():
        for path in [root, *root.rglob("*")]:
            mode = path.lstat().st_mode
            value = (os.readlink(path) if path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest()
                     if stat.S_ISREG(mode) else None)
            listing[path.relative_to(root).as_posix()] = (mode, value)
    return listing


def manifest(folder):
    return json.loads((folder / "manifest.json").read_bytes())


def checksums(folder):
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (folder / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(folder).as_posix()}\n" for p in files))


class FolderArchiveTest(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(archive, "KEEP_FREE", 0))            # whatever this Mac has left

    def command(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            got = main(["archive", *(str(arg) for arg in args)])
        self.assertEqual(got, status, err.getvalue())
        return out.getvalue() + err.getvalue()

    def source(self):
        self.doc("a lighthouse\n")
        doc = archive.add("wisp", "plan.md")
        folder = self.base / "export"
        archive.export(folder)
        return doc, folder

    def snapshot(self):
        with archive._db() as db:
            return {table: set(db.execute(f"SELECT * FROM {table}"))
                    for table in ("section", "document", "blob", "revision", "binding",
                                  "comment", "folder", "excluded", "tombstone")}

    def test_round_trip_keeps_every_column_and_exact_bytes(self):
        self.doc("a\n")
        self.save("b\n")
        doc_comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, docs.read("wisp", "plan.md")[1],
                                "A comment\n\nkept verbatim")
        doc = archive.add("wisp", "plan.md")
        self.doc(b"c\xff\n")
        doc_history.observe("wisp", docs.snapshot("wisp"))
        docs.remove("wisp", "plan.md", docs.sha(b"c\xff\n"))
        archive.sync("wisp")
        self.doc("other\n", "other.md")
        other = archive.add("wisp", "other.md")
        self.doc("trash\n", "trash.md")
        trash = archive.add("wisp", "trash.md")
        archive.trash(trash)
        self.doc("purged\n", "purged.md")
        archive.keep_folder("wisp", "", True)
        deleted = archive.ids("wisp")["purged.md"]
        archive.trash(deleted)
        archive.purge(deleted)
        self.instance("example")
        self.doc("different section\n", name="example")
        another = archive.add("example", "plan.md")
        title = ' .Cafe\u0301/\\:*?"<>|\x01\u200d\u2028\u2029🧭 ' + "x" * 300 + ".md "
        with archive._db(write=True) as db:
            db.execute("UPDATE section SET title='Same / section'")
            db.execute("UPDATE document SET title=? WHERE id IN (?, ?, ?)", (title, doc, other, another))
            db.execute("UPDATE binding SET problem='Some changes are missing.' WHERE doc=?", (doc,))
        before = self.snapshot()
        taken = mock.patch.object(archive, "_take_all_in")       # it would put the files' own names back
        taken.start()
        self.addCleanup(taken.stop)
        first, second = self.base / "first", self.base / "second"
        archive.export(first)
        rows = manifest(first)
        revision = next(d["revisions"] for d in rows["documents"] if d["id"] == doc)
        self.assertEqual([r["sha"] for r in revision], [docs.sha(b"a\n"), docs.sha(b"b\n"), docs.sha(b"c\xff\n"), None])
        self.assertEqual((first / revision[2]["file"]).read_bytes(), b"c\xff\n")
        self.assertIsNone(revision[-1]["file"])
        self.assertIn("A comment", (first / "history" / doc / "comments.md").read_text())
        self.assertEqual(json.loads((first / "excluded.json").read_text()),
                         [dict(id=doc, instance="wisp", path="plan.md", why="Some changes are missing.")])
        shown = list((first / "documents").glob("*/*.md"))
        self.assertEqual(len(shown), 3)
        self.assertEqual(len({p.parent.name for p in shown}), 2)
        self.assertTrue(all(p.parent.name.startswith("Same - section [") for p in shown))
        latest = next(p for p in shown if f"[{doc[-8:]}]" in p.name)
        stem, _ = latest.stem.rsplit(" [", 1)
        self.assertTrue(stem.startswith("Café---------🧭"))
        self.assertEqual(len(stem.encode()), 150)
        self.assertEqual(latest.read_bytes(), b"c\xff\n")
        self.assertEqual([p.read_bytes() for p in (first / "trash").glob("*/*.md")], [b"trash\n"])
        self.assertTrue(before["comment"] and before["folder"] and before["excluded"] and before["tombstone"])

        archive._path().unlink()
        archive.restore(first)
        self.assertEqual(self.snapshot(), before)
        archive.export(second)
        for folder in (first, second):
            self.assertEqual(subprocess.run(["shasum", "-a", "256", "-c", "SHA256SUMS"], cwd=folder,
                                            capture_output=True, text=True).returncode, 0)
        again = manifest(second)
        self.assertEqual({k: v for k, v in rows.items() if k != "exported"},
                         {k: v for k, v in again.items() if k != "exported"})
        self.assertEqual({k: v for k, v in tree(first).items() if k not in ("manifest.json", "SHA256SUMS")},
                         {k: v for k, v in tree(second).items() if k not in ("manifest.json", "SHA256SUMS")})

    def test_a_kept_folder_before_its_first_document_survives(self):
        archive.keep_folder("wisp", "", True)
        folder = self.base / "export"
        archive.export(folder)
        self.assertEqual(manifest(folder)["sections"], [])
        shutil.rmtree(archive._root())
        archive.restore(folder)
        self.assertEqual(archive.folders("wisp"), [""])
        self.assertEqual(archive.listing()["documents"], [])

    def test_a_short_id_collision_uses_whole_ids(self):
        ids = ("doc_01234567-0123-7123-8123-000001234567", "doc_01234567-0123-7123-8123-000101234567")
        rows = [dict(id=i, title="Café") for i in ids]
        self.assertEqual(archive_folder._names(rows, ".md"), {i: f"Café [{i}].md" for i in ids})

    def test_titles_are_trimmed_at_a_character_and_empty_titles_get_a_name(self):
        self.assertEqual(archive_folder._title("🧭" * 300 + ".md"), "🧭" * 37)
        self.assertEqual(archive_folder._title(" .md "), "untitled")
        self.assertEqual(archive_folder._title(" .. Title .md ."), "Title")

    def test_search_finds_a_document_restored_without_its_instance(self):
        doc, folder = self.source()
        shutil.rmtree(core.INSTANCES / "wisp")
        archive.forget_generation("wisp")
        shutil.rmtree(archive._root())
        self.assertEqual(doc_search.search("lighthouse", 50, archived=True)["results"], [])
        self.command("restore", folder, "--yes")
        [hit] = doc_search.search("lighthouse", 50, archived=True)["results"]
        self.assertEqual((hit["archive"], hit["passages"][0]["match"], self.one(doc)["file"]),
                         (doc, "lighthouse", "deleted"))

    def test_a_restored_document_still_follows_its_file(self):
        doc, folder = self.source()
        archive._path().unlink()
        self.save("new text\n")
        self.command("restore", folder, "--yes")
        self.assertEqual(self.texts(doc), ["a lighthouse\n", "new text\n"])
        self.assertEqual(self.one(doc)["file"], "there")

    def test_cli_export_syncs_first_and_check_can_read_either_store(self):
        doc, _ = self.source()
        self.save("new text\n")
        folder = self.base / "new"
        self.assertIn("2 versions", self.command("export", folder))
        self.assertEqual(self.texts(doc), ["a lighthouse\n", "new text\n"])
        for args in (("check",), ("check", folder)):
            self.assertIn("2 versions", self.command(*args))

    def test_export_has_a_change_nothing_had_noticed(self):
        """The export said all was well while the file held a newer text than its copy."""
        self.source()
        self.doc("written past the history\n")
        folder = self.base / "new"
        archive.export(folder)
        [latest] = (folder / "documents").glob("*/*.md")
        self.assertEqual(latest.read_text(), "written past the history\n")

    def test_a_moved_document_and_a_folder_with_an_odd_name_come_back(self):
        """A kept folder notes/docs/notes/docs made every export refuse itself."""
        doc, _ = self.source()
        (docs._path("wisp", "plan.md")).rename(docs._path("wisp", "other.md"))
        archive.moved(doc, "other.md")
        archive.keep_folder("wisp", "notes/docs/notes/docs", True)
        before, folder = self.snapshot(), self.base / "moved"
        self.assertGreater(len({r[3] for r in before["revision"]}), 1)
        archive.export(folder)
        archive._path().unlink()
        archive.restore(folder)
        self.assertEqual(self.snapshot(), before)
        docs._path("wisp", "other.md").write_text("after\n")
        self.assertEqual(self.texts(doc)[-1], "after\n")

    def test_a_restore_waits_for_a_move(self):
        """Put back between the move's reading and its writing, a backup left A and A of the versions A, B, A."""
        doc, _ = self.source()
        backup = archive.backup()
        self.save("b\n")
        self.save("a lighthouse\n")
        docs._path("wisp", "plan.md").rename(docs._path("wisp", "b.md"))
        real, restoring = archive._take_held, threading.Thread(target=archive.restore, args=(backup,))

        def meanwhile(name, gen, moving, rel, *args):
            done = real(name, gen, moving, rel, *args)
            if rel == "plan.md" and not restoring.ident:
                restoring.start()
                restoring.join(0.5)
                self.assertTrue(restoring.is_alive())
            return done

        with mock.patch.object(archive, "_take_held", meanwhile):
            archive.moved(doc, "b.md")
            restoring.join(30)
        self.assertEqual(self.one(doc)["path"], "plan.md")
        self.assertEqual(self.texts(doc)[:3], ["a lighthouse\n", "b\n", "a lighthouse\n"])

    def test_a_kept_folder_whose_name_ends_with_a_space_is_exported(self):
        _, _ = self.source()
        with archive._db(write=True) as db:
            db.execute("INSERT INTO folder VALUES (?, 'abc ')", (archive.generation("wisp"),))
        archive.export(self.base / "space")
        self.assertEqual(manifest(self.base / "space")["folders"][0]["path"], "abc ")

    def test_what_the_folder_says_was_deleted_stays_deleted_after_another_loss(self):
        doc, older = self.source()
        archive.trash(doc)
        archive.purge(doc)
        newer = self.base / "newer"
        archive.export(newer)
        shutil.rmtree(archive._root())
        archive.restore(newer)
        archive._path().unlink()
        archive.restore(older)
        self.assertEqual(archive.listing()["documents"], [])
        archive.keep_folder("wisp", "", True)
        self.assertEqual(archive.listing()["documents"], [])

    def test_restoring_keeps_the_folders_already_followed_here(self):
        _, folder = self.source()
        archive._path().unlink()
        shutil.rmtree(archive._root())
        archive.keep_folder("wisp", "later", True)
        archive.restore(folder)
        self.assertEqual(archive.folders("wisp"), ["later"])

    def test_the_copies_of_a_killed_export_go_but_not_those_of_one_going_on(self):
        self.source()

        def left():
            (archive._root() / "download").mkdir()
            (archive._root() / "download" / "all.zip").write_bytes(b"x")
            (archive._root() / ".part-export-x").write_bytes(b"x")

        def there():
            return (archive._root() / "download").exists(), (archive._root() / ".part-export-x").exists()

        def download():
            with archive.export_zip():
                self.assertEqual(len(list((archive._root() / "download").iterdir())), 1)

        for clear in (archive.clear_exports, archive.backup, lambda: archive.export(self.base / "next"), download):
            left()
            clear()
            self.assertEqual(there(), (False, False))
        with archive._exporting():
            left()
            archive.clear_exports()
            archive.backup(datetime(2027, 1, 1))
            self.assertEqual(there(), (True, True))
            with self.assertRaises(archive.Busy):
                archive.export(self.base / "second")

    def test_a_copy_that_cannot_be_removed_stops_neither_the_web_server_nor_the_backup(self):
        self.source()
        (archive._root() / "download").mkdir()
        with mock.patch.object(shutil, "rmtree", side_effect=PermissionError("no")):
            archive.clear_exports()
            archive.backup(datetime(2027, 1, 1))
            with self.assertRaisesRegex(archive.Unavailable, "could not be removed"):
                archive.export(self.base / "next")
            self.assertTrue(any("could not be removed" in str(c) for c in core.log.call_args_list))
        self.assertTrue(list(archive._backups().iterdir()))

    def test_an_archive_folder_that_cannot_be_reached_does_not_stop_the_web_server(self):
        closed = self.base / "closed"
        (closed / "archive").mkdir(parents=True)
        archive._root().parent.mkdir(parents=True, exist_ok=True)
        archive._root().symlink_to(closed / "archive")
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        with self.assertRaises(PermissionError):
            archive._root().is_dir()
        archive.clear_exports()
        self.assertTrue(any("Permission denied" in str(c) for c in core.log.call_args_list))

    def test_an_export_without_room_is_refused_before_it_writes(self):
        self.source()
        before = tree(self.base)
        for free, reserve, fits in ((10 ** 6, 10 ** 6, False), (10 ** 4, 0, False), (10 ** 6, 0, True)):
            with (self.subTest(free=free, reserve=reserve), mock.patch.object(archive, "KEEP_FREE", reserve),
                  mock.patch.object(shutil, "disk_usage", return_value=SimpleNamespace(free=free))):
                if fits:
                    archive.export(self.base / "fits")
                else:
                    with self.assertRaisesRegex(archive.Refused, "not enough free space"):
                        archive.export(self.base / "new")
                    self.assertEqual(tree(self.base), before)

    def test_two_moves_of_one_document_do_not_mix(self):
        """The second, from another process, still believed the first place and appended its versions again."""
        doc, _ = self.source()
        file = docs._path("wisp", "plan.md")
        for name in ("b.md", "c.md"):
            shutil.copyfile(file, docs._path("wisp", name))
        file.unlink()
        archive.sync("wisp")
        real, first = doc_history.observe, []

        def meanwhile(name, seen, *args, **kwargs):              # after moved() read where it is, before its locks
            if "c.md" in seen and not first:
                first.append(True)
                believed = dict(archive._taken)
                archive.moved(doc, "b.md")
                first.append(self.snapshot())
                archive._taken.clear()
                archive._taken.update(believed)
            return real(name, seen, *args, **kwargs)

        with mock.patch.object(doc_history, "observe", meanwhile), self.assertRaisesRegex(archive.Busy, "try again"):
            archive.moved(doc, "c.md")
        self.assertEqual(self.snapshot(), first[1])

    def test_restore_refuses_nonempty_and_damaged_archives_and_accepts_a_missing_file(self):
        doc, folder = self.source()
        archive.trash(doc)
        for message in ("already has 1", "move archive.db away"):
            with self.subTest(message=message):
                before = tree(archive._root())
                self.assertIn(message, self.command("restore", folder, "--yes", status=1))
                self.assertEqual(tree(archive._root()), before)
                if message == "already has 1":
                    archive._path().write_bytes(b"damaged")
        archive._path().unlink()
        self.assertTrue(archive._mark().exists())
        self.command("restore", folder, "--yes")
        self.assertEqual(self.texts(doc), ["a lighthouse\n"])

    def test_restore_rechecks_emptiness_under_the_exclusive_lock(self):
        _, folder = self.source()
        archive._path().unlink()
        archive._mark().unlink()
        real, new = archive._intake, []

        @contextmanager
        def intervening_write(wait=5):
            if wait == 60 and not new:
                new.append(archive.add("wisp", "plan.md"))
            with real(wait):
                yield

        with mock.patch.object(archive, "_intake", intervening_write):
            with self.assertRaisesRegex(archive.Refused, "already has 1"):
                archive.restore(folder)
        self.assertEqual([d["id"] for d in archive.listing()["documents"]], new)

    def test_a_document_deleted_here_stays_deleted_even_when_the_archive_file_is_gone(self):
        doc, folder = self.source()
        archive.keep_folder("wisp", "", True)
        archive.trash(doc)
        archive.purge(doc)
        archive._path().unlink()
        for dry in ("--dry-run", "--yes"):
            self.assertIn("1 left out because deleted here", self.command("restore", folder, dry))
        self.assertEqual(archive.listing()["documents"], [])
        with archive._db() as db:
            self.assertEqual(db.execute("SELECT id FROM tombstone").fetchall(), [(doc,)])
            self.assertEqual(db.execute("SELECT count(*) FROM blob").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT path_sha FROM excluded").fetchall(), [(archive._path_sha("plan.md"),)])

    def test_dry_runs_are_read_only_with_an_existing_or_absent_archive(self):
        _, folder = self.source()
        backup = self.base / "backup.db"
        shutil.copyfile(archive._path(), backup)
        for exists in (True, False):
            with self.subTest(exists=exists):
                before = tree(self.base)
                self.assertIn("already has 1" if exists else "here is empty",
                              self.command("restore", folder, "--dry-run"))
                self.assertIn("1 documents", self.command("restore", backup, "--dry-run"))
                self.assertEqual(tree(self.base), before)
                if exists:
                    shutil.rmtree(archive._root())
        self.assertFalse(archive._root().exists())

    def test_export_refuses_an_existing_destination_and_protected_locations_before_sync(self):
        shared = self.base / "shared"
        shared.mkdir()
        core.SUP_DIR.mkdir(exist_ok=True)
        existing = self.base / "existing"
        existing.mkdir()
        symlink = self.base / "alias"
        symlink.symlink_to(shared)
        runtime = self.base / "runtime"
        (runtime / "bin").mkdir(parents=True)
        cloud, icloud = (self.base / "home" / "Library" / n for n in ("CloudStorage", "Mobile Documents"))
        (cloud / "GoogleDrive-example").mkdir(parents=True)
        icloud.mkdir()
        cases = [(core.INSTANCES / "wisp" / "new", "inside"), (core.SUP_DIR / "new", "inside"),
                 (core.PROJECT / "new", "inside"), (runtime / "bin" / "new", "inside"),
                 (Path("/opt/shaft-test-export"), "instances could read"),
                 (cloud / "GoogleDrive-example" / "new", "cloud drive"), (icloud / "new", "cloud drive"),
                 (shared / "new", "shared"), (symlink / "new", "shared"), (existing, "already exists"),
                 (self.base / "missing" / "new", "existing folder")]
        alias_case = self.base / "SHARED"
        if alias_case.is_dir():
            cases.append((alias_case / "new", "shared"))
        for folder, reason in cases:
            with (self.subTest(folder=folder),
                  mock.patch.object(core, "shared_folders", return_value={"example": shared}),
                  mock.patch.object(core, "RUNTIME", runtime), mock.patch.object(core, "HOME", self.base / "home")):
                before = tree(self.base)
                with mock.patch.object(archive, "sync") as sync:
                    self.assertIn(reason, self.command("export", folder, status=1))
                sync.assert_not_called()
                self.assertEqual(tree(self.base), before)

    def test_an_interrupted_or_full_export_leaves_no_folder_or_copy(self):
        self.source()
        folder = self.base / "second"
        real = archive_folder._write
        for error, raised in ((KeyboardInterrupt(), KeyboardInterrupt),
                              (OSError(errno.ENOSPC, "disk full"), archive.Unavailable)):
            def stop(path, data):
                real(path, data)
                if path.name == "excluded.json":
                    raise error

            before = tree(self.base)
            with self.subTest(error=error), mock.patch.object(archive_folder, "_write", side_effect=stop):
                with self.assertRaises(raised):
                    archive.export(folder)
            self.assertEqual(tree(self.base), before)

    def test_a_failed_publish_sync_removes_the_export(self):
        self.source()
        folder = self.base / "second"
        before = tree(self.base)
        sync = archive._sync_folder

        def full(path):
            if path == self.base:
                raise OSError(errno.ENOSPC, "disk full")
            sync(path)

        with mock.patch.object(archive, "_sync_folder", side_effect=full):
            with self.assertRaisesRegex(archive.Unavailable, "disk full"):
                archive.export(folder)
        self.assertEqual(tree(self.base), before)

    def test_export_does_not_replace_a_folder_created_during_publish(self):
        folder = self.base / "export"
        real = archive._publish_export

        def race(part, destination):
            destination.mkdir()
            inode.append(destination.stat().st_ino)
            real(part, destination)

        inode = []
        with mock.patch.object(archive, "_publish_export", side_effect=race):
            with self.assertRaisesRegex(archive.Refused, "already exists"):
                archive.export(folder)
        self.assertEqual(folder.stat().st_ino, inode[0])
        self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(list(self.base.glob("*unfinished*")), [])

    def test_modes_with_a_permissive_umask(self):
        old = os.umask(0)
        try:
            _, folder = self.source()
        finally:
            os.umask(old)
        for path in [folder, *folder.rglob("*")]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600, path)

    def test_a_stop_at_each_swap_step_leaves_the_old_or_the_new_archive(self):
        _, folder = self.source()
        shutil.rmtree(archive._root())
        archive.keep_folder("wisp", "later", True)
        old = archive._path().read_bytes()
        path, journal = archive._path(), archive._path().with_name("archive.db-journal")
        for step, expected in (("unlink journal", "old"), ("sync part", "old"), ("mark", "old"), ("link file", "old"),
                               ("sync aside", "old"), ("replace", "new"), ("sync new", "new")):
            with self.subTest(step=step):
                path.write_bytes(old)
                journal.touch()
                sync_file, sync_dir, link, unlink, replace = (
                    archive._sync_file, archive._sync_folder, os.link, Path.unlink, os.replace)

                def after(real, label):
                    def call(*args, **kwargs):
                        result = real(*args, **kwargs)
                        if label(*args) == step:
                            raise OSError("stopped")
                        return result
                    return call

                def dir_step(p):
                    if p.parent == archive._before():
                        return "sync aside"
                    if p == path.parent:
                        return "sync new" if path.read_bytes() != old else None

                with (mock.patch.object(archive, "_sync_file", after(sync_file, lambda p: "sync part")),
                      mock.patch.object(archive, "_set_mark", after(archive._set_mark, lambda: "mark")),
                      mock.patch.object(archive, "_sync_folder", after(sync_dir, dir_step)),
                      mock.patch.object(os, "link",
                                        after(link, lambda p, _: "link journal" if p == journal else "link file")),
                      mock.patch.object(Path, "unlink", after(unlink, lambda p: "unlink file" if p == path
                                                             else "unlink journal" if p == journal else "")),
                      mock.patch.object(os, "replace", after(replace, lambda p, to: "replace" if to == path else "")),
                      self.assertRaisesRegex(archive.Unavailable, "stopped")):
                    archive.restore(folder)
                self.assertEqual(archive.verify(path)["documents"], int(expected == "new"))
                if expected == "old":                            # tried again, it still keeps the folder followed here
                    archive.restore(folder)
                self.assertEqual(archive.folders("wisp"), ["later"])
                self.assertEqual(list(archive._root().glob(".part-*")), [])

    def test_check_refuses_each_bad_folder_without_changing_the_archive_or_input(self):
        _, good = self.source()
        candidate = self.base / "candidate"
        rows = manifest(good)
        latest, = (good / "documents").glob("*/*.md")
        latest = latest.relative_to(good)
        history = rows["documents"][0]["revisions"][0]["file"]

        def update(edit):
            data = manifest(candidate)
            edit(data)
            (candidate / "manifest.json").write_text(json.dumps(data))
            checksums(candidate)

        def write(name, data):
            (candidate / name).write_bytes(data)

        def revision(rows):
            return rows["documents"][0]["revisions"][0]

        def document(rows):
            return rows["documents"][0]

        def alter_file(name, edit):
            path = candidate / name
            path.unlink()
            edit(path)

        def duplicate_binding(rows):
            other = json.loads(json.dumps(document(rows)))
            other["id"] = other["binding"]["doc"] = archive._id("doc")
            for rev in other["revisions"]:
                rev["id"], rev["doc"] = archive._id("rev"), other["id"]
                name = f"history/{other['id']}/{rev['n']}.md"
                (candidate / name).parent.mkdir(exist_ok=True)
                shutil.copyfile(candidate / rev["file"], candidate / name)
                rev["file"] = name
            shutil.copyfile(candidate / latest, candidate / latest.with_name(f"plan [{other['id'][-8:]}].md"))
            rows["documents"].append(other)

        cases = [
            ("symlink file", lambda: alter_file("README.md", lambda p: p.symlink_to(good / "README.md")),
             "regular file"),
            ("symlink directory", lambda: (candidate / "alias").symlink_to(good), "regular file"),
            ("special file", lambda: alter_file("README.md", os.mkfifo), "regular file"),
            ("hard link", lambda: alter_file("README.md", lambda p: os.link(good / "README.md", p)), "other links"),
            ("unknown format", lambda: update(lambda r: r.update(format="other")), "format or version"),
            ("newer version", lambda: update(lambda r: r.update(version=archive_folder.VERSION + 1)), "newer SHAFT"),
            ("older version", lambda: update(lambda r: r.update(version=0)), "format or version"),
            ("missing field", lambda: update(lambda r: r.pop("sections")), "field 'sections'"),
            ("wrong type", lambda: update(lambda r: r.update(sections={})), "field 'sections'"),
            ("wrong nested type", lambda: update(lambda r: document(r).update(binding=[])), "field 'binding'"),
            ("unknown field", lambda: update(lambda r: document(r).update(extra=1)), "field 'extra'"),
            ("NaN", lambda: update(lambda r: r.update(version=float("nan"))), "NaN"),
            ("repeated key", lambda: write("manifest.json", b'{"a": 0, "a": 1}'), "repeated"),
            ("malformed JSON", lambda: write("manifest.json", b"{"), "could not be read"),
            ("invalid UTF-8 manifest", lambda: write("manifest.json", b"\xff"), "could not be read"),
            ("bad ID", lambda: update(lambda r: revision(r).update(id="rev_123")), "revision field 'id'"),
            ("bad SHA", lambda: update(lambda r: revision(r).update(sha="x" * 64)), "revision field 'sha'"),
            ("bad time", lambda: update(lambda r: document(r).update(added="yesterday")), "field 'added'"),
            ("negative count", lambda: update(lambda r: revision(r).update(added=-1)), "field 'added'"),
            ("Boolean count", lambda: update(lambda r: revision(r).update(added=True)), "field 'added'"),
            ("instance name", lambda: update(lambda r: document(r)["binding"].update(instance="bad/name")),
             "field 'instance'"),
            ("binding path", lambda: update(lambda r: document(r)["binding"].update(path="../escape.md")),
             "field 'path'"),
            ("kept folder path",
             lambda: update(lambda r: r["folders"].append(dict(generation=archive._id("gen"), path="/a"))),
             "folder field 'path'"),
            ("line break in a path",
             lambda: update(lambda r: document(r)["binding"].update(path="example\n/demo.md")), "field 'path'"),
            ("manifest file path", lambda: update(lambda r: revision(r).update(file="/outside.md")), "revision file"),
            ("text size mismatch", lambda: update(lambda r: revision(r).update(size=0)), "wrong size"),
            ("text too large", lambda: update(lambda r: revision(r).update(size=archive_folder.MAX_TEXT + 1)), "size of"),
            ("manifest too large", lambda: None, "wrong size"),
            ("wrong history text", lambda: write(history, b"x lighthouse\n"), "does not match its version"),
            ("wrong latest text", lambda: write(latest, b"x lighthouse\n"), "does not match its version"),
            ("missing file", lambda: (candidate / latest).unlink(), "missing"),
            ("extra file", lambda: write("extra.md", b""), "extra"),
            ("extra directory", lambda: (candidate / "extra").mkdir(), "extra"),
            ("missing checksum file", lambda: (candidate / "SHA256SUMS").unlink(), "SHA256SUMS.*missing"),
            ("missing checksum line", lambda: write("SHA256SUMS", b""), "missing a line"),
            ("bad checksum line", lambda: write("SHA256SUMS", b"broken\n"), "line that cannot be read"),
            ("extra checksum line", lambda: write("SHA256SUMS", b"0" * 64 + b"  extra\n"), "extra line"),
            ("duplicate checksum line", lambda: write("SHA256SUMS", (candidate / "SHA256SUMS").read_bytes() * 2),
             "twice"),
            ("human file checksum", lambda: write("README.md", b"changed"), "does not match SHA256SUMS"),
            ("manifest checksum", lambda: write("manifest.json", (candidate / "manifest.json").read_bytes() + b" "),
             "does not match SHA256SUMS"),
            ("duplicate section ID", lambda: update(lambda r: r["sections"].extend(r["sections"][:1])),
             "section or document ID"),
            ("duplicate document ID", lambda: update(lambda r: r["documents"].extend(r["documents"][:1])),
             "section or document ID"),
            ("duplicate revision ID", lambda: update(lambda r: document(r)["revisions"].append(dict(revision(r), n=2))),
             "revision ID"),
            ("no section", lambda: update(lambda r: r["sections"].clear()), "document section"),
            ("wrong binding owner", lambda: update(lambda r: document(r)["binding"].update(doc=archive._id("doc"))),
             "binding or comment document"),
            ("wrong revision owner", lambda: update(lambda r: revision(r).update(doc=archive._id("doc"))),
             "revision ID"),
            ("gapped revisions", lambda: update(lambda r: revision(r).update(n=2)), "revision ID"),
            ("no text", lambda: update(lambda r: document(r)["revisions"].clear()), "document text"),
            ("document also deleted",
             lambda: update(lambda r: r["deleted"].append(dict(id=document(r)["id"], at=r["exported"]))),
             "deleted document ID"),
            ("store constraint", lambda: update(duplicate_binding), "UNIQUE constraint failed: binding"),
            ("bad comment", lambda: (write(f"history/{document(rows)['id']}/comments.md", b""),
                                     update(lambda r: document(r)["comments"].append(dict(
                                         doc=document(r)["id"], tid="c1", path="plan.md", body="{}")))),
             "comment that cannot be read"),
            ("comment number", lambda: (write(f"history/{document(rows)['id']}/comments.md", b""),
                                        update(lambda r: document(r)["comments"].append(dict(
                                            doc=document(r)["id"], tid="x", path="plan.md", body="{}")))),
             "comment field 'tid'"),
        ]
        for label, change, error in cases:
            with self.subTest(case=label):
                shutil.copytree(good, candidate)
                try:
                    change()
                    before = tree(self.base)
                    if label == "manifest too large":
                        with mock.patch.object(archive_folder, "MAX_MANIFEST", 1):
                            with self.assertRaisesRegex(archive.Refused, error):
                                archive.check_folder(candidate)
                    else:
                        with self.assertRaisesRegex(archive.Refused, error):
                            archive.check_folder(candidate)
                    self.assertEqual(tree(self.base), before)
                finally:
                    shutil.rmtree(candidate)

    def test_normalized_name_collisions_are_refused_even_on_case_sensitive_disks(self):
        _, folder = self.source()
        before = tree(self.base)
        scan = os.scandir

        @contextmanager
        def second_spelling(fd):
            with scan(fd) as entries:
                items = list(entries)
                for entry in items:
                    if entry.name == "README.md":
                        items.append(SimpleNamespace(name="readme.md", stat=entry.stat))
                        break
                yield items

        # On a case-insensitive volume the filesystem may prevent creating both names in the fixture.
        with mock.patch.object(os, "scandir", second_spelling):
            with self.assertRaisesRegex(archive.Refused, "same name"):
                archive.check_folder(folder)
        self.assertEqual(tree(self.base), before)

    def test_a_link_may_lead_to_the_folder_but_not_be_it(self):
        _, good = self.source()
        alias, parent = self.base / "alias", self.base / "parent"
        alias.symlink_to(good)
        parent.symlink_to(self.base)
        with self.assertRaisesRegex(archive.Refused, "real folder"):
            archive.check_folder(alias)
        self.assertEqual(archive.check_folder(parent / good.name)["documents"], 1)
        for bad in (good / "README.md", self.base / "missing"):
            with self.assertRaisesRegex(archive.Refused, "real folder"):
                archive.check_folder(bad)

    def test_finder_metadata_is_ignored_and_human_files_are_only_hashed(self):
        _, folder = self.source()
        for name in ("README.md", "excluded.json"):
            (folder / name).write_bytes(b"\xff")
        checksums(folder)
        for name in (".DS_Store", "._README.md", "Icon\r"):
            (folder / name).write_bytes(b"anything")
        (folder / "__MACOSX").mkdir()
        self.assertEqual(archive.check_folder(folder)["documents"], 1)

    def test_text_reader_checks_again_and_restore_never_swaps_in_changed_text(self):
        _, folder = self.source()
        archive._path().unlink()
        rows, reader = archive_folder.read(folder)
        rev = rows["documents"][0]["revisions"][0]
        (folder / rev["file"]).write_bytes(b"x lighthouse\n")
        with self.assertRaisesRegex(archive_folder.Invalid, "does not match"):
            reader(rev["sha"])
        with mock.patch.object(archive, "_read_folder", return_value=(rows, reader)):
            with self.assertRaisesRegex(archive.Refused, "does not match"):
                archive.restore(folder)
        self.assertFalse(archive._path().exists())
        self.assertEqual(list(archive._root().glob(".part-*")), [])
