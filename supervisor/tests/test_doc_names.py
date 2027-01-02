"""A document may have letters of any alphabet in its name. macOS hands the same name back as it was written, with "à" as
one character or as two: it is one document all the same, and everything kept of it is found by either."""
from __future__ import annotations

import json
import os
import unicodedata
from unittest import mock

from supervisor import (archive, archive_access as aa, archive_intake as intake, artifacts, doc_comments, doc_favorites, doc_history, docs, jobs,
                        matured, outcomes, page_seen, pinned_cards, use_regrade, web_chat)
from supervisor.tests import test_archive_intake

ONE = "Attività/Perché è così.md"
TWO = unicodedata.normalize("NFD", ONE)
assert ONE != TWO


class NameTest(test_archive_intake.Base):
    def test_it_is_one_document_by_either_spelling(self):
        for stored, asked in ((ONE, TWO), (TWO, ONE)):
            with self.subTest(stored=ascii(stored)):
                self.doc("# Uno\n\nIl testo.\n", stored)
                self.assertEqual([d["path"] for d in docs.listing("wisp")], [ONE])
                text, sha = docs.read("wisp", asked)
                docs.write("wisp", asked, text + "Altro.\n", sha)
                self.assertEqual([d["path"] for d in docs.listing("wisp")], [ONE])
                self.assertEqual(self.file(stored).read_text(), "# Uno\n\nIl testo.\nAltro.\n")
                self.assertEqual(doc_history.rows("wisp", docs._rel(asked)), doc_history.rows("wisp", docs._rel(stored)))
                self.assertGreaterEqual(len(doc_history.rows("wisp", ONE)), 2)
                doc_favorites.set_favorite("wisp", asked, True)
                self.assertEqual(doc_favorites.favorites("wisp"), [ONE])
                doc_comments.add_thread("wisp", "p-" + "a" * 16, asked, None, docs.read("wisp", ONE)[1], "Che vuol dire?")
                self.assertEqual([t["doc"] for t in doc_comments.threads("wisp", docs._rel(stored))], [ONE])
                doc_comments.close_threads("wisp", ONE)
                docs.rename("wisp", asked, "Il perché")
                self.assertEqual(docs.listing("wisp")[0]["title"], "Il perché")
                docs.remove("wisp", asked, docs.read("wisp", ONE)[1])
                self.assertEqual(docs.listing("wisp"), [])

    def test_listing_and_taking_in_rename_no_file(self):
        self.doc("a\n", TWO)
        names = lambda: [f for _, folders, files in os.walk(self.file("")) for f in (*folders, *files)]      # noqa: E731
        was = names()
        self.assertEqual(was[-1], TWO.rpartition("/")[2])
        docs.listing("wisp")
        self.fill()
        self.assertEqual(names(), was)

    def test_it_enters_the_archive_once_and_is_found_moved_shared_and_restored(self):
        self.instance("moth")
        self.doc("# Uno\n\nIl testo.\n", TWO)
        self.fill()
        self.fill()
        [doc] = self.of("wisp").values()
        self.assertEqual((doc["path"], doc["file"]), (ONE, "there"))
        self.assertEqual(self.why(), {})
        self.doc("# Uno\n\nIl testo, cambiato.\n", ONE)
        self.fill()
        [doc] = self.of("wisp").values()
        self.assertIn("cambiato", archive.version(doc["id"], archive.versions(doc["id"])[0]["id"])["text"])
        new = "Attività/Com è andata.md"
        self.file(ONE).rename(self.file(unicodedata.normalize("NFD", new)))
        self.fill()
        self.assertEqual({d["id"]: d["path"] for d in self.of("wisp").values()}, {doc["id"]: new})
        late = self.base / "late"
        archive.export(late)
        archive.check_folder(late)
        archive._path().unlink()
        archive.restore_folder(late)
        self.assertEqual({d["id"]: d["path"] for d in self.of("wisp").values()}, {doc["id"]: new})

    def test_who_may_see_its_section_reads_it_and_nobody_else(self):
        self.instance("moth")
        self.doc("# Uno\n\nIl testo.\n", TWO)
        self.fill()
        [doc] = self.of("wisp").values()
        with self.assertRaises(aa.NotVisible):
            aa.read("moth", doc["id"])
        aa.change_access("moth", doc["section"], "read")
        self.assertIn("Il testo.", aa.read("moth", doc["id"]))

    def test_leaving_it_or_its_folder_out_holds_by_either_spelling(self):
        self.doc("uno\n", TWO)
        intake.leave_out("wisp", "document", ONE, True)
        self.fill()
        self.assertEqual((self.of("wisp"), self.why()), ({}, {ONE: "left_out"}))
        intake.leave_out("wisp", "document", TWO, False)
        intake.leave_out("wisp", "folder", unicodedata.normalize("NFD", "Attività"), True)
        self.fill()
        self.assertEqual(self.of("wisp"), {})
        intake.leave_out("wisp", "folder", "Attività", False)
        self.fill()
        self.assertEqual(set(self.of("wisp")), {ONE})

    def test_an_instance_may_name_it_either_way(self):
        self.doc("uno\n", TWO)
        for asked in (ONE, TWO):
            self.assertEqual(pinned_cards._pin_content("wisp", "Una", "Testo", f"{docs.DIR}/{asked}", False)["open"], f"{docs.DIR}/{ONE}")
            cards, _ = web_chat._own_cards("wisp", {"docs": [asked], "docs_created": [asked], "artifacts": [], "artifacts_created": []},
                                           [], [])
            self.assertEqual(cards, [{"path": ONE, "created": True}])
            named = set()
            matured._paths({"cmd": f"cat {docs.DIR}/{asked.split('/')[0]}/x.md", "path": f"{docs.DIR}/{asked}"}, named)
            self.assertLessEqual({f"{docs.DIR}/{ONE}", f"{docs.DIR}/Attività/x.md"}, named)
            self.assertEqual(docs.digest("wisp", asked), docs.read("wisp", ONE)[1])
            episode = {"tools": [{"tool": "write_file", "args": json.dumps({"path": f"{docs.DIR}/{asked}"}), "result": "ok"}]}
            self.assertEqual(use_regrade._written(episode), {f"{docs.DIR}/{ONE}"})

    def test_one_seen_by_the_operator_is_seen_by_either_spelling(self):
        self.doc("uno\n", TWO)
        with mock.patch.object(artifacts, "snapshot", return_value={}):
            self.assertEqual(set(page_seen.baseline("wisp")["docs"]), {ONE})
        self.doc("due parole\n", TWO)
        rows = lambda: [d["changed"] for d in page_seen.listing("wisp", "docs", docs.listing("wisp"))]       # noqa: E731
        self.assertEqual(rows(), [True])
        self.assertTrue(page_seen.mark("wisp", "docs", TWO, docs.read("wisp", ONE)[1]))
        self.assertEqual(rows(), [False])

    def test_a_job_that_spells_its_target_otherwise_publishes_to_the_same_document(self):
        plugin = self.file("").parents[1] / "plugins/daily"
        plugin.mkdir(parents=True)
        (plugin / "main.py").write_text("")
        seen = []
        for target in (ONE, TWO):
            publishes = {f"{docs.DIR}/{target}": "a.md"}
            (plugin / "plugin.json").write_text(json.dumps({"schedule": {"every_minutes": 60, "publishes": publishes}}))
            [job] = jobs.declared("wisp", plugin.parents[1], committed=True)[0]
            seen.append(job["publishes"])
        self.assertEqual(seen, [{f"{docs.DIR}/{ONE}": "a.md"}] * 2)

    def test_it_is_found_in_a_text_in_any_alphabet(self):
        for name in (ONE, "योजना.md", "แผน.md", "計画.md", "Verbale dell'incontro.md", "Costi, gennaio (1).md"):
            self.assertEqual(outcomes.NAMED.findall(f"Ho scritto notes/docs/{name}, guarda."), [f"notes/docs/{name}"])
        text = "(vedi notes/docs/a.md, notes/docs/b c.md) e 'notes/docs/d.md', non notes/docs/x, notes/docs/e.md"
        self.assertEqual(outcomes.NAMED.findall(text), [f"notes/docs/{n}.md" for n in ("a", "b c", "d", "e")])
        self.assertEqual(outcomes._plain("[il piano](notes/docs/piano%20(1).md) è qui"), "il piano è qui")
        for link in (r"[x](https://example.test/a\(b)", "[x](a(b)", "[x](a(b)c)", "[x](u)"):
            self.assertEqual(outcomes._plain(link), "x")
        matured._paths(f'cat "notes/docs/Verbale dell’incontro (1).md"', found := set())
        self.assertIn("notes/docs/Verbale dell’incontro (1).md", found)
        self.assertEqual(matured.TOKEN.findall("cat notes/docs/योजना.md; ls"), ["notes/docs/योजना.md"])

    def test_deep_ones_and_one_under_another_docs_folder_are_listed_opened_and_taken_in(self):
        """"notes/docs/" was taken off a second time: the list named another document, or none."""
        names = {"a/b/c/d/e/f/g/h.md", "notes/docs/plan.md", "plan.md"}
        for name in names:
            self.doc(f"# {name}\n", name)
        self.assertEqual({d["path"]: self.file(d["path"]).stat().st_size for d in docs.listing("wisp")},
                         {n: len(f"# {n}\n") for n in names})
        self.fill()
        self.assertEqual((set(self.of("wisp")), self.state()["waiting"]), (names - {"notes/docs/plan.md"}, 0))
        self.assertEqual(self.why(), {"notes/docs/plan.md": "failed"})                   # told, not waited for

    def test_what_may_be_a_name(self):
        for name in ("attività.md", "Ünï 2.md", "план.md", "計画.md", "योजना.md", "a_b-c.md", "verbale dell'incontro.md", "verbale dell’incontro.md",
                     "Costi, gennaio.md", "Piano (1).md", "a (b) c (d)/e.md", "a/b/c/d/e/f/g/h.md"):
            self.assertEqual(docs._rel(unicodedata.normalize("NFD", name)), unicodedata.normalize("NFC", name))
        for name in (".nascosto.md", "a/../b.md", "a//b.md", "/a.md", "è\u202e.md", "a\u00a0b.md", "a\nb.md", "a\u200bb.md", "«a».md",
                     "\u0301a.md", "a\ufe0f.md", "a\u034f.md", "a\u3164.md", "a\U00013441.md", "a?.md", "a&b.md", "a(1.md", "a)b(.md", "a((1)).md", "(.md", "'a.md", "a;b.md", "a\"b.md", "a`b.md", "a$b.md", "a\\b.md", "a\x00.md", "a/b/c/d/e/f/g/h/i.md", "è.txt"):
            with self.assertRaises(docs.Refused, msg=ascii(name)):
                docs._rel(name)
