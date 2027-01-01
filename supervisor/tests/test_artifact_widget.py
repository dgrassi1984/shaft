"""The widget reads one artifact or document through the paired app API."""
import json
import os
import unittest
from unittest import mock
from urllib.parse import quote

from supervisor import apns, app_api, artifacts, docexport, docs, web_md
from supervisor.tests import test_app_api


class WidgetTest(test_app_api.AppTest):
    endpoint = "/app/v1/widget/wisp"
    state_url = "/app/v1/artifacts/wisp/state?slug=wish"

    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp" / "notes"
        self.page = self.root / "artifacts" / "wish"
        self.page.mkdir(parents=True)
        (self.page / "index.html").write_text("<title>Wishlist</title>")
        self.file = self.page / "widget.json"
        self.addCleanup(artifacts._cache.clear)
        apns.refresh_widgets.reset_mock()

    def publish(self, summary, *, remove=False):
        data = {"slug": "wish", "op": "remove" if remove else "set", "key": "shaft.widget"}
        if not remove:
            data["json"] = json.dumps(summary)
        return self.api(self.state_url, "POST", data)

    def test_page_publication_keeps_state_and_version_and_only_refreshes_on_change(self):
        self.get(self.state_url, method="POST", data={"slug": "wish", "op": "set", "key": "checked", "json": "true"})
        state = self.get(self.state_url)
        state_file = self.page / "state.json"
        state_stamp = state_file.stat().st_mtime_ns
        before = artifacts.summary("wisp", "wish")
        revision = artifacts.state_revision("wisp", "wish")
        summary = {"text": " Shopping\n today ", "items": [{"text": " Milk "}, {"text": "Bread", "done": True}],
                   "views": ["ignored"]}
        response = self.publish(summary)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), state)
        self.assertEqual(json.loads(state_file.read_text()), {"checked": True})
        self.assertEqual(json.loads(self.file.read_text()),
                         {"text": "Shopping today", "items": [{"text": "Milk"},
                                                             {"text": "Bread", "done": True}]})
        apns.refresh_widgets.assert_called_once_with()
        self.assertEqual(self.get(self.endpoint + "?slug=wish"),
                         {"kind": "artifact", "title": "Wishlist", "text": "Shopping today", "items": ["Milk"],
                          "open": 1, "done": 1, "updated": app_api.stamp(self.file.stat().st_mtime), "problem": ""})
        after = artifacts.summary("wisp", "wish")
        self.assertEqual((after["version"], after["mtime"]), (before["version"], before["mtime"]))
        apns.refresh_widgets.reset_mock()
        self.file.write_text(json.dumps(summary))      # The same summary written with different formatting.
        original = self.file.stat()
        self.assertEqual(self.publish(summary).status, 200)
        self.assertEqual((self.file.stat().st_ino, self.file.stat().st_mtime_ns),
                         (original.st_ino, original.st_mtime_ns))
        apns.refresh_widgets.assert_not_called()
        self.assertEqual(json.loads(self.publish(None, remove=True).body), state)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.publish(None, remove=True).status, 200)
        apns.refresh_widgets.assert_called_once_with()
        self.assertEqual(self.get(self.state_url), state)
        self.assertEqual(state_file.stat().st_mtime_ns, state_stamp)
        self.assertEqual(artifacts.state_revision("wisp", "wish"), revision)

    def test_the_web_page_uses_the_same_widget_store(self):
        cookie = self.paired()
        data = {"slug": "wish", "op": "set", "key": "shaft.widget", "json": '{"items":[{"text":"Milk"}]}'}
        response = self.req("/artifacts/wisp/state", "POST", cookie=cookie, body=json.dumps(data).encode(),
                            headers={"content-type": "application/json", "sec-fetch-site": "same-origin",
                                     "x-csrf-token": self.csrf(cookie)})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), self.get(self.state_url))
        self.assertEqual(self.get(self.endpoint + "?slug=wish")["items"], ["Milk"])
        apns.refresh_widgets.assert_called_once_with()

    def test_invalid_publications_leave_both_files_alone(self):
        self.assertEqual(self.publish({"text": "Milk"}).status, 200)
        apns.refresh_widgets.reset_mock()
        before = self.file.read_bytes()
        for value in (None, [], {"text": 1}, {"text": "x" * 301}, {"items": {}}, {"items": [None]},
                      {"items": [{"text": ""}]}, {"items": [{"text": "x" * 201}]},
                      {"items": [{"text": "Milk", "done": 1}]}, {"items": [{"text": "Milk"}] * 501},
                      {"views": " " * artifacts.MAX_WIDGET}, {"text": "\ud800"}):
            with self.subTest(value=repr(value)[:80]):
                self.error(self.publish(value), 400, "bad_request")
        self.assertEqual(self.file.read_bytes(), before)
        self.assertFalse((self.page / "state.json").exists())
        apns.refresh_widgets.assert_not_called()

    def test_bad_widget_file_reports_a_problem_and_suppresses_markdown_fallback(self):
        (self.page / "index.html").unlink()
        (self.page / "index.md").write_text("- [ ] Milk\n")
        outside = self.root / "summary.json"
        outside.write_text('{"text":"outside"}')
        self.file.symlink_to(outside)
        for bad in (None, b" " * (artifacts.MAX_WIDGET + 1), b"{bad", b'{"items": [1]}', b"[" * 2000):
            with self.subTest(bad=str(bad)[:70]):
                if bad is not None:
                    self.file.unlink()
                    self.file.write_bytes(bad)
                got = self.get(self.endpoint + "?slug=wish")
                self.assertTrue(got["problem"])
                self.assertEqual((got["text"], got["items"], got["open"], got["done"]), ("", [], None, None))
        self.file.unlink()
        self.assertEqual(self.get(self.endpoint + "?slug=wish")["items"], ["Milk"])
        self.file.write_text('{"items":[]}')
        got = self.get(self.endpoint + "?slug=wish")
        self.assertEqual((got["items"], got["open"], got["done"]), ([], 0, 0))

    def test_markdown_list_counts_every_item_and_uses_the_operator_title(self):
        doc = self.root / "docs" / "shop.md"
        doc.write_text("# Shopping\n\n- [x] Bread\n- [ ] **Milk**\n"
                       + "".join(f"- [ ] Item {i}\n" for i in range(15)) + "+ [X] Butter\n")
        self.get("/app/v1/docs/wisp/rename", method="POST", data={"path": "shop.md", "title": "Groceries"})
        apns.refresh_widgets.assert_called_once_with()
        self.assertEqual(self.get(self.endpoint + "?path=shop.md"),
                         {"kind": "document", "title": "Groceries", "text": "",
                          "items": ["Milk", *[f"Item {i}" for i in range(11)]], "open": 16, "done": 2,
                          "updated": app_api.stamp(doc.stat().st_mtime), "problem": ""})

    def test_artifact_rename_and_delete_refresh_the_widget(self):
        self.get("/app/v1/artifacts/wisp/rename", method="POST", data={"slug": "wish", "title": "Groceries"})
        self.assertEqual(self.get(self.endpoint + "?slug=wish")["title"], "Groceries")
        apns.refresh_widgets.assert_called_once_with()
        self.get("/app/v1/artifacts/wisp/delete", method="POST", data={"slug": "wish"})
        self.assertEqual(apns.refresh_widgets.call_count, 2)
        self.error(self.api(self.endpoint + "?slug=wish"), 404, "gone")

    def test_document_save_restore_and_delete_refresh_the_widget(self):
        def action(op, **data):
            return self.get(f"/app/v1/docs/wisp/{op}", method="POST", data={"path": "shop.md", **data})

        one = action("save", text="- [ ] Milk", sha="none")
        two = action("save", text="- [x] Milk", sha=one["sha"])
        versions = self.get("/app/v1/docs/wisp/versions?path=shop.md")["versions"]
        first = next(v for v in versions if v["sha"] == one["sha"])
        restored = action("restore", id=first["id"], sha=two["sha"])
        self.assertEqual(self.get(self.endpoint + "?path=shop.md")["items"], ["Milk"])
        action("delete", sha=restored["sha"])
        self.error(self.api(self.endpoint + "?path=shop.md"), 404, "gone")
        self.assertEqual(apns.refresh_widgets.call_count, 4)

    def test_deck_and_word_widgets_leave_artifact_version_and_mtime_alone(self):
        deck = self.page.parent / "show"
        (deck / "slides").mkdir(parents=True)
        (deck / "deck.json").write_text('{"v":1,"title":"Show","size":"16:9","order":["one"]}')
        (deck / "slides" / "one.html").write_text('<section id="one"><h2>One</h2></section>')
        word = self.page.parent / "word"
        word.mkdir()
        (word / "Plan.docx").write_bytes(docexport.docx("Milk", "Plan"))
        for slug, title in (("show", "Show"), ("word", "Plan")):
            with self.subTest(slug=slug):
                url = self.endpoint + "?slug=" + slug
                before = artifacts.summary("wisp", slug)
                self.assertEqual(self.get(url), {"kind": "artifact", "title": title, "text": "", "items": [],
                                                 "open": None, "done": None, "updated": None, "problem": ""})
                path = self.page.parent / slug / "widget.json"
                path.write_text('{"text":"Milk"}')
                os.utime(path, (before["mtime"] + 60, before["mtime"] + 60))
                self.assertEqual(self.get(url)["text"], "Milk")
                after = artifacts.summary("wisp", slug)
                self.assertEqual((after["version"], after["mtime"]), (before["version"], before["mtime"]))

    def test_a_document_saved_while_it_is_read_is_read_again(self):
        (self.root / "docs" / "shop.md").write_text("- [ ] Milk\n")
        real = docs.sharing_source
        with mock.patch.object(docs, "sharing_source", side_effect=[docs.Refused("changed"), real("wisp", "shop.md")]):
            self.assertEqual(self.get(self.endpoint + "?path=shop.md")["items"], ["Milk"])
        with mock.patch.object(docs, "sharing_source", side_effect=docs.Refused("changed")):
            self.error(self.api(self.endpoint + "?path=shop.md"), 409, "refused")

    def test_a_markdown_page_over_the_document_limit_reports_a_problem(self):
        page = self.root / "artifacts" / "long"
        page.mkdir()
        (page / "index.md").write_text("- [ ] Milk\n" + "x" * docs.MAX_BYTES)
        got = self.get(self.endpoint + "?slug=long")
        self.assertIn("more than", got["problem"])
        self.assertIsNone(got["open"])

    def test_auth_parameters_and_missing_targets(self):
        for query in ("", "slug=", "path=", "slug=wish&path=", "slug=wish&slug=wish", "path=shop.md&x=1",
                      "slug=" + quote("../wish", safe=""), "path=" + quote("../summary.md", safe="")):
            with self.subTest(query=query):
                self.error(self.api(self.endpoint + "?" + query), 400, "bad_request")
        self.error(self.api(self.endpoint + "?slug=missing"), 404, "gone")
        self.error(self.api("/app/v1/widget/tundra?slug=wish"), 404, "gone")
        self.error(self.api("/app/v1/widget"), 404, "not_found")
        (self.root / "outside.md").write_text("outside")
        (self.root / "docs" / "link.md").symlink_to(self.root / "outside.md")
        self.error(self.api(self.endpoint + "?path=link.md"), 404, "gone")
        self.assertEqual(self.api(self.endpoint + "?slug=wish", bearer=False).status,
                         self.api(self.state_url, bearer=False).status)


