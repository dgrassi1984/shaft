"""Decks through the artifact reader, paired web frame and app API."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from unittest import mock

from supervisor import artifacts, broker, core, deck, deck_history, doc_comments, google, gslides, jobs, web, web_chat
from supervisor.tests import test_app_api


class DeckTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp" / "notes" / "artifacts" / "show"
        (self.root / "slides").mkdir(parents=True)
        (self.root / "images").mkdir()
        self.manifest()
        self.write("slides/one.html", '<section id="one"><h1>One</h1></section>')
        self.static = self.root.parent.parent / "deck-runtime"
        self.static.mkdir()
        (self.static / "deck.css").write_text("body{margin:0}")
        (self.static / "deck.js").write_bytes(b"window.ready = true;\r\n")
        patch = mock.patch.object(deck, "STATIC", self.static)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(artifacts._cache.clear)
        self.addCleanup(deck._load.cache_clear)
        self.addCleanup(deck._summary.cache_clear)
        self.addCleanup(deck._read_runtime.cache_clear)

    def write(self, file, text):
        (self.root / file).write_text(text, encoding="utf-8")

    def manifest(self, **fields):
        self.write("deck.json", json.dumps({"v": 1, "title": "The show", "size": "16:9",
                                          "order": ["one"], "skipped": [], **fields}))

    def test_slide_allowlist_escapes_text_and_keeps_svg_and_safe_links(self):
        self.write("images/a.png", "one image")
        self.write("slides/one.html", """<section id="one" role="group" data-test="x" aria-label="Slide">
          <script>window.evil=1</script><style>body{display:none}</style>
          <base href="https://outside/"><meta http-equiv=refresh content="0;url=https://outside/">
          <iframe src="https://outside/">frame</iframe><form action="https://outside/">form</form>
          <a href="&#9; JaVa&#x09;ScRiPt&colon;alert(1)">bad</a>
          <a href="https://example.test/">good</a><a href="#one">jump</a>
          <img src="data:text/html;base64,SGk=" onerror="bad"><img src="images/a.png" alt="kept">
          <img src="data:image/png;base64,AA=="><svg viewBox="0 0 2 2" onload="bad">
            <defs><linearGradient id="g" gradientUnits="userSpaceOnUse"><stop offset="0"/></linearGradient></defs>
            <g><use xlink:href="https://outside/a.svg#g"/><use href="#g"/><use href="#other"/></g>
            <rect width="2" fill="url(#g)" stroke="url(https://outside/)"/>
            <foreignObject><p>foreign</p></foreignObject>
          </svg><svg><g id="other"/></svg><p><strong>still visible &lt;script&gt;""")
        state = deck.state("wisp", "show")
        slide = state["slides"][0]["html"]
        for kept in ('<section id="one" role="group"', 'viewBox="0 0 2 2"', "<linearGradient",
                     'gradientUnits="userSpaceOnUse"', 'fill="url(#g)"', 'href="#g"', 'href="#one"',
                     'href="https://example.test/"', 'src="images/a.png"', 'src="data:image/png;base64,AA=="',
                     "still visible &lt;script&gt;</strong></p></section>"):
            self.assertIn(kept, slide)
        for dropped in ("window.evil", "<style", "<base", "<meta", "<iframe", "<form", "onload", "onerror",
                        "outside", "foreign", "data:text/html", "alert(1)", 'href="#other"'):
            self.assertNotIn(dropped, slide)
        problems = state["problems"]
        self.assertTrue(all(p.startswith("slide one:") for p in problems))
        for called_out in ("script", "style", "base", "meta", "iframe", "form", "unsafe href", "src",
                           "onload", "xlink:href", "foreignobject", "unclosed"):
            self.assertIn(called_out, "\n".join(problems))
        self.assertEqual(len(problems), len(set(problems)))

    def test_css_can_keep_data_and_cannot_break_out_or_load_a_remote_source(self):
        self.write("deck.css", r"""@\69mport "https://outside/import";
          p {color:red;background:U\52L("https://outside/bg"); background-image:image-set("https://outside/is" 2x);
             behavior:url(https://outside/beh); width:expression(alert(1)); a:"JaVaScript:evil";
             mask-image:url(data:image/png;base64,AA==); }
          @font-face {src:url('data:font/woff2;base64,AA==')}
          div {background:image-set("data:image/png;base64,AA==" 1x, url("data:image/png;base64,AQ==") 2x)}""")
        self.write("slides/one.html", """<section id="one"><p style="color:blue;background:url(https://outside);">
          normal</p><p style='color:red;</STYLE><script>window.evil=1</script>'>other</p></section>""")
        got = deck.state("wisp", "show")
        self.assertNotIn("outside", got["css"])
        self.assertNotIn("javascript", got["css"].lower())
        self.assertNotIn("expression", got["css"])
        for kept in ("color:red", "data:image/png", "data:font/woff2", "background:image-set("):
            self.assertIn(kept, got["css"])
        slide = got["slides"][0]["html"]
        self.assertIn("color:blue", slide)
        self.assertNotIn("outside", slide)
        self.assertNotIn("window.evil", slide)
        self.assertIn("closing </style>", " ".join(got["problems"]))
        self.write("deck.css", "p{} </sTyLe><script>window.evil=1</script>")
        self.assertEqual(deck.state("wisp", "show")["css"], "")
        self.assertNotIn("window.evil", deck.page("wisp", "show")["html"])

    def test_charts_validate_values_and_keep_json_as_text(self):
        good = {"type": "bar", "labels": ["<Q1>"], "series": [{"name": "Costs", "values": [3]}],
                "colors": ["#2f6b5b"], "legend": False, "unit": "$", "max": 10}
        source = json.dumps(good).replace("<", "&lt;").replace(">", "&gt;")
        invalid = [source.replace("[3]", "[NaN]"), source.replace("[3]", "[true]"),
                   source.replace("[3]", "[1,2]"), source.replace('"bar"', '"radar"')]
        self.write("slides/one.html", '<section id="one">' +
                   "".join(f"<x-chart>{text}</x-chart>" for text in [source, *invalid]) +
                   "<aside>Speaker notes</aside></section>")
        got = deck.state("wisp", "show")
        slide = got["slides"][0]["html"]
        self.assertIn("&lt;Q1&gt;", slide)
        self.assertEqual(slide.count("<x-chart></x-chart>"), 4)
        self.assertTrue(slide.endswith("<aside>Speaker notes</aside></section>"))
        self.assertEqual(got["problems"], ["slide one: invalid <x-chart> JSON was dropped"])

    def test_slide_section_discards_outer_content_moves_notes_and_caps_problems(self):
        unknown = "".join(f"<bogus-{i}/>" for i in range(40))
        self.write("slides/one.html", f"""<p>leading</p><section id="one"><aside>Notes</aside>
                   <p>Body</p>{unknown}</section><p>trailing</p>""")
        got = deck.state("wisp", "show")
        slide = got["slides"][0]["html"]
        self.assertNotIn("leading", slide)
        self.assertNotIn("trailing", slide)
        self.assertRegex(slide, r"<p>Body</p>\s*<aside>Notes</aside></section>$")
        self.assertEqual(len(got["problems"]), 30)
        self.assertTrue(all(p.startswith("slide one:") for p in got["problems"]))

    def test_order_skips_orphans_and_versions_include_images(self):
        self.manifest(order=["two", "missing", "one"], skipped=["two"], size="4:3")
        self.write("slides/two.html", '<section id="two">Two</section>')
        self.write("slides/orphan.html", '<section id="orphan">Orphan</section>')
        self.write("index.html", "<script>throw 1</script>")
        self.write("images/a.jpg", "one")
        got = deck.state("wisp", "show")
        self.assertEqual(got["order"], ["two", "one", "orphan"])
        self.assertEqual([s["id"] for s in got["slides"]], got["order"])
        self.assertEqual(got["skipped"], ["two"])
        self.assertEqual(got["size"], "4:3")
        self.assertEqual(len(got["problems"]), 3)
        file = self.root / "images/a.jpg"
        before = file.stat()
        self.write("images/a.jpg", "two")
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        now = deck.state("wisp", "show")
        self.assertNotEqual(now["version"], got["version"])
        self.assertEqual(now["slides"], got["slides"])
        self.assertNotEqual(now["images"], got["images"])
        self.assertEqual(artifacts.changed({"show": got["version"]}, artifacts.listing("wisp")),
                         [{"slug": "show", "title": "The show", "created": False}])
        self.assertNotIn("throw 1", artifacts.page("wisp", "show")["html"])

    def test_linked_files_and_oversize_are_refused_without_losing_other_slides(self):
        self.manifest(order=["one", "linked", "large"])
        self.write("oversize.txt", "x" * (deck.MAX_SLIDE + 1))
        (self.root / "slides/large.html").write_bytes((self.root / "oversize.txt").read_bytes())
        (self.root / "slides/linked.html").symlink_to(self.root / "slides/one.html")
        (self.root / "images/linked.png").symlink_to(self.root / "slides/one.html")
        with (self.root / "images/big.png").open("wb") as file:
            file.truncate(deck.MAX_IMAGE + 1)
        got = deck.state("wisp", "show")
        self.assertEqual(got["order"], ["one", "linked", "large"])
        self.assertIn("<h1>One</h1>", got["slides"][0]["html"])
        self.assertIn("could not be read", got["slides"][1]["html"])
        self.assertIn("could not be read", got["slides"][2]["html"])
        self.assertEqual(got["images"], {})
        self.assertIn("slides/linked.html: cannot be read as a plain file", got["problems"])
        self.assertIn("images/big.png: at most 4096 KB", got["problems"])
        for file in ("images/linked.png", "images/big.png", "images/../oversize.txt"):
            with self.assertRaises(artifacts.Refused):
                deck.image("wisp", "show", file)
        (self.root / "images").rename(self.root / "other-images")
        (self.root / "images").symlink_to(self.root / "other-images", target_is_directory=True)
        self.assertIn("images/ cannot be read as a plain folder", deck.state("wisp", "show")["problems"])

    def test_policy_hashes_the_emitted_script_and_runtime_read_failures_are_clear(self):
        self.manifest(title="</script><script>bad()</script>")
        page = artifacts.page("wisp", "show")
        self.assertEqual(page["kind"], "deck")
        html = page["html"]
        self.assertTrue(html.startswith('<!doctype html><meta http-equiv="Content-Security-Policy"'))
        policy, = re.findall(r'http-equiv="Content-Security-Policy" content="([^"]+)', html)
        self.assertNotIn("script-src 'unsafe-inline'", policy)
        self.assertIn("style-src 'unsafe-inline'", policy)
        script, = re.findall(r"<script>(.*?)</script>", html, re.S)
        sha = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{sha}';", policy)
        payload, = re.findall(r'id="shaft-deck">(.*?)</script>', html, re.S)
        self.assertEqual(json.loads(payload)["title"], "</script><script>bad()</script>")
        self.assertNotIn("<", payload)
        self.assertEqual(artifacts.summary("wisp", "show")["bytes"], len(html.encode()))
        js = self.static / "deck.js"
        js.write_text("window.ready = false;")
        self.assertNotEqual(deck.header_policy(), deck.HEADER_POLICY.format(policy))
        (self.static / "deck.js").unlink()
        with self.assertRaisesRegex(artifacts.Refused, "Deck runtime requires readable deck.css and deck.js"):
            artifacts.page("wisp", "show")
        self.assertEqual(artifacts.summary("wisp", "show")["bytes"], 0)
        self.assertIn("Deck runtime", artifacts.summary("wisp", "show")["problems"][0])

    def test_a_linked_manifest_cannot_run_the_fallback_page(self):
        (self.root / "deck.json").rename(self.root / "manifest")
        (self.root / "deck.json").symlink_to(self.root / "manifest")
        self.write("index.html", "<script>throw 1</script>")
        self.assertEqual(artifacts.summary("wisp", "show")["kind"], "deck")
        self.error(self.api("/app/v1/artifacts/wisp/page?slug=show"), 409, "refused")

    def test_routes_share_state_and_image_and_the_frame_keeps_its_address(self):
        cookie = self.paired()
        self.write("images/a.png", "pixels")
        plain = self.root.parent / "plain"
        plain.mkdir()
        (plain / "index.html").write_text("<p>A page</p>")
        got = self.get("/app/v1/artifacts/wisp")
        self.assertEqual({a["slug"]: a["kind"] for a in got["artifacts"]}, {"plain": "page", "show": "deck"})
        self.assertEqual(self.get("/app/v1/artifacts/wisp/page?slug=plain")["kind"], "page")
        self.assertEqual(self.get("/app/v1/artifacts/wisp/page?slug=show")["kind"], "deck")
        base = "/app/v1/artifacts/wisp/deck"
        state = self.get(base + "?slug=show")
        self.assertEqual(state["images"], {"images/a.png": {"sha": hashlib.sha256(b"pixels").hexdigest()}})
        image = self.get(base + "/image?" + urlencode({"slug": "show", "path": "images/a.png"}))
        self.assertEqual(image, {"path": "images/a.png", "sha": state["images"]["images/a.png"]["sha"],
                                 "data": "data:image/png;base64,cGl4ZWxz"})
        for suffix, expected in (("?slug=show", state), ("/image?slug=show&path=images/a.png", image)):
            r = self.req("/i/wisp/deck" + suffix, cookie=cookie)
            self.assertEqual(r.status, 200, r.body)
            self.assertEqual(json.loads(r.body), expected)
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.req("/i/wisp/deck?slug=show").status, 403)
        self.assertEqual(self.api(base + "?slug=show", bearer=False).status, 401)
        for path, status, code in (("", 400, "bad_request"), ("?slug=plain", 404, "not_found"),
                                   ("?slug=../show", 409, "refused"),
                                   ("/image?slug=show&path=images/../a.png", 400, "bad_request"),
                                   ("/image?slug=show&path=images/no.png", 404, "not_found")):
            self.error(self.api(base + path), status, code)
            self.error(self.req("/i/wisp/deck" + path, cookie=cookie), status, code)

        url = "/fragment/artifacts/wisp?a=show&part=frame"
        first = self.req(url, cookie=cookie).body.decode()
        self.assertIn('data-art-kind="deck"', first)
        self.assertIn('sandbox="allow-scripts allow-modals"', first)
        self.write("slides/one.html", '<section id="one">Updated</section>')
        second = self.req(url, cookie=cookie).body.decode()
        for markup in (first, second):
            self.assertIn('src="/i/wisp/artifact?a=show&amp;kind=deck"', markup)
        self.assertNotEqual(first, second)
        f = self.req("/i/wisp/artifact?a=show&kind=deck", cookie=cookie, headers={"sec-fetch-dest": "iframe"})
        self.assertEqual(f.status, 200, f.body)
        self.assertEqual(f.headers["Content-Security-Policy"], deck.header_policy())
        self.assertEqual(f.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(self.req("/i/wisp/artifact?a=show&kind=deck", cookie=cookie).status, 403)
        forged = web._secured(web.Response(200, b"", {"Content-Security-Policy": deck.header_policy() + "; script-src *"}))
        self.assertEqual(forged.headers["Content-Security-Policy"], web.CSP)
        self.assertEqual(forged.headers["X-Frame-Options"], "DENY")

    def test_stale_frame_url_refuses_both_kind_changes(self):
        cookie = self.paired()
        headers = {"sec-fetch-dest": "iframe"}
        url = "/i/wisp/artifact?a=show"
        self.assertEqual(self.req(url + "&kind=deck", cookie=cookie, headers=headers).status, 200)
        r = self.req(url, cookie=cookie, headers=headers)
        self.assertEqual(r.status, 409)
        self.assertNotIn(b'id="shaft-deck"', r.body)
        self.write("index.html", "<p>Ordinary page</p>")
        (self.root / "deck.json").unlink()
        r = self.req(url + "&kind=deck", cookie=cookie, headers=headers)
        self.assertEqual(r.status, 409)
        self.assertNotIn(b"Ordinary page", r.body)
        self.assertIn(b"artifact-kind-changed", r.body)
        self.assertEqual(r.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertIn(b"Ordinary page", self.req(url, cookie=cookie, headers=headers).body)

    def test_summary_counts_document_bytes_without_assembling_it(self):
        self.manifest(title="Caffè < espresso")
        self.write("images/a.png", "pixels")
        actual = len(artifacts.page("wisp", "show")["html"].encode())
        with mock.patch.object(deck, "_assemble", side_effect=AssertionError("built a document")):
            self.assertEqual(deck.summary("wisp", "show")["bytes"], actual)

    def test_deck_anchor_validates_and_names_the_object_in_the_comment_and_copy(self):
        url = "/app/v1/docs/wisp/comment"
        pid = "p-" + "7" * 16
        doc = "notes/artifacts/show/"
        anchor = {"slide": "one", "el": "2/0/1", "kind": "chart", "exact": "The costs", "unknown": True}
        post = {"doc": doc, "sha": deck.state("wisp", "show")["version"],
                "text": "Add the units", "send": "", "anchor": anchor, "pid": pid}
        for change in ({"slide": "../x"}, {"el": "a" * 201}, {"el": "0/abc"}, {"kind": "video"}):
            self.error(self.api(url, "POST", {**post, "anchor": {**anchor, **change}}), 409, "refused")
        self.error(self.api(url, "POST", {**post, "doc": "plan.md"}), 409, "refused")
        result = self.api(url, "POST", post)
        self.assertEqual(result.status, 200, result.body)
        [thread] = self.get("/app/v1/artifacts/wisp/page?slug=show")["threads"]
        self.assertEqual(thread["anchor"], {"slide": "one", "el": "2/0/1", "kind": "chart", "exact": "The costs",
                                            "prefix": "", "suffix": "", "start": 0})
        for result in (doc_comments.block("wisp", thread["id"], pid), doc_comments.copy_text("wisp", doc)):
            for detail in ('slide "one"', "slides/one.html", 'kind "chart"', 'element "2/0/1"', '"The costs"',
                           "words the page showed"):
                self.assertIn(detail, result)

    def edit_one(self, text, state=None):
        state = state or deck.state("wisp", "show")
        return {"base": {"slides": {"one": state["slides"][0]["sha"]}}, "slides": {"one": text}}

    def test_edit_cas_two_writers_and_no_partial_stale_write(self):
        state = deck.state("wisp", "show")
        requests = [self.edit_one(f'<section id="one"><p>{word}</p></section>', state) for word in ("first", "second")]

        def save(request):
            try:
                return deck.edit("wisp", "show", request)
            except deck.Changed as e:
                return e.state

        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.map(save, requests)
        self.assertEqual(one, two)
        self.assertIn(one["slides"][0]["html"], [r["slides"]["one"] for r in requests])
        self.assertEqual([row["by"] for row in deck_history.versions("wisp", "show")], ["operator", "wisp"])
        stale = requests[0]
        stale["base"]["deck"] = state["sha"]
        stale["title"] = "Should stay unwritten"
        with self.assertRaises(deck.Changed):
            deck.edit("wisp", "show", stale)
        self.assertEqual(deck.state("wisp", "show")["title"], "The show")

    def test_edit_validates_all_targets_and_stores_the_clean_markup(self):
        self.manifest(preserved={"custom": True})
        state = deck.state("wisp", "show")
        outside = self.root.parent / "other.html"
        outside.write_text("untouched")
        linked = self.root / "slides" / "link.html"
        linked.symlink_to(outside)
        request = self.edit_one('<section id="one"><p onclick="go()">Now</p><script>drop()</script></section>', state)
        for sid in ("../other", "link"):
            addition = {"base": {"deck": state["sha"], "slides": {"one": state["slides"][0]["sha"], sid: "none"}},
                        "slides": {**request["slides"], sid: "<section></section>"}}
            with self.assertRaises(deck.Refused):
                deck.edit("wisp", "show", addition)
        self.assertEqual(outside.read_text(), "untouched")
        self.assertTrue(linked.is_symlink())
        self.assertIn("<h1>One</h1>", (self.root / "slides/one.html").read_text())
        result = deck.edit("wisp", "show", {**request, "base": {**request["base"], "deck": state["sha"]},
                                           "title": "New title"})
        self.assertEqual((self.root / "slides/one.html").read_text(), '<section id="one"><p>Now</p></section>')
        self.assertEqual(json.loads((self.root / "deck.json").read_text())["preserved"], {"custom": True})
        self.assertTrue(any("onclick" in p for p in result["problems"]))

    def test_pending_notice_coalesces_puts_back_and_cancels_undo(self):
        start = (self.root / "slides/one.html").read_text()
        for word in ("intermediate", "final"):
            deck.edit("wisp", "show", self.edit_one(f'<section id="one"><p>{word}</p></section>'))
        self.write("slides/one.html", '<section id="one">Instance edit</section>')
        notices, taken = deck_history.take_notices("wisp")
        self.assertEqual(len(notices), 1)
        self.assertIn("current file differs", notices[0])
        self.assertIn("-" + start, notices[0])
        self.assertIn("+<section id=\"one\"><p>final</p></section>", notices[0])
        self.assertNotIn("intermediate", notices[0])
        deck_history.put_back_notices("wisp", taken)
        deck.edit("wisp", "show", self.edit_one(start))
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))

    def test_deletion_supersedes_edits_and_reaches_the_next_chat_once(self):
        self.manifest(title='The "show"\nNext line')
        saved = deck.edit("wisp", "show", self.edit_one('<section id="one">Before deletion</section>'))
        self.assertEqual(artifacts.delete("wisp", "show"), {"slug": "show", "title": 'The "show"\nNext line'})
        self.assertFalse(self.root.exists())
        self.assertEqual(deck_history.version("wisp", "show", saved["version"])["version"], saved["version"])
        with self.assertRaises(deck.Missing):
            deck.edit("wisp", "show", self.edit_one('<section id="one">Unsaved</section>', saved))
        self.chat([])
        with mock.patch.object(jobs, "declared", side_effect=OSError("cannot read jobs")):
            response = self.send(text="Hello", cid=test_app_api.CID)
        self.assertEqual(response.status, 200, response.body)
        content = web_chat._api_messages(web_chat.load(test_app_api.CID))[-1]["content"]
        self.assertIn(r'[The operator deleted the artifact "The \"show\"\nNext line" (notes/artifacts/show/). '
                      'Do not make it again unless they ask.]', content)
        self.assertNotIn("edited the deck", content)
        self.chat([], cid="web-next")
        response = self.send(text="Again", cid="web-next", mid="m-2")
        self.assertEqual(response.status, 200, response.body)
        content = web_chat._api_messages(web_chat.load("web-next"))[-1]["content"]
        self.assertNotIn("deleted the artifact", content)

    def test_page_deletion_reaches_the_cycle_once_and_names_its_publishers(self):
        root = self.inst / "wisp"
        page = self.root.parent / "board"
        page.mkdir()
        (page / "index.html").write_text("<title>Board</title>")
        for plugin, target in (("refresh-board", "notes/artifacts/board/data.json"),
                               ("refresh-other", "notes/artifacts/board-extra/data.json")):
            folder = root / "plugins" / plugin
            folder.mkdir(parents=True)
            (folder / "main.py").touch()
            (folder / "plugin.json").write_text(json.dumps({
                "schedule": {"every_minutes": 60, "publishes": {target: "data.json"}}}))
        artifacts.delete("wisp", "board")
        with mock.patch.object(jobs, "uncommitted", return_value=set()):
            deck_history.deliver_cycle("wisp", root)
            deck_history.deliver_cycle("wisp", root)
        [notice] = (root / "inbox").glob("*-from-supervisor-decks.md")
        message = notice.read_text()
        self.assertIn('deleted the artifact "Board" (notes/artifacts/board/)', message)
        self.assertIn('Remove targets under notes/artifacts/board/ from `publishes` in "refresh-board"', message)
        self.assertNotIn("refresh-other", message)

    def test_put_back_keeps_the_latest_deletion_and_edits_to_a_recreated_deck(self):
        deck.edit("wisp", "show", self.edit_one('<section id="one">Old edit</section>'))
        _, old_edits = deck_history.take_notices("wisp")
        artifacts.delete("wisp", "show")
        deck_history.put_back_notices("wisp", old_edits)
        notices, deletion = deck_history.take_notices("wisp")
        self.assertEqual(notices, ['[The operator deleted the artifact "The show" (notes/artifacts/show/). '
                                   'Do not make it again unless they ask.]'])
        (self.root / "slides").mkdir(parents=True)
        self.manifest(title="New show")
        self.write("slides/one.html", '<section id="one">Recreated</section>')
        deck.edit("wisp", "show", self.edit_one('<section id="one">New edit</section>'))
        deck_history.put_back_notices("wisp", deletion)
        notices, both = deck_history.take_notices("wisp")
        self.assertEqual(len(notices), 2)
        self.assertIn('deleted the earlier artifact "The show"', notices[0])
        self.assertIn("edited the deck", notices[1])
        self.assertIn("New edit", notices[1])
        self.assertNotIn("Old edit", notices[1])
        deck_history.put_back_notices("wisp", both)
        self.assertEqual(deck_history.take_notices("wisp")[0], notices)

    def test_edits_put_back_after_the_deletion_was_heard_are_dropped(self):
        deck.edit("wisp", "show", self.edit_one('<section id="one">Old edit</section>'))
        _, edits = deck_history.take_notices("wisp")        # a reply that then fails
        artifacts.delete("wisp", "show")
        self.assertEqual(len(deck_history.take_notices("wisp")[0]), 1)
        deck_history.put_back_notices("wisp", edits)
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))

    def test_history_retains_versions_and_blobs_and_can_restore_slide_or_deck(self):
        first = deck.state("wisp", "show")
        self.write("images/a.png", "new image")
        second = deck.edit("wisp", "show", self.edit_one('<section id="one"><p>second</p></section>'))
        historical = deck_history.version("wisp", "show", second["version"])
        self.assertIn("data", historical["images"]["images/a.png"])
        self.assertEqual(deck._without_images(historical), second)
        got = deck_history.restore("wisp", "show", first["version"], "one")
        self.assertEqual(got["slides"], first["slides"])
        self.assertIn("images/a.png", got["images"])
        got = deck_history.restore("wisp", "show", first["version"])
        self.assertEqual(got["slides"], first["slides"])
        self.assertEqual(got["images"], {})
        self.assertEqual(deck_history.versions("wisp", "show")[0]["by"], "operator")
        with mock.patch.object(deck_history, "MAX_VERSIONS", 2):
            for word in ("third", "fourth"):
                deck.edit("wisp", "show", self.edit_one(f'<section id="one">{word}</section>'))
        self.assertEqual(len(deck_history.versions("wisp", "show")), 2)
        blobs = self.sup / "web/decks/wisp/show/blobs"
        self.assertFalse((blobs / first["slides"][0]["sha"]).exists())
        self.assertFalse((blobs / hashlib.sha256(b"new image").hexdigest()).exists())
        with mock.patch.object(deck_history, "MAX_BYTES", sum(p.stat().st_size for p in blobs.iterdir()) +
                               (blobs.parent / "index.jsonl").stat().st_size - 1):
            deck.edit("wisp", "show", self.edit_one('<section id="one">a fifth new version</section>'))
        self.assertEqual(len(deck_history.versions("wisp", "show")), 1)

    def test_looking_precedes_composed_message_and_is_separate_from_feed_text(self):
        self.chat([])
        context = {"slug": "show", "slide": "one", "selected": [{"el": "0/1", "kind": "text", "label": "Page words"}]}
        with mock.patch.object(web_chat, "_start"):
            sent = self.send(text="Fix this", cid=test_app_api.CID, looking=json.dumps(context))
        self.assertEqual(sent.status, 200, sent.body)
        chat = web_chat.load(test_app_api.CID)
        self.assertEqual(chat["turns"][0]["looking"], {**context, "title": "One"})      # the slide's heading
        content = web_chat._api_messages(chat)[-1]["content"]
        self.assertIn('Slide 1 of 1, file notes/artifacts/show/slides/one.html', content)
        self.assertIn('element "0/1", words "Page words"', content)
        self.assertLess(content.index("Page words"), content.index("Fix this"))
        self.assertEqual(web_chat._turn_items("wisp", chat, False, {}, set())[0]["text"], "Fix this")
        with mock.patch.object(web_chat, "_post", return_value=(202, {})), mock.patch.object(core, "log") as log:
            sent = self.send(text="Another message", mid="m-2", cid=test_app_api.CID, looking='{"slug":[]}')
        self.assertEqual(sent.status, 200, sent.body)
        self.assertTrue(any("ignored looking context" in args[0] for args, _ in log.call_args_list))

    def test_deck_routes_share_conflicts_history_restore_and_csrf(self):
        cookie = self.paired()
        headers = {"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie), "content-type": "application/json"}
        base, web_base = "/app/v1/artifacts/wisp/deck", "/i/wisp/deck"
        state = self.get(base + "?slug=show")
        request = {"slug": "show", **self.edit_one('<section id="one">edited</section>', state)}
        self.assertEqual(self.req(web_base, "POST", cookie=cookie, body=json.dumps(request).encode()).status, 403)
        self.get("/app/v1/instances")
        after = self.get(base, method="POST", data=request)
        self.assertFalse(self.get("/app/v1/artifacts/wisp")["artifacts"][0]["changed"])
        r = self.req(web_base, "POST", cookie=cookie, headers=headers, body=json.dumps(request).encode())
        self.assertEqual(self.error(r, 409, "changed")["state"], after)
        versions = self.get(base + "/versions?slug=show")["versions"]
        self.assertEqual(json.loads(self.req(web_base + "/versions?slug=show", cookie=cookie).body)["versions"], versions)
        self.assertEqual(self.get(base + f"/version?slug=show&version={state['version']}"), state)
        r = self.req(web_base + "/restore", "POST", cookie=cookie, headers=headers,
                     body=json.dumps({"slug": "show", "version": state["version"], "slide": "one"}).encode())
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body)["slides"], state["slides"])
        self.assertFalse(self.get("/app/v1/artifacts/wisp")["artifacts"][0]["changed"])

    def test_restore_refuses_stale_live_version_for_the_slide_and_the_whole_deck(self):
        base = "/app/v1/artifacts/wisp/deck"
        old = self.get(base + "?slug=show")
        self.write("slides/one.html", '<section id="one">Current</section>')
        current = self.get(base + "?slug=show")
        for extra in ({}, {"slide": "one"}):
            result = self.api(base + "/restore", "POST", {"slug": "show", "version": old["version"],
                                                          "live": old["version"], **extra})
            self.assertEqual(self.error(result, 409, "changed")["state"], current)
        self.assertIn("Current", (self.root / "slides/one.html").read_text())

    def test_history_or_notice_failure_after_publication_still_returns_saved_state(self):
        base = "/app/v1/artifacts/wisp/deck"
        record = deck_history.record
        for failure in ("record", "pending"):
            with self.subTest(failure=failure):
                state = self.get(base + "?slug=show")
                source = f'<section id="one">{failure}</section>'

                def fail_operator_record(name, slug, data, files, by):
                    if by == "operator":
                        raise OSError("history unavailable")
                    record(name, slug, data, files, by)

                with mock.patch.object(deck_history, failure, side_effect=(
                    fail_operator_record if failure == "record" else RuntimeError("notice unavailable")
                )), mock.patch.object(core, "log") as log:
                    saved = self.get(base, method="POST", data={"slug": "show", **self.edit_one(source, state)})
                    self.assertTrue(log.called)
                self.assertEqual(saved["slides"][0]["html"], source)
                self.assertEqual((self.root / "slides/one.html").read_text(), source)

    def test_operator_history_and_notice_use_published_bytes_when_reread_differs(self):
        state = deck.state("wisp", "show")
        source = '<section id="one">Published by operator</section>'
        instance = '<section id="one">Replaced by instance</section>'
        apply = deck._apply

        def write_again(*args):
            apply(*args)
            self.write("slides/one.html", instance)

        with mock.patch.object(deck, "_apply", side_effect=write_again):
            saved = deck.edit("wisp", "show", self.edit_one(source, state))
        self.assertEqual(saved["slides"][0]["html"], source)
        latest, edited, _ = deck_history.versions("wisp", "show")
        self.assertEqual((latest["by"], edited["by"]), ("wisp", "operator"))
        self.assertEqual(edited["version"], saved["version"])
        self.assertEqual(deck_history.version("wisp", "show", edited["version"])["slides"][0]["html"], source)
        notices, _ = deck_history.take_notices("wisp")
        self.assertIn("Published by operator", notices[0])
        self.assertIn("the current file differs", notices[0])
        self.assertNotIn("Replaced by instance", notices[0])

    def test_history_replaces_index_and_recovers_partial_tail_and_orphan_blob(self):
        first = deck.state("wisp", "show")
        history = deck_history._path("wisp", "show")
        index = history / "index.jsonl"
        with index.open("rb") as prior:
            self.write("slides/one.html", '<section id="one">Second</section>')
            second = deck.state("wisp", "show")
            self.assertEqual(len(prior.readlines()), 1)
        with index.open("ab") as stream:
            stream.write(b'{"version":"incom')
        orphan = history / "blobs" / ("f" * 64)
        orphan.write_bytes(b"orphan")
        self.write("slides/one.html", '<section id="one">Third</section>')
        third = deck.state("wisp", "show")
        self.assertEqual([x["version"] for x in deck_history.versions("wisp", "show")],
                         [third["version"], second["version"], first["version"]])
        self.assertFalse(orphan.exists())

    def test_history_prunes_removed_decks_after_ninety_days_once_per_day(self):
        today = datetime.now(timezone.utc).replace(hour=12)
        with mock.patch.object(deck_history, "datetime", wraps=datetime) as clock:
            clock.now.return_value = today - timedelta(days=91)
            deck.state("wisp", "show")
            deleted = self.root.with_name("old")
            self.root.rename(deleted)
            deck.state("wisp", "old")
            self.root.mkdir()
            (self.root / "slides").mkdir()
            self.manifest()
            self.write("slides/one.html", '<section id="one">Kept</section>')
            deck.state("wisp", "show")
            clock.now.return_value = today - timedelta(days=89)
            recent = self.root.with_name("recent")
            self.root.rename(recent)
            deck.state("wisp", "recent")
            recent.rename(self.root)
            clock.now.return_value = today
            # A different newly written deck triggers the scan without refreshing show's last version.
            trigger = self.root.with_name("trigger")
            trigger.mkdir()
            (trigger / "deck.json").write_bytes((self.root / "deck.json").read_bytes())
            with mock.patch.object(deck_history.shutil, "rmtree", wraps=deck_history.shutil.rmtree) as remove:
                # The old deck still exists through the day's first scan.
                deck.state("wisp", "trigger")
                (deleted / "deck.json").unlink()
                (trigger / "deck.json").write_text('{"v":1,"title":"Changed","size":"16:9","order":[]}')
                deck.state("wisp", "trigger")
                self.assertFalse(remove.called)
                clock.now.return_value = today + timedelta(days=1)
                (trigger / "deck.json").write_text('{"v":1,"title":"New day","size":"16:9","order":[]}')
                deck.state("wisp", "trigger")
                # Recent is exactly 90 days old on the new day and is removed as well.
                self.assertEqual({call.args[0].name for call in remove.call_args_list}, {"old", "recent"})
        self.assertTrue(deck_history._path("wisp", "show").exists())

    def test_instance_blocks_encode_page_line_breaks_and_fence_diffs(self):
        label = "A\u2028B\u2029C\x85D\nE"
        self.manifest(title=label)
        looking = {"slug": "show", "slide": "one", "selected": [{"el": "box", "kind": "text", "label": label}]}
        _, block = deck.looking("wisp", looking)
        escaped = r"A\u2028B\u2029C\u0085D\nE"
        self.assertEqual(block.count(escaped), 2)
        anchor = {"slide": "one", "el": "box", "kind": "text", "exact": label}
        self.assertIn(escaped, doc_comments._slide_target(anchor))
        self.write("slides/one.html", '<section id="one"><pre>before</pre></section>')
        source = '<section id="one"><pre>line\n`````\ntext</pre></section>'
        deck.edit("wisp", "show", self.edit_one(source))
        notices, _ = deck_history.take_notices("wisp")
        self.assertRegex(notices[0], r"(?ms)^(`{6})\n--- .+^\+`{5}$\n.+^\1$")

    def test_reply_omits_operator_only_change_and_keeps_mixed_changes(self):
        before = web_chat._artifacts_now("wisp")
        deck.edit("wisp", "show", self.edit_one('<section id="one">Operator only</section>'))
        self.assertEqual(web_chat._artifacts_made("wisp", before), [])
        self.write("slides/one.html", '<section id="one">Instance edit</section>')
        deck.edit("wisp", "show", self.edit_one('<section id="one">Follow-up by operator</section>'))
        self.assertEqual([x["slug"] for x in web_chat._artifacts_made("wisp", before)], ["show"])

    def test_google_upload_guard_routes_and_no_broker_tool(self):
        account = {"address": "test@example.test", "scope": google.DRIVE_FILE}
        url = "/app/v1/artifacts/wisp/deck/google"
        request = {"slug": "show", "account": "work", "title": "Test",
                   "data": base64.b64encode(b"PK\x03\x04test").decode()}
        with mock.patch.object(google, "account", return_value=account), \
                mock.patch.object(google, "accounts", return_value={"work": account}), \
                mock.patch.object(google.Account, "token", return_value="token"), \
                mock.patch.object(core, "secrets_env", return_value={}), \
                mock.patch.object(google, "urlopen", return_value=io.BytesIO(b'{"id":"test-file"}')) as opened:
            self.assertEqual(self.get(url)["accounts"], [{"alias": "work", "email": "test@example.test",
                                                         "ready": True, "why": ""}])
            session = google.Account("work", {})
            for method, target in (("PATCH", "https://www.googleapis.com/drive/v3/files/id"),
                                   ("DELETE", "https://www.googleapis.com/drive/v3/files/id"),
                                   ("POST", "https://www.googleapis.com/drive/v3/files/id/permissions"),
                                   ("POST", "https://www.googleapis.com/batch/drive/v3"),
                                   ("PUT", google.DRIVE_CREATE),
                                   ("POST", "https://slides.googleapis.com/v1/presentations/id:batchUpdate")):
                with self.assertRaises(google.ForbiddenWrite):
                    session._request(method, target, {})
            opened.assert_not_called()
            self.assertEqual(self.get(url, method="POST", data=request),
                             {"url": "https://docs.google.com/presentation/d/test-file/edit"})
            opened.assert_called_once()
            upload = opened.call_args.args[0]
            self.assertEqual(upload.get_method(), "POST")
            self.assertTrue(upload.full_url.startswith(google.DRIVE_CREATE + "?uploadType=multipart"))
            self.assertIn(gslides.PRESENTATION.encode(), upload.data)
            self.assertIn(b"PK\x03\x04test", upload.data)
            account["scope"] = ""
            response = self.error(self.api(url, "POST", request), 409, "refused")
            self.assertIn("Exporting to Google Slides and changing Google Docs need Log in again.", response["message"])
            opened.assert_called_once()
        self.assertEqual(broker.DRIVE_TOOLS, ("drive_search", "drive_read", "drive_download"))
        self.assertFalse([tool for tool in broker.SPECS if re.search(r"slides|deck|drive_(?:write|create|upload)", tool)])

    def test_export_runtime_scripts_are_optional_separate_and_individually_hashed(self):
        (self.static / "vendor").mkdir()
        (self.static / "vendor/pptxgen.bundle.js").write_text("window.vendor = true;")
        (self.static / "deck_export.js").write_text("window.exportDeck = true;")
        page = deck.page("wisp", "show")["html"]
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        self.assertEqual(scripts, ["window.vendor = true;", "window.exportDeck = true;", "window.ready = true;\n"])
        for src in scripts:
            sha = base64.b64encode(hashlib.sha256(src.encode()).digest()).decode()
            self.assertIn(f"'sha256-{sha}'", deck.header_policy())

    def test_edit_rolls_back_slide_if_manifest_publication_fails(self):
        before = deck.state("wisp", "show")
        request = self.edit_one('<section id="one">should be rolled back</section>', before)
        request["base"]["deck"] = before["sha"]
        request["title"] = "Failure"
        replace = os.replace

        def fail_manifest(src, dst, **kwargs):
            if dst == "deck.json":
                raise OSError("test failure")
            return replace(src, dst, **kwargs)

        with mock.patch.object(deck.os, "replace", side_effect=fail_manifest), self.assertRaises(OSError):
            deck.edit("wisp", "show", request)
        self.assertEqual(deck.state("wisp", "show"), before)
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))

    def test_reply_change_hook_records_instance_version_and_cycle_takes_a_pending_edit(self):
        before = deck.state("wisp", "show")
        self.write("slides/one.html", '<section id="one">From instance</section>')
        self.assertEqual(web_chat._artifacts_made("wisp", {"show": before["version"]})[0]["slug"], "show")
        rows = deck_history.versions("wisp", "show")
        self.assertEqual([r["by"] for r in rows], ["wisp", "wisp"])
        deck.edit("wisp", "show", self.edit_one('<section id="one">From operator</section>'))
        deck_history.deliver_cycle("wisp", self.inst / "wisp")
        note, = (self.inst / "wisp/inbox").glob("*-from-supervisor-decks.md")
        self.assertIn("From operator", note.read_text())
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))

    def test_notice_cuts_long_diffs_and_keeps_added_deleted_and_metadata(self):
        for sid in ("two", "three", "four", "five"):
            self.write(f"slides/{sid}.html", f'<section id="{sid}">before</section>')
        self.manifest(order=["one", "two", "three", "four", "five"])
        state = deck.state("wisp", "show")
        slides = {sid: f'<section id="{sid}">{"x" * 2500}</section>' for sid in ("one", "two", "three", "four", "six")}
        slides["five"] = None
        deck.edit("wisp", "show", {"base": {"deck": state["sha"], "slides": {
            **{s["id"]: s["sha"] for s in state["slides"]}, "six": "none"}}, "slides": slides,
            "order": ["two", "one", "three", "four", "six"], "skipped": ["four"], "title": "Revised"})
        notices, _ = deck_history.take_notices("wisp")
        notice, = notices
        self.assertIn("Added notes/artifacts/show/slides/six.html", notice)
        self.assertIn("Deleted notes/artifacts/show/slides/five.html", notice)
        self.assertFalse((self.root / "slides/five.html").exists())
        self.assertIn('Slide order: ["one", "two", "three", "four", "five"] → ["two", "one", "three", "four", "six"]',
                      notice)
        self.assertIn('Skipped slides: [] → ["four"]', notice)
        self.assertIn('Title: "The show" → "Revised"', notice)
        self.assertEqual(notice.count("(diff cut)"), 4)
        self.assertIn("reached 8000 characters", notice)

    def test_web_google_export_checks_origin_token_and_body_limit(self):
        cookie = self.paired()
        path = "/i/wisp/deck/google"
        request = {"slug": "show", "account": "work", "title": "Test",
                   "data": base64.b64encode(b"PK\x03\x04test").decode()}
        body = json.dumps(request).encode()
        headers = {"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie),
                   "content-type": "application/json"}
        with mock.patch.object(gslides, "accounts", return_value=[{"alias": "work"}]), \
                mock.patch.object(gslides, "export", return_value={"url": "https://docs.google.com/presentation/d/id/edit"}) as export:
            self.assertEqual(json.loads(self.req(path, cookie=cookie).body), {"accounts": [{"alias": "work"}]})
            self.assertEqual(self.req(path, "POST", cookie=cookie, body=body,
                                      headers={**headers, "sec-fetch-site": "cross-site"}).status, 403)
            with mock.patch.object(gslides, "BODY_LIMIT", 10):
                self.error(self.req(path, "POST", cookie=cookie, body=body, headers=headers), 413, "too_large")
            export.assert_not_called()
            response = self.req(path, "POST", cookie=cookie, body=body, headers=headers)
            self.assertEqual(response.status, 200, response.body)
            self.assertEqual(json.loads(response.body), {"url": "https://docs.google.com/presentation/d/id/edit"})
            export.assert_called_once_with("work", "Test", b"PK\x03\x04test")
