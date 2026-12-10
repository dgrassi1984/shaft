"""Decks through the artifact reader, paired web frame and app API."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from urllib.parse import urlencode
from unittest import mock

from supervisor import artifacts, deck, doc_comments, web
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
            self.assertIn('src="/i/wisp/artifact?a=show"', markup)
        self.assertNotEqual(first, second)
        f = self.req("/i/wisp/artifact?a=show", cookie=cookie, headers={"sec-fetch-dest": "iframe"})
        self.assertEqual(f.status, 200, f.body)
        self.assertEqual(f.headers["Content-Security-Policy"], deck.header_policy())
        self.assertEqual(f.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(self.req("/i/wisp/artifact?a=show", cookie=cookie).status, 403)
        forged = web._secured(web.Response(200, b"", {"Content-Security-Policy": deck.header_policy() + "; script-src *"}))
        self.assertEqual(forged.headers["Content-Security-Policy"], web.CSP)
        self.assertEqual(forged.headers["X-Frame-Options"], "DENY")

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
