"""Labels, links and citations of the archive (archive_about.py): the operator's hand wins, a citation stays on its version, and
an instance learns nothing of what it was not given."""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from unittest import mock

from supervisor import actions, archive, archive_about as about, archive_access as aa, archive_folder, broker, jobs, web_md
from supervisor.tests.test_archive import Base
from supervisor.tests.test_archive_access import HIDDEN, AccessTest


def version():
    with sqlite3.connect(archive._path()) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def rows(table):
    with archive._db() as db:
        return [dict(r) if hasattr(r, "keys") else tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3")]


def anchor(exact, **around):
    return {"exact": exact, "prefix": "", "suffix": "", "start": 0, **around}


class AboutBase(Base):
    def setUp(self):
        super().setUp()
        about._followed.clear()
        self.doc("one\n\ntwo words\n\nthree\n")
        self.doc("other\n\nhas a passage here\n\nend\n", "other.md")
        self.a, self.b = archive.add("wisp", "plan.md"), archive.add("wisp", "other.md")

    def put(self, *labels, doc=None):
        return about.change_labels(doc or self.a, list(labels), [])

    def off(self, *labels, doc=None):
        return about.change_labels(doc or self.a, [], list(labels))

    def by(self, name, change, *args, **kw):
        with archive._db(write=True) as db:
            return change(db, *args, by=name, **kw)

    def cite(self, exact="a passage", doc=None, target=None, **around):
        target = target or self.b
        return about.link(doc or self.a, target, "cites", archive.read(target)["sha"], anchor(exact, **around))

    def names(self, doc=None):
        return [(one["kind"], one["name"]) for one in archive.read(doc or self.a)["labels"]]


class LabelTest(AboutBase):
    def test_an_archive_without_labels_stays_as_the_version_before_wrote_it(self):
        self.assertEqual(version(), 1)
        self.off(("tag", "house"))
        self.assertEqual((archive.listing()["documents"][0]["labels"], about.rename("tag", "house", "home"), version()), ([], 0, 1))
        self.put(("tag", "house"))
        self.assertEqual(version(), 2)
        self.assertEqual(self.names(), [("tag", "house")])
        self.assertEqual(self.names(self.b), [])

    def test_two_first_labels_at_once_are_both_kept(self):
        go = threading.Barrier(6)
        failed = []

        def one(i):
            go.wait()
            try:
                self.put(("tag", f"t{i}"))
            except Exception as e:      # noqa: BLE001
                failed.append(e)
        threads = [threading.Thread(target=one, args=(i,)) for i in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((failed, len(self.names())), ([], 6))

    def test_what_a_label_may_be(self):
        for kind, name in (("tag", ""), ("tag", "  "), ("tag", "x" * 81), ("tag", "a\x00b"), ("colour", "red"), ("tag", None),
                           ("date", "2026-13"), ("date", "2026-02-30"), ("date", "0000"), ("date", "26-01"), ("date", "٢٠٢٦"),
                           ("date", "2026-1")):
            with self.subTest(kind=kind, name=name), self.assertRaises(archive.Refused):
                self.put((kind, name))
        self.assertEqual(version(), 1)
        self.put(("person", "  Ada\n  Bell "), ("date", "2026-02"), ("date", "2024-02-29"), ("tag", "x" * 80))
        self.assertIn(("person", "Ada Bell"), self.names())
        with self.assertRaises(archive.Missing):
            self.put(("tag", "x"), doc="doc_none")
        with self.assertRaisesRegex(archive.Refused, "at most 50"):
            self.put(*[("collection", f"c{i}") for i in range(51)])
        self.assertNotIn(("collection", "c0"), self.names())                  # all or nothing

    def test_a_name_is_one_label_however_it_is_written(self):
        self.put(("collection", "House"))
        self.put(("collection", "house"), doc=self.b)
        self.put(("collection", "HOUSE"))
        self.assertEqual((self.names(), self.names(self.b)), ([("collection", "House")],) * 2)
        self.put(("tag", "Cafe\u0301"), ("tag", "Café"))
        self.assertEqual(len(self.names()), 2)

    def test_the_operator_wins_over_an_instance(self):
        tag = about.clean("tag", "house")
        self.by("moth", about.put, self.a, tag)
        self.assertEqual(archive.read(self.a)["labels"], [{"kind": "tag", "name": "house", "by": "moth"}])
        self.off(("tag", "house"))
        with self.assertRaises(about.Kept):
            self.by("moth", about.put, self.a, tag)
        self.assertEqual(self.names(), [])
        self.by("moth", about.take_off, self.a, tag)                           # nothing there to take off, and the trace stays
        with self.assertRaises(about.Kept):
            self.by("moth", about.put, self.a, tag)
        self.put(("tag", "house"))
        with self.assertRaises(about.Kept):
            self.by("moth", about.take_off, self.a, tag)
        self.by("moth", about.put, self.b, tag)
        self.put(("tag", "house"), doc=self.b)                                 # the operator's now
        with self.assertRaises(about.Kept):
            self.by("moth", about.take_off, self.b, tag)
        self.assertEqual(self.names(self.b), [("tag", "house")])

    def test_a_rename_goes_everywhere_and_brings_nothing_back(self):
        old, new = about.clean("tag", "old"), about.clean("tag", "new")
        self.doc("c\n", "c.md")
        c = archive.add("wisp", "c.md")
        for doc in (self.a, self.b, c):
            self.by("moth", about.put, doc, old)
        self.by("moth", about.put, self.b, new)                                # has both: one stays
        self.put(("tag", "new"), doc=c)
        self.off(("tag", "new"), doc=c)                                        # the operator took the new name off this one
        self.assertEqual(about.rename("tag", "OLD", "new"), 3)
        self.assertEqual([archive.read(d)["labels"] for d in (self.a, self.b, c)],
                         [[{"kind": "tag", "name": "new", "by": "operator"}]] * 2 + [[]])
        for doc in (self.a, self.b, c):
            with self.assertRaises(about.Kept):
                self.by("moth", about.put, doc, old)
        self.assertEqual(about.rename("tag", "new", "NEW"), 2)
        self.assertEqual(self.names(), [("tag", "NEW")])
        self.assertEqual(about.rename("tag", "new", None), 2)
        self.assertEqual(self.names() + self.names(self.b), [])
        with self.assertRaisesRegex(archive.Refused, "each document"):
            about.rename("date", "2026", "2027")

    def test_periods(self):
        iso = lambda text: tuple(d.isoformat() for d in about.period(text))
        for text, want in (("2026", ("2026-01-01", "2026-12-31")), ("2024-02", ("2024-02-01", "2024-02-29")),
                           ("2026-12", ("2026-12-01", "2026-12-31")), ("2026-03-05", ("2026-03-05",) * 2),
                           ("2026-01..2026-04", ("2026-01-01", "2026-04-30")), ("9999", ("9999-01-01", "9999-12-31"))):
            self.assertEqual(iso(text), want, text)
        for text in ("2026..2025", "..2026", "x", "2026..x"):
            with self.subTest(text), self.assertRaises(archive.Refused):
                about.period(text)
        label = [{"kind": "date", "name": "2026"}]
        self.assertTrue(about.within(label, "2020-01-01T00:00:00+00:00", about.period("2026-03")))
        self.assertFalse(about.within(label, "2026-03-01T00:00:00+00:00", about.period("2025")))
        self.assertTrue(about.within([], "2025-03-01T00:00:00+00:00", about.period("2025")))


class LinkTest(AboutBase):
    def test_a_link_is_seen_from_both_sides_and_made_once(self):
        one = about.link(self.a, self.b, "related")
        self.assertEqual((about.link(self.a, self.b, "related"), about.link(self.b, self.a, "related")), (one, one))
        two = about.link(self.a, self.b, "revises")
        self.assertNotEqual(about.link(self.b, self.a, "revises"), two)
        self.assertEqual([(r["way"], r["document"], r["title"], r["words"]) for r in archive.read(self.a)["links"] if r["id"] in (one, two)],
                         [("out", self.b, archive.read(self.b)["title"], None)] * 2)
        self.assertEqual({r["way"] for r in archive.read(self.b)["links"] if r["id"] == one}, {"in"})
        for args in ((self.a, self.a, "related"), (self.a, self.b, "likes"), (self.a, self.b, "cites")):
            with self.subTest(args), self.assertRaises(archive.Refused):
                about.link(*args)
        with self.assertRaises(archive.Missing):
            about.link(self.a, "doc_none", "related")

    def test_the_operator_wins_over_an_instance(self):
        mine = self.by("moth", about.join, self.a, self.b, "related")
        about.unlink(mine)
        for ends in ((self.a, self.b), (self.b, self.a)):
            with self.assertRaises(about.Kept):
                self.by("moth", about.join, *ends, "related")
        self.assertEqual(about.link(self.a, self.b, "related"), mine)
        with self.assertRaises(about.Kept):
            self.by("moth", about.part, mine)
        with self.assertRaises(archive.Missing):
            about.unlink("lnk_none")
        other = self.by("moth", about.join, self.a, self.b, "revises")
        self.by("moth", about.part, other)
        self.assertNotIn(other, str(rows("link")))

    def test_a_citation_stays_on_its_version_and_says_where_the_words_are_today(self):
        link = self.cite()
        first = about.cited(link)
        self.assertEqual((first["anchor"]["exact"], first["changed"], first["now"]), ("a passage", False, {"how": "same", "exact": "a passage"}))
        for text, how, exact in (("new top\n\nother\n\nhas a passage here\n\nend\n", "same", "a passage"),
                                 ("new top\n\nother\n\nhas a longer passage here\n\nend\n", "rewritten", None),
                                 ("new top\n\nother\n\nhas here\n\nend\n", "removed", None)):
            with self.subTest(how):
                self.save(text, "other.md")
                now = about.cited(link)
                self.assertEqual((now["text"], now["version"], now["changed"]), (first["text"], first["version"], True))
                self.assertEqual(now["now"]["how"], how)
                if exact:
                    self.assertEqual(now["now"]["exact"], exact)
                kept = dict(about._followed)
                about._followed.clear()
                self.assertEqual(about.cited(link)["now"], now["now"])         # from the start, and from where it was
                about._followed.update(kept)
        archive.trash(self.b)
        self.assertTrue(about.cited(link)["document"]["trashed"])

    def test_many_versions_are_followed_a_look_at_a_time(self):
        link = self.cite()
        for i in range(4):
            self.save(f"{'top\n\n' * (i + 1)}other\n\nhas a passage here\n\nend\n", "other.md")
            archive.read(self.b)
        seen = []
        with mock.patch.object(about, "FOLLOW_S", 0):
            clock = iter(range(1000))
            with mock.patch.object(about.time, "monotonic", lambda: next(clock)):
                for _ in range(3):
                    seen.append(about.cited(link)["now"]["how"])
        self.assertEqual(seen[0], "unknown")
        self.assertEqual(about.cited(link)["now"]["how"], "same")

    def test_a_look_going_on_puts_nothing_back_after_a_deletion(self):
        link = self.cite()
        find = about.comment_place.find

        def found(*a, **k):
            about.forget()
            return find(*a, **k)
        with mock.patch.object(about.comment_place, "find", found):
            about.cited(link)
        self.assertEqual(len(about._followed), 0)

    def test_the_words_are_checked(self):
        self.save("same\n\nsame\n\nother\n", "other.md")
        for words in ("nowhere", "", " ", "x" * 2001, None, 3):
            with self.subTest(words), self.assertRaises(archive.Refused):
                self.cite(words)
        with self.assertRaisesRegex(archive.Refused, "more than once"):
            self.cite("same")
        self.save("a\n\nsame here\n\na\n\nsame here\n\nother\n", "other.md")
        with self.assertRaisesRegex(archive.Refused, "more than once"):          # bug guarded: the first was taken
            self.cite("same", prefix="a\n", suffix=" here")
        sha = archive.read(self.b)["sha"]
        page = web_md.anchor_text("a\n\nsame here\n\na\n\nsame here\n\nother\n")[0]
        two = [about.link(self.a, self.b, "cites", sha, anchor("same", prefix="a\n", suffix=" here", start=at))
               for at in (page.index("same"), page.rindex("same"))]
        self.assertNotEqual(*two)                                # bug guarded: the second was the first again
        for one in two:
            about.unlink(one)
        for bad in ({"exact": "other", "start": "x"}, {"exact": "other", "prefix": 3}, {"exact": "other", "start": -1}, {"exact": "other"}):
            about.link(self.a, self.b, "cites", archive.read(self.b)["sha"], bad)
        self.assertEqual(len(rows("link")), 3)
        sha = archive.read(self.b)["sha"]
        self.save("new\n", "other.md")
        archive.read(self.b)
        with self.assertRaises(aa.Stale):
            about.link(self.a, self.b, "cites", sha, anchor("other"))

    def test_a_document_deleted_for_good_takes_its_words_along(self):
        link, back = self.cite("a passage"), self.cite("two words", self.b, self.a)
        self.put(("tag", "gone"), doc=self.b)
        about.cited(link)
        archive.trash(self.b)
        archive.purge(self.b)
        [left] = archive.read(self.a)["links"]
        self.assertEqual((left["id"], left["deleted"], left["title"], left["words"], left["version"]), (link, True, None, None, None))
        self.assertEqual(rows("label"), [])
        self.assertNotIn(back, str(rows("link")))
        for path in archive._root().rglob("*"):
            if path.is_file():
                self.assertNotIn(b"a passage", path.read_bytes(), path)
        with self.assertRaises(archive.Missing):
            about.cited(link)
        self.assertEqual(archive.verify(archive._path())["documents"], 1)


class KeepTest(AboutBase):
    def setUp(self):
        super().setUp()
        self.put(("tag", "house"), ("date", "2026"))
        self.off(("tag", "house"))
        self.link = self.cite()
        about.unlink(about.link(self.a, self.b, "related"))
        archive.sync("wisp")

    def both(self):
        return rows("label"), rows("link")

    def folder(self):
        return next(p.parent for p in [archive.export(self.base / "out"), *(self.base / "out").rglob("manifest.json")][1:])

    def test_a_backup_and_a_folder_bring_all_of_it_back(self):
        was = self.both()
        kept, out = archive.backup(), self.folder()
        manifest = json.loads((out / "manifest.json").read_text())
        self.assertEqual(manifest["version"], 2)
        self.assertIn("a passage", next(out.rglob("about.md")).read_text())
        self.put(("tag", "later"))
        archive.restore(kept)
        self.assertEqual(self.both(), was)
        shutil.rmtree(archive._root())
        archive.restore_folder(out)
        self.assertEqual(self.both(), was)
        self.assertEqual(about.cited(self.link)["now"]["how"], "same")
        archive.verify(archive._path())

    def test_a_folder_of_an_archive_without_labels_is_the_one_the_version_before_reads(self):
        with archive._db(write=True) as db:
            db.execute("DELETE FROM label")
            db.execute("DELETE FROM link")
        manifest = json.loads((self.folder() / "manifest.json").read_text())
        self.assertEqual(manifest["version"], 1)
        self.assertNotIn("labels", manifest["documents"][0])

    def test_a_restore_brings_nothing_back_of_what_was_deleted_for_good(self):
        kept, out = archive.backup(), self.folder()
        archive.trash(self.b)
        archive.purge(self.b)
        for restore in (lambda: archive.restore(kept), lambda: (shutil.rmtree(archive._root() / "blobs", True),
                                                               archive._path().unlink(), archive.restore_folder(out))):
            restore()
            self.assertEqual([d["id"] for d in archive.listing()["documents"]], [self.a])
            self.assertNotIn("a passage", str(rows("link")))
            archive.verify(archive._path())

    def test_a_damaged_folder_is_refused(self):
        out = self.folder()
        good = json.loads((out / "manifest.json").read_text())
        doc = next(i for i, d in enumerate(good["documents"]) if d["id"] == self.a)
        for name, change in (
                ("label fold", lambda d: d["labels"][0].update(fold="Other")),
                ("label kind", lambda d: d["labels"][0].update(kind="x")),
                ("label of another", lambda d: d["labels"][0].update(doc=self.b)),
                ("flag", lambda d: d["labels"][0].update(off=2)),
                ("true is no number", lambda d: d["labels"][0].update(off=True)),
                ("unknown target", lambda d: d["links"][0].update(target="doc_" + "0" * 16)),
                ("itself", lambda d: d["links"][0].update(target=self.a)),
                ("words without a version", lambda d: [r.update(rev=None) for r in d["links"]]),
                ("words left of a deleted one", lambda d: d["links"][-1].update(prefix="was there")),
                ("same link twice", lambda d: d["links"].append(d["links"][0])),
                ("no links", lambda d: d.pop("links"))):
            rows_ = json.loads(json.dumps(good))
            change(rows_["documents"][doc])
            with self.subTest(name), self.assertRaises(archive_folder.Invalid):
                archive_folder._references(archive_folder._manifest(json.dumps(rows_).encode()))


class FindTest(AboutBase):
    def test_every_word_in_the_title_or_the_shown_text(self):
        self.assertEqual([r["id"] for r in about.find("PASSAGE")], [self.b])
        [hit] = about.find("passage has")
        self.assertEqual(hit["id"], self.b)
        self.assertTrue(any("passage" in p["match"] or "has" in p["match"] for p in hit["passages"]))
        self.assertEqual((about.find("passage nowhere"), about.find("  ")), ([], []))
        self.assertLessEqual(len(about.find("e")[0]["passages"]), 3)
        archive.trash(self.b)
        self.assertEqual(about.find("passage"), [])


class InstanceTest(AccessTest):
    """`moth` is let in, `wisp` wrote."""
    def setUp(self):
        super().setUp()
        about._followed.clear()
        self.doc("secret words\n\nfour\n", "hidden.md")
        self.hidden = archive.add("wisp", "hidden.md")
        self.doc("target\n\nsome passage here\n", "target.md")
        self.target = archive.add("wisp", "target.md")
        far = aa.create_section("Far")
        aa.move(self.hidden, far, aa.move_preview(self.hidden, far)["token"])

    def label(self, *add, **kw):
        return self.call("label", id=self.id, add=[{"kind": k, "name": n} for k, n in add], **kw)

    def test_only_with_write_and_never_in_a_job_or_a_trial(self):
        for level, tools in (("read", 2), ("propose", 3), ("write", 5)):
            self.grant(level)
            self.assertEqual(len(self.tools()), tools, level)
            self.assertEqual(self.label(("tag", "x"))["ok"], level == "write")
        for tool in ("archive_label", "archive_link"):
            self.assertIn(tool, jobs.OFF_IN_JOBS)
            self.assertIn(tool, broker.ARCHIVE_TOOLS)
            self.assertEqual(actions.OPERATOR_TOOLS[tool], "reversible")
        self.assertEqual(self.call("label", id=self.hidden, add=[{"kind": "tag", "name": "x"}]), HIDDEN)
        self.assertEqual(self.call("label", id="doc_none", add=[{"kind": "tag", "name": "x"}]), HIDDEN)

    def test_no_child_is_named_as_the_operator(self):
        """Bug guarded: bred with that name, an instance's labels passed for the operator's."""
        from supervisor import evolution
        with mock.patch.object(evolution, "instance_root"), mock.patch.object(evolution, "_gene_diff", side_effect=AssertionError):
            self.assertEqual(evolution.breed("moth", "wisp", "operator"), 2)

    def test_it_finds_by_label_and_period(self):
        self.grant("write")
        self.assertIn("tag: house", self.ok("label", id=self.id, add=[{"kind": "tag", "name": "house"}, {"kind": "date", "name": "2020-05"}]))
        for args, there in (({"tag": "HOUSE"}, True), ({"tag": "hous"}, False), ({"collection": "house"}, False), ({"dates": "2020"}, True),
                            ({"dates": "2019..2020-04"}, False), ({"tag": "house", "text": "nowhere"}, False)):
            with self.subTest(args):
                self.assertEqual(self.id in self.ok("find", **args), there)
        self.assertNotIn(self.target, self.ok("find", tag="house"))
        about.change_labels(self.id, [("topic", "Home")], [])
        self.assertEqual([self.id in self.ok("find", topic=t) for t in ("home", "Travel")], [True, False])
        for change in ("add", "remove"):                           # a topic is not the instance's to change
            self.assertIn("topic", self.call("label", id=self.id, **{change: [{"kind": "topic", "name": "Home"}]})["error"])
        self.assertIn("tag: house", self.ok("read", id=self.id))
        self.assertFalse(self.call("find", dates="soon")["ok"])
        self.assertFalse(self.label(("tag", ""))["ok"])

    def test_it_cites_a_version_and_learns_where_the_words_are(self):
        self.grant("write")
        args = {"id": self.id, "to": self.target, "kind": "cites", "quote": "some passage", "version": self.version(self.target)}
        said = self.ok("link", **args)
        self.assertEqual(self.ok("link", **args), said)
        link = said.split()[1].rstrip(".")
        self.assertIn("still there", self.ok("read", id=self.id, link=link))
        self.assertFalse(self.call("link", **{**args, "version": "nope"})["ok"])
        self.assertFalse(self.call("link", **{**args, "quote": "not in it"})["ok"])
        self.save("target\n\nhere\n", "target.md")
        self.assertIn("no longer", self.ok("read", id=self.id, link=link))
        self.assertIn("cited in", self.ok("read", id=self.target, about=True))
        self.assertFalse(self.call("link", id=self.target, remove=link)["ok"])      # it is the other document's
        self.assertIn("gone", self.ok("link", id=self.id, remove=link))

    def test_a_citation_says_nothing_once_its_document_is_out_of_reach(self):
        """Bug guarded: what it might see was looked up once, before the document was brought up to date."""
        self.grant("write")
        link = about.link(self.id, self.target, "cites", archive.read(self.target)["sha"], anchor("some passage"))
        catch_up, far = archive._catch_up, [s["id"] for s in aa.sections() if s["title"] == "Far"][0]

        def moved(doc):
            catch_up(doc)
            with archive._db(write=True) as db:
                db.execute("UPDATE document SET section=? WHERE id=?", (far, doc))
        with mock.patch.object(archive, "_catch_up", moved):
            self.assertEqual(self.call("read", id=self.id, link=link), HIDDEN)

    def test_citing_again_from_a_later_version_says_which_one_it_is(self):
        self.grant("write")
        args = lambda: {"id": self.id, "to": self.target, "kind": "cites", "quote": "some passage", "version": self.version(self.target)}
        first = self.ok("link", **args())
        self.save("target\n\nsome passage here\n\nmore\n", "target.md")
        self.assertIn("another version", again := self.ok("link", **args()))
        self.assertIn(first, again)

    def test_what_it_may_not_see_changes_no_answer(self):
        self.grant("write")
        reads = lambda: [self.ok("find"), self.ok("read", id=self.id), self.ok("read", id=self.id, about=True),
                         self.ok("read", id=self.target, about=True), self.ok("find", tag="house") if labelled else ""]
        labelled = False
        before = reads()
        about.change_labels(self.hidden, [("tag", "house"), ("tag", "private")], [])
        out = about.link(self.id, self.hidden, "related")
        cite = about.link(self.hidden, self.id, "cites", archive.read(self.id)["sha"], anchor("two"))
        self.assertEqual(reads(), before)
        labelled = True
        self.assertNotIn(self.hidden, "".join(reads()))
        for args in ({"id": self.id, "link": out}, {"id": self.id, "link": cite}, {"id": self.id, "link": "lnk_none"}):
            self.assertEqual(self.call("read", **args), HIDDEN)
        gone = self.call("link", id=self.id, remove="lnk_none")
        self.assertFalse(gone["ok"])
        self.assertEqual(self.call("link", id=self.id, remove=out), gone)
        self.assertEqual(self.call("link", id=self.id, to=self.hidden, kind="related"), HIDDEN)
        self.assertEqual(self.call("link", id=self.id, to="doc_none", kind="related"), HIDDEN)

    def test_an_instance_takes_away_only_its_own(self):
        """Bug guarded: one that could write took off what another instance had put on."""
        self.grant("write")
        theirs, mine = about.clean("tag", "theirs"), about.clean("tag", "mine")
        with archive._db(write=True) as db:
            about.put(db, self.id, theirs, "tundra")
            about.put(db, self.id, mine, "tundra")
            link = about.join(db, self.id, self.target, "related", "tundra")
            rev = db.execute("SELECT id FROM revision WHERE doc=?", (self.target,)).fetchone()[0]
            cited = about.join(db, self.id, self.target, "cites", "tundra", rev, anchor("some passage"))
        self.ok("label", id=self.id, add=[{"kind": "tag", "name": "mine"}])                        # there already, and not its own
        for name in ("theirs", "mine"):
            self.assertIn("another instance", str(self.call("label", id=self.id, remove=[{"kind": "tag", "name": name}])))
        for one in (link, cited):
            self.assertIn("another instance", str(self.call("link", id=self.id, remove=one)))
        # A citation of another's from an earlier version is not in the way of its own
        self.save("target\n\nsome passage here\n\nmore\n", "target.md")
        own = self.ok("link", id=self.id, to=self.target, kind="cites", quote="some passage", version=self.version(self.target))
        self.assertNotIn(cited, own)
        about.unlink(cited)                                      # and taking that one away says nothing of this one
        self.assertEqual(self.ok("link", id=self.id, to=self.target, kind="cites", quote="some passage",
                                 version=self.version(self.target)), own)
        self.assertIn("gone", self.ok("link", id=self.id, remove=own.split()[1].rstrip(".")))
        about.change_labels(self.id, [], [("tag", "theirs"), ("tag", "mine")])
        about.unlink(link)
        self.assertEqual((archive.read(self.id)["labels"], archive.read(self.id)["links"]), ([], []))

    def test_what_the_operator_did_stays(self):
        self.grant("write")
        about.change_labels(self.id, [("tag", "kept"), ("tag", "off")], [("tag", "off")])
        about.change_labels(self.id, [], [("tag", "off")])
        self.assertFalse(self.label(("tag", "off"))["ok"])
        self.assertFalse(self.label(remove=[{"kind": "tag", "name": "kept"}])["ok"])
        self.assertFalse(self.label(("tag", "new"), ("tag", "off"))["ok"])
        self.assertEqual([one["name"] for one in archive.read(self.id)["labels"]], ["kept"])      # all or nothing

    def test_every_answer_fits_and_every_page_can_be_asked_for(self):
        self.grant("write")
        for i in range(50):
            about.change_labels(self.id, [(k, f"{i:02}" + "n" * 78) for k in ("collection", "tag", "person")], [])
        found, text, page = self.ok("find"), "", 1
        self.assertLessEqual(len(found), aa.PAGE_CHARS)
        while True:
            answer = self.call("read", id=self.id, about=True, page=page)
            if not answer["ok"]:
                break
            text, page = text + answer["result"], page + 1
        self.assertEqual(sum(f"{i:02}nnn" in text for i in range(50)), 50)
        self.assertGreater(page, 2)


if __name__ == "__main__":
    import unittest
    unittest.main()
