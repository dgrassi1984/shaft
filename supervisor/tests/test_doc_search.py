"""Full-text document search with a temporary index and invented Markdown."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlencode

from supervisor import app_api, archive, core, display_names, doc_search, docs, order, web

URL = "/app/v1/search/docs"


class DocSearchTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup, self.roots = base / "sup", base / "roots"
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(core, "INSTANCES", self.roots))
        self.enterContext(mock.patch.object(web, "paired_device", side_effect=lambda d, s: (d, s) == ("device", "token")))
        self.index = self.sup / "web/doc-search/index.sqlite3"

    def doc(self, path, text, name="example", mtime=None):
        root = self.roots / name
        (root / "shaft").mkdir(parents=True, exist_ok=True)
        (root / ".git").touch()
        file = root / docs.DIR / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        if mtime is not None:
            os.utime(file, (mtime, mtime))
        return file

    def request(self, params, bearer=True):
        headers = {"Authorization": "Bearer device.token"} if bearer else {}
        return app_api.route(web.Request("GET", URL + "?" + urlencode(params), headers))

    def search(self, q, **params):
        response = self.request({"q": q, **params})
        self.assertEqual(response.status, 200, response.body)
        return json.loads(response.body)

    def test_find_the_rendered_phrase_with_literal_text_and_timestamp(self):
        file = self.doc("plan.md", '**Perché**   l’alba [qui](https://example.test/hidden)', mtime=1000)
        answer = self.search("  PERCHE   L’ALBA  ")
        self.assertEqual(answer, {"q": "PERCHE   L’ALBA", "total": 1, "skipped": 0, "results": [
            {"instance": "example", "path": "plan.md", "title": "plan.md", "mtime": app_api.stamp(1000),
             "sha": docs.sha(file.read_bytes()), "matches": 1,
             "passages": [{"before": "", "match": "Perché   l’alba", "after": " qui", "occurrence": 0}]}]})
        self.assertEqual(self.search("hidden")["total"], 0)

    def test_rank_title_then_phrase_then_same_line_then_split_and_limit(self):
        self.doc("split.md", "red\n\nblue\n\nred\n\nred\n\nred", mtime=600)
        self.doc("same line.md", "blue and red", mtime=500)
        self.doc("new phrase.md", "red\u00a0  blue", mtime=400)
        self.doc("old phrase.md", "red blue", mtime=300)
        self.doc("Red Blue.md", "red", mtime=200)
        self.doc("title only Red Blue.md", "neither", mtime=100)
        self.doc("partial.md", "blue", mtime=100)
        answer = self.search("red blue")
        self.assertEqual(answer["total"], 5)
        self.assertEqual([r["path"] for r in answer["results"]],
                         ["Red Blue.md", "new phrase.md", "old phrase.md", "same line.md", "split.md"])
        self.assertEqual(answer["results"][1]["passages"][0]["match"], "red\u00a0  blue")
        self.assertEqual(answer["results"][-1]["matches"], 5)
        self.assertEqual(len(answer["results"][-1]["passages"]), 3)
        limited = self.search("red blue", limit=1)
        self.assertEqual((limited["total"], limited["results"]), (5, answer["results"][:1]))

    def test_passages_rank_by_phrase_then_distinct_terms_then_position(self):
        """Beside the phrase, a passage holding one of its words ("The") says nothing and is left out."""
        def passages(text):
            self.doc("passages.md", text)
            return [(p["match"], p["after"]) for p in self.search("red blue")["results"][0]["passages"]]
        lines = "red\n\nblue lies near red\n\nred with blue\n\n"
        self.assertEqual(passages(lines + "red blue"), [("red blue", "")])
        self.assertEqual(passages(lines), [("blue", " lies near red"), ("red", " with blue")])
        self.assertEqual(passages("red\n\nblue\n\nred again"), [("red", ""), ("blue", ""), ("red", " again")])

    def test_short_terms_and_punctuation_are_literals(self):
        self.doc("marks.md", 'An ID has `a"b` and `100%*[Q]`.')
        for q in ("id", 'a"b', "100%*[q]", 'id a"b 100%*[Q]', "*["):
            with self.subTest(q=q):
                self.assertEqual(self.search(q)["total"], 1)
        self.assertEqual(self.search("id absent")["total"], 0)

    def test_literal_occurrences_preserve_accents_and_count_across_cells(self):
        """Counting accent-folded hits would silently select a different occurrence in the editor."""
        self.doc("counts.md", "Perche\n\nPerché\n\npERCHÉ\n\nPerché oggi\n\nPerche oggi")
        passages = self.search("perche oggi")["results"][0]["passages"]
        self.assertEqual([(p["match"], p["occurrence"]) for p in passages],
                         [("Perché oggi", 0), ("Perche oggi", 0)])
        self.doc("counts.md", "Perche\n\nPerché\n\npERCHÉ")
        passages = self.search("perche")["results"][0]["passages"]
        self.assertEqual([(p["match"], p["occurrence"]) for p in passages],
                         [("Perche", 0), ("Perché", 0), ("pERCHÉ", 1)])
        self.doc("counts.md", "| aaa | aaaa |\n| --- | --- |\n| aa | . |")
        passages = self.search("aa")["results"][0]["passages"]
        self.assertEqual([p["occurrence"] for p in passages], [0, 1, 3])

    def test_folding_expansions_keep_original_offsets(self):
        """Folded offsets can silently select the wrong original text, especially after an expansion."""
        self.doc("folds.md", "ﬁ lead Straße İ cafe\u0301 done")
        for q, before, match, after in (
            ("strasse i cafe", "ﬁ lead ", "Straße İ cafe\u0301", " done"),
            ("fi lead", "", "ﬁ lead", " Straße İ cafe\u0301 done"),
            ("cafe", "ﬁ lead Straße İ ", "cafe\u0301", " done"),
        ):
            with self.subTest(q=q):
                passage = self.search(q)["results"][0]["passages"][0]
                self.assertEqual(passage, {"before": before, "match": match, "after": after, "occurrence": 0})

    def test_cells_separate_phrases_and_context_stops_at_word_boundaries(self):
        self.doc("table.md", "| north | south |\n| --- | --- |\n| west | east |", mtime=200)
        self.doc("phrase.md", "north south", mtime=100)
        rows = self.search("north south")["results"]
        self.assertEqual([r["path"] for r in rows], ["phrase.md", "table.md"])
        self.assertEqual([(p["before"], p["match"], p["after"]) for p in rows[1]["passages"]],
                         [("", "north", ""), ("", "south", "")])
        self.doc("context.md", "abcde " * 18 + "NEEDLE" + " abcde" * 18)
        p, = self.search("needle")["results"][0]["passages"]
        self.assertEqual((p["before"], p["after"]), (" " + "abcde " * 13, " abcde" * 13 + " "))

    def test_sync_changes_titles_paths_and_deletions_without_rereading_unchanged_sources(self):
        """An old FTS row can silently keep indexing content after its source changes or disappears."""
        file = self.doc("old.md", "formerly body")
        self.assertEqual(self.search("formerly old")["total"], 1)
        with mock.patch.object(docs, "read", wraps=docs.read) as read:
            display_names.set_title(order._doc_pin_id("example", "old.md"), "Renamed title")
            self.assertEqual(self.search("formerly old")["total"], 0)
            self.assertEqual(self.search("formerly renamed")["total"], 1)
            read.assert_not_called()
        file.write_text("updated body")
        self.assertEqual(self.search("formerly")["total"], 0)
        self.assertEqual(self.search("updated")["total"], 1)
        moved = file.rename(file.with_name("new.md"))
        self.assertEqual(self.search("updated")["results"][0]["path"], "new.md")
        moved.unlink()
        self.assertEqual(self.search("updated")["total"], 0)
        self.doc("last.md", "remove the instance")
        self.assertEqual(self.search("remove")["total"], 1)
        shutil.rmtree(self.roots / "example")
        self.assertEqual(self.search("remove")["total"], 0)

    def test_forget_leaves_no_index_and_the_next_search_makes_it_again(self):
        gone = self.doc("body.md", "purge me")
        self.doc("other.md", "leave me", name="example-other")
        self.search("me")
        shutil.rmtree(gone.parents[2])
        doc_search.forget()
        self.assertEqual([p.name for p in self.index.parent.iterdir()], ["index.lock"])
        self.assertEqual([r["instance"] for r in self.search("me")["results"]], ["example-other"])

    def test_a_deleted_or_rewritten_document_leaves_no_trigram_in_the_file(self):
        """FTS5 keeps a deleted row's terms until a merge: PRAGMA secure_delete alone left readable fragments."""
        gone, rewritten = self.doc("gone.md", "\u0416\u0429\u042a"), self.doc("kept.md", "\u0531\u0532\u0533")
        for i in range(20):
            self.doc(f"{i}.md", f"ordinary text {i}")
        self.search("ordinary")
        traces = [c.encode() for c in "\u0436\u0449\u044a\u0561\u0562\u0563"]      # as folded
        self.assertTrue(all(c in self.index.read_bytes() for c in traces))
        gone.unlink()
        rewritten.write_text("new words")
        self.assertEqual(self.search("new words")["total"], 1)
        self.assertEqual([c for c in traces if c in self.index.read_bytes()], [])

    def test_paused_instance_and_skipped_documents(self):
        self.doc("good.md", "included")
        self.doc("big.md", "x" * (docs.MAX_BYTES + 1))
        self.doc("unreadable.md", "included")
        self.sup.mkdir()
        (self.sup / "paused-example").touch()
        read_beneath = docs.read_beneath

        def read(root, parts, *args):
            if parts[-1] == "unreadable.md":
                raise PermissionError("test refusal")
            return read_beneath(root, parts, *args)

        with mock.patch.object(docs, "read_beneath", side_effect=read):
            answer = self.search("included")
        self.assertEqual((answer["total"], answer["skipped"]), (1, 2))
        self.assertEqual(answer["results"][0]["path"], "good.md")

    def test_failed_instance_and_changed_document_do_not_return_old_hits(self):
        """A failed refresh must not serve old content alongside healthy results."""
        self.doc("a.md", "clover")
        changed = self.doc("b.md", "clover", name="example-two")
        self.doc("c.md", "clover", name="example-three")
        self.assertEqual(self.search("clover")["total"], 3)
        changed.write_text("changed clover")
        listing, read = docs._listing, docs.read

        def list_docs(name, **kwargs):
            if name == "example":
                raise OSError("listing failed")
            return listing(name, **kwargs)

        def read_doc(name, path):
            if name == "example-two":
                raise OSError("read failed")
            return read(name, path)

        with mock.patch.object(docs, "_listing", side_effect=list_docs), mock.patch.object(docs, "read", side_effect=read_doc):
            answer = self.search("clover")
        self.assertEqual((answer["total"], answer["skipped"]), (1, 2))
        self.assertEqual(answer["results"][0]["instance"], "example-three")

    def test_damaged_and_old_indexes_rebuild(self):
        self.doc("good.md", "clover")
        self.search("clover")
        self.index.write_bytes(b"not a database")
        self.assertEqual(self.search("clover")["total"], 1)
        self.assertEqual((self.index.parent.stat().st_mode & 0o777, self.index.stat().st_mode & 0o777), (0o700, 0o600))
        with sqlite3.connect(self.index) as db:
            db.execute("PRAGMA user_version=999")
        self.assertEqual(self.search("clover")["total"], 1)
        self.assertEqual((self.sup / "supervisor.log").read_text().count("rebuilding index"), 2)

    def test_many_documents_moved_or_rewritten_make_a_new_index(self):
        """Taken out one at a time, a renamed folder of 500 held every search for 50 s."""
        limit = doc_search._MAX_TAKEN
        folder = self.doc("one/0.md", "clover 0").parent
        for i in range(1, limit + 1):
            self.doc(f"one/{i}.md", f"clover {i}")
        self.search("clover")
        made = self.index.stat().st_ino
        log = self.sup / "supervisor.log"

        def change(step, act, rebuilt):
            before = log.read_text().count("rebuilding index") if log.exists() else 0
            act()
            with self.subTest(step=step), mock.patch.object(doc_search, "_drop", wraps=doc_search._drop) as drop:
                answer = self.search("clover", limit=100)
                self.assertEqual((answer["total"], answer["skipped"]), (len(list(folder.parent.rglob("*.md"))), 0))
                self.assertEqual(log.read_text().count("rebuilding index") - before if log.exists() else 0, rebuilt)
                self.assertLessEqual(drop.call_count, limit)
            return answer

        def rewrite(files, word):
            for file in files:
                file.write_text(f"clover {word}")

        files = sorted(folder.iterdir())
        change("rewritten, at the limit", lambda: rewrite(files[:limit], "first"), 0)
        self.assertEqual(self.index.stat().st_ino, made)
        change("rewritten, past it", lambda: rewrite(files, "second"), 1)
        self.assertEqual(self.search("first")["total"], 0)
        answer = change("folder renamed", lambda: folder.rename(folder.with_name("two")), 1)
        self.assertEqual({r["path"].split("/")[0] for r in answer["results"]}, {"two"})
        self.doc("kept.md", "clover")
        self.search("clover")
        change("folder deleted", lambda: shutil.rmtree(folder.with_name("two")), 1)

    def test_an_index_that_lacks_a_table_is_made_again(self):
        """"no such table" is no corruption to SQLite: every later search failed."""
        self.doc("good.md", "clover")
        for table in ("folded", "records", "folded_data"):
            with self.subTest(table=table):
                self.search("clover")
                db = sqlite3.connect(self.index)
                if table == "folded_data":      # a shadow table goes only behind FTS5's back
                    db.execute("PRAGMA writable_schema=ON")
                    db.execute("DELETE FROM sqlite_master WHERE name='folded_data'")
                else:
                    db.execute(f"DROP TABLE {table}")
                db.commit()
                db.close()
                self.assertEqual(self.search("clover")["total"], 1)

    def test_an_instance_never_listed_is_counted_as_skipped(self):
        """On the first search nothing was known of it: the answer read as "no matches, nothing skipped"."""
        self.doc("a.md", "clover")
        with mock.patch.object(docs, "_listing", side_effect=OSError("listing failed")):
            answer = self.search("clover")
        self.assertEqual((answer["total"], answer["skipped"]), (0, 1))

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_a_folder_that_cannot_be_opened_is_counted_as_skipped(self):
        folder = self.doc("closed/a.md", "clover").parent
        self.addCleanup(folder.chmod, 0o700)
        for closed in (folder, folder.parent):
            closed.chmod(0)
            try:
                answer = self.search("clover")
            finally:
                closed.chmod(0o700)
            self.assertEqual((answer["total"], answer["skipped"]), (0, 1))
        self.assertEqual(self.search("clover")["total"], 1)

    def test_concurrent_searches_share_one_index(self):
        self.doc("one.md", "clover")
        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = list(pool.map(self.search, ["clover"] * 8))
        self.assertEqual([a["total"] for a in answers], [1] * 8)
        self.assertTrue(all(a == answers[0] for a in answers))

    def test_default_limit(self):
        for i in range(51):
            self.doc(f"{i}.md", "clover")
        answer = self.search("clover")
        self.assertEqual((len(answer["results"]), answer["total"]), (50, 51))

    def test_one_instance_alone_is_searched_before_the_limit(self):
        """Filtering the answer in the app would silently lose an instance whose documents fall past the limit."""
        for i in range(3):
            self.doc(f"{i}.md", "clover", mtime=2000 + i)
        self.doc("old.md", "clover", name="example-two", mtime=1000)
        self.doc("big.md", "x" * (docs.MAX_BYTES + 1))
        answer = self.search("clover", limit=1, instance="example-two")
        self.assertEqual(([r["path"] for r in answer["results"]], answer["total"], answer["skipped"]), (["old.md"], 1, 0))
        self.assertEqual(self.search("clover", instance="example")["skipped"], 1)
        missing = self.request({"q": "clover", "instance": "nobody"})
        self.assertEqual((missing.status, json.loads(missing.body)["error"]["code"]), (404, "no_instance"))

    def test_the_archive_is_searched_only_for_an_app_that_asks(self):
        """A result that an older app opens by its path would be a page that is not there."""
        self.doc("kept.md", "the needle")
        doc = archive.add("example", "kept.md")
        (self.roots / "example" / docs.DIR / "kept.md").unlink()
        self.assertEqual(self.search("needle")["results"], [])
        row, = self.search("needle", archive=1)["results"]
        self.assertEqual((row["archive"], row["path"]), (doc, "kept.md"))
        self.assertRegex(row["mtime"], r"^\d{4}-\d\d-\d\dT")

    def test_bad_requests_and_bearer(self):
        for params in ({}, {"q": " x "}, {"q": "x" * 201},
                       *({"q": "ok", "limit": value} for value in ("", "0", "101", "-1", "1.5", "no", " 2"))):
            with self.subTest(params=params):
                response = self.request(params)
                self.assertEqual((response.status, json.loads(response.body)["error"]["code"]), (400, "bad_request"))
        self.assertEqual(self.request({"q": "ok"}, bearer=False).status, 401)
        self.assertFalse(self.index.exists())