class WidgetMarkdownTest(unittest.TestCase):
    def test_every_task_the_page_shows_is_counted(self):
        source = ("# Shopping\n\n    - [ ] Milk\n    - [x] Bread\n\n- [ ] Eggs\n\n  more about them\n\nSee[^1]\n\n"
                  "[^1]: - [ ] Flour\n")
        page = str(web_md.render(source))
        items = web_md.widget_summary(source)["items"]
        self.assertEqual([i["text"] for i in items], ["Milk", "Bread", "Eggs", "Flour"])
        self.assertEqual(len(items), page.count('class="task"') + page.count('class="task done"'))

    def test_tasks_at_all_list_levels_skip_fenced_code(self):
        source = """---
- [ ] Metadata
---
# Shopping

```markdown
- [ ] Fenced
```
1. [ ] **Milk**
   - [x] `Bread`
     + [ ] [Butter](https://example.com)
       1) [X] Flour
   - ~~~md
     * [ ] Fenced too
     ~~~
   - [ ] Eggs
* [ ] [Beans][beans]
> ~~~
> - [ ] Quoted code
> ~~~

[beans]: https://example.com
"""
        self.assertEqual(web_md.widget_summary(source), {"items": [
            {"text": label, "done": done} for label, done in
            [("Milk", False), ("Bread", True), ("Butter", False), ("Flour", True), ("Eggs", False), ("Beans", False)]
        ]})

    def test_footnote_markers_supply_task_text_only_when_needed(self):
        source = "- [ ] [^note]\n- [x] Milk[^note]\n- [ ] \n\n[^note]: A note.\n"
        self.assertEqual(web_md.render(source).count('class="task-item"'), 3)
        self.assertEqual(web_md.widget_summary(source), {"items": [
            {"text": "[1]", "done": False},
            {"text": "Milk", "done": True},
        ]})

    def test_first_paragraph_skips_other_blocks_and_ends_on_a_word(self):
        source = ("---\nname: Shopping\n---\n# Shopping\n\n"
                  "| A | B |\n| --- | --- |\n| Milk | Bread |\n\n"
                  "```text\nMilk\n```\n\n- A list\n\n> A quote\n\n"
                  "**Milk** and [bread](https://example.com)\nare here. " + "more " * 70 + "\n\nLast.")
        expected = ("Milk and bread are here. " + "more " * 55).strip()
        self.assertEqual(web_md.widget_summary(source), {"text": expected})
