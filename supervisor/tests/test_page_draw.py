"""Read assembled artifacts in the shared headless Chromium and its page sandbox."""
import fcntl
import json
import os
import subprocess
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from supervisor import artifacts, browser, core, page_draw
from supervisor.core import PROJECT


class LeftFoldersTest(unittest.TestCase):
    def test_only_folders_no_server_holds_are_deleted(self):
        with TemporaryDirectory() as tmp, mock.patch.object(page_draw.tempfile, "gettempdir", return_value=tmp):
            held, left, bare, fresh, other, link = (
                Path(tmp) / name for name in [page_draw.PREFIX + n for n in ("held", "left", "bare", "fresh")]
                + ["shaft-page-marks-x", page_draw.PREFIX + "link"])
            for folder in (held, left, bare, fresh, other):
                folder.mkdir()
            for folder in (held, left, fresh, other):
                (folder / page_draw.OWNER).touch()
            link.symlink_to(other)
            for folder in (held, left, bare, other):
                os.utime(folder, (1, 1))
            with open(held / page_draw.OWNER) as owner:
                fcntl.flock(owner, fcntl.LOCK_EX)
                page_draw.clear_left()
            self.assertEqual({p.name for p in Path(tmp).iterdir()}, {p.name for p in (held, fresh, other, link)})


class PressValidationTest(unittest.TestCase):
    def test_trial_timeout_keeps_the_successful_read(self):
        draw = mock.Mock(side_effect=page_draw.NotDrawn("the page took too long"))
        self.assertIsNone(page_draw._trial(draw, "", "{}", "Milk"))
        draw.assert_called_once_with("", "{}", "press", "Milk")

    def test_no_trial_while_another_page_waits(self):
        draw = mock.Mock()
        with mock.patch.object(page_draw, "_queue", [None]):
            self.assertIsNone(page_draw._trial(draw, "", "{}", "Milk"))
        draw.assert_not_called()

    def test_press_checks_state_limits_and_cannot_write_the_publication_key(self):
        rows = [{"label": "Milk", "text": "Milk", "done": False}]
        for edits in ([["shaft.widget", "remove", None]], [["milk\n", "set", "true"]],
                      [["milk", "set", "1e309"]], [["milk", "set", json.dumps("x" * artifacts.MAX_STATE)]],
                      [[str(i), "set", "true"] for i in range(artifacts.MAX_STATE_KEYS + 1)]):
            with self.subTest(key=edits[0][0]):
                draw = mock.Mock(return_value={"rows": rows, "boxes": True, "published": False,
                                               "proposed": False, "edits": edits})
                with self.assertRaises(page_draw.NotTicked):
                    page_draw._press(draw, "", "{}", "Milk")
                draw.assert_called_once()

    def test_press_reopens_with_just_the_staged_edits(self):
        milk = {"label": "Milk", "text": "Milk", "done": False}
        bread = {"label": "Bread", "text": "Bread", "done": False}
        before = {"rows": [milk, bread], "boxes": True, "published": False, "proposed": False,
                  "edits": [["milk", "set", "true"], ["old", "remove", None]]}
        after = {"rows": [bread, {**milk, "done": True}], "boxes": True, "publication": False}
        draw = mock.Mock(side_effect=[before, after])
        state = '{"old":true,"number":9007199254740993}'
        kept = '{"number":9007199254740993,"milk":true}'
        self.assertEqual(page_draw._press(draw, "", state, "Milk"), (kept, after))
        self.assertEqual(draw.call_args_list, [mock.call("", state, "press", "Milk"), mock.call("", kept, "verify")])

    def test_bad_rows_or_press_edits_are_not_drawn(self):
        cases = [
            ("read", {"boxes": True, "published": None, "publication": False, "text": "", "items": [None]}),
            ("read", {"boxes": True, "published": None, "publication": False, "text": "",
                      "items": [{"text": "Milk", "done": 1}]}),
            ("press", {"boxes": True, "published": False, "proposed": False, "rows": [],
                       "edits": [["milk", "set", {"milk": True}]]}),
            ("verify", {"boxes": True, "published": None, "publication": False, "text": "",
                        "items": [], "rows": [{"text": "Milk", "done": True}]}),
        ]
        for mode, answer in cases:
            with self.subTest(mode=mode, answer=answer), self.assertRaises(page_draw.NotDrawn):
                page_draw._checked_answer(answer, mode)


class PageDrawTest(unittest.TestCase):
    def setUp(self):
        # A gate copy is inside the main checkout. A linked worktree points to its Git directory.
        roots = [PROJECT, *PROJECT.parents]
        git = PROJECT / ".git"
        if git.is_file():
            gitdir = (PROJECT / git.read_text().split(":", 1)[1].strip()).resolve()
            roots.append(gitdir.parents[2])
        for root in roots:
            with mock.patch.object(browser, "BROWSERS", root / ".browsers"):
                if browser.headless() is not None:
                    break
        else:
            self.skipTest("no shared headless Chromium (shaft browser install)")
        self.enterContext(mock.patch.object(browser, "BROWSERS", root / ".browsers"))
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        instance = self.root / "example"
        self.enterContext(mock.patch.object(artifacts, "instance_root", return_value=instance))
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.root / "supervisor"))
        self.addCleanup(artifacts._cache.clear)
        self.folder = instance / "notes" / "artifacts" / "shopping"
        self.folder.mkdir(parents=True)

    def draw(self, html):
        (self.folder / "index.html").write_text(html)
        shown = artifacts.page("example", "shopping")
        return page_draw.read(shown["html"], artifacts.state("example", "shopping"))

    def checklist(self, press, bread="Bread"):
        (self.folder / "index.html").write_text(f"""
            <ul><li><input type="checkbox" id="milk">Milk</li>
            <li><input type="checkbox" id="bread">{bread}</li></ul>
            <script>(async () => {{
                const state = await SHAFT.state.get();
                milk.checked = !!state.milk;
                document.querySelector('#bread').checked = !!state.bread;
                milk.onchange = async () => {{ {press} }};
            }})();</script>
        """)
        return artifacts.page("example", "shopping")["html"]

    def assert_items(self, found):
        self.assertEqual(found["items"], [{"text": "Milk", "done": False}, {"text": "Bread", "done": True}])

    def test_list_drawn_from_data_and_state(self):
        (self.folder / "data.json").write_text('["Milk", "Bread"]')
        state = self.folder / "state.json"
        state.write_text('{"checked":"Bread"}')
        before = state.read_bytes(), state.stat().st_mtime_ns
        self.assert_items(self.draw("""
            <ul id="shopping"></ul>
            <script>(async () => {
                const checked = await SHAFT.state.get('checked');
                await SHAFT.state.set('checked', 'Milk');
                document.querySelector('#shopping').innerHTML = SHAFT_DATA.map(item =>
                    `<li><input type="checkbox" ${checked === item ? 'checked' : ''}>${item}</li>`).join('');
            })();</script>
        """))
        self.assertEqual((state.read_bytes(), state.stat().st_mtime_ns), before)

    def test_filter_beside_list_is_not_an_item(self):
        self.assert_items(self.draw("""
            <label><input type="checkbox">Show finished</label>
            <ul><li><input type="checkbox">Milk</li><li><input type="checkbox" checked>Bread</li></ul>
        """))

    def test_inline_filters_are_not_a_list(self):
        found = self.draw("""
            <label><input type="checkbox">Milk</label>
            <label><input type="checkbox" checked>Bread</label>
        """)
        self.assertEqual(found["items"], [])

    def test_stacked_labels_are_a_list(self):
        self.assert_items(self.draw("""
            <style>label { display: block; }</style>
            <label><input type="checkbox">Milk</label>
            <label><input type="checkbox" checked>Bread</label>
        """))

    def test_table_rows_are_a_list(self):
        self.assert_items(self.draw("""
            <table><tr><td><input type="checkbox"></td><td>Milk</td></tr>
            <tr><td><input type="checkbox" checked></td><td>Bread</td></tr></table>
        """))

    def test_struck_through_list_item_is_finished(self):
        found = self.draw("<ul><li>Milk</li><li><s>Bread</s></li></ul>")
        self.assert_items(found)
        self.assertFalse(found["tickable"])

    def test_hidden_checkbox_in_a_visible_custom_row_counts(self):
        self.assert_items(self.draw("""
            <div role="list">
                <div role="listitem"><input type="checkbox" hidden>Milk</div>
                <div role="listitem"><input type="checkbox" hidden checked>Bread</div>
            </div>
        """))

    def test_plain_text_omits_title_heading_and_buttons(self):
        found = self.draw("""
            <title>Shopping</title><h1>Shopping</h1>
            <p>Milk and Bread.</p><button>Refresh</button>
        """)
        self.assertEqual(found, {"published": None, "publication": False, "boxes": False, "tickable": False,
                                 "text": "Milk and Bread.", "items": []})

    def test_empty_page(self):
        self.assertEqual(self.draw("<title>Shopping</title><body></body>"),
                         {"published": None, "publication": False, "boxes": False, "tickable": False,
                          "text": "", "items": []})

    def test_widget_publication_is_captured(self):
        found = self.draw('<script>SHAFT.widget({text: "Shopping"});</script>'
                          '<ul><li><input type="checkbox">Milk</li></ul>')
        self.assertEqual(json.loads(found["published"]), {"text": "Shopping"})
        self.assertFalse(found["tickable"])
        self.assertFalse((self.folder / "widget.json").exists())

    def test_press_stages_multiple_keys_and_reads_the_saved_list(self):
        html = self.checklist("""
            await SHAFT.state.set('milk', true);
            await SHAFT.state.set('bread', true);
            await SHAFT.state.remove('old');
        """)
        state = '{"milk":false,"bread":true,"old":true,"number":9007199254740993}'
        self.assertTrue(page_draw.read(html, state)["tickable"])
        kept, after = page_draw.tick(html, state, "Milk")
        self.assertEqual(json.loads(kept), {"milk": True, "bread": True, "number": 9007199254740993})
        self.assertEqual(after["items"], [{"text": name, "done": True} for name in ("Milk", "Bread")])
        self.assertFalse(after["tickable"])
        self.assertFalse((self.folder / "state.json").exists())

    def test_press_without_a_save(self):
        html = self.checklist("")
        self.assertFalse(page_draw.read(html, "{}")["tickable"])
        with self.assertRaises(page_draw.NotTicked):
            page_draw.tick(html, "{}", "Milk")

    def test_press_cannot_send_a_proposal_or_publish_a_widget(self):
        for side_effect in ("await SHAFT.propose('Milk')", "await SHAFT.widget({text: 'Milk'})"):
            with self.subTest(side_effect=side_effect):
                html = self.checklist("await SHAFT.state.set('milk', true); " + side_effect)
                self.assertFalse(page_draw.read(html, "{}")["tickable"])
                with self.assertRaises(page_draw.NotTicked):
                    page_draw.tick(html, "{}", "Milk")

    def test_duplicate_text_includes_done_items(self):
        html = self.checklist("await SHAFT.state.set('milk', true);", bread="Milk")
        state = '{"bread":true}'
        self.assertFalse(page_draw.read(html, state)["tickable"])
        with self.assertRaises(page_draw.Changed):
            page_draw.tick(html, state, "Milk")

    def test_a_page_that_saves_a_moment_later_loses_nothing(self):
        html = self.checklist("""setTimeout(async () => {
            await SHAFT.state.set('milk', true);
            setTimeout(() => SHAFT.state.set('when', 'noon'), 350);
        }, 700)""")
        self.assertTrue(page_draw.read(html, "{}")["tickable"])
        self.assertEqual(json.loads(page_draw.tick(html, "{}", "Milk")[0]), {"milk": True, "when": "noon"})

    def test_a_finished_row_can_change_its_words_or_go_away(self):
        for finished in ("'<li><input type=checkbox checked>Milk, done at noon</li>'", "''"):
            with self.subTest(finished=finished):
                html = self.checklist("await SHAFT.state.set('milk', true);").replace(
                    "milk.onchange =", f"if (state.milk) milk.closest('li').outerHTML = {finished}; milk.onchange =")
                self.assertTrue(page_draw.read(html, "{}")["tickable"])
                kept, after = page_draw.tick(html, "{}", "Milk")
                self.assertEqual(json.loads(kept), {"milk": True})
                self.assertIn({"text": "Bread", "done": False}, after["items"])

    def test_a_page_whose_ticks_are_known_is_not_pressed_again(self):
        html = self.checklist("")
        self.assertTrue(page_draw.read(html, "{}", True)["tickable"])
        with self.assertRaises(page_draw.NotTicked):        # a real tick is still checked
            page_draw.tick(html, "{}", "Milk")

    def test_press_cannot_change_another_row(self):
        html = self.checklist("await SHAFT.state.set('milk', true); await SHAFT.state.set('bread', true);")
        self.assertFalse(page_draw.read(html, "{}")["tickable"])
        with self.assertRaises(page_draw.NotTicked):
            page_draw.tick(html, "{}", "Milk")

    def test_a_page_read_sends_and_keeps_nothing(self):
        found = self.draw("""<p id="said"></p><script>(async () => {
            await SHAFT.state.set('checked', 'Milk');
            try { await SHAFT.propose('Buy milk'); said.textContent = 'sent'; } catch (e) { said.textContent = 'refused'; }
        })();</script>""")
        self.assertEqual(found["text"], "refused")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["index.html"])

    def test_a_list_that_comes_late_is_waited_for(self):
        self.assert_items(self.draw("""<title>Shopping</title><h1>Shopping</h1><ul id="l"><li>Loading…</li></ul><script>
            setTimeout(() => { l.innerHTML = '<li><input type="checkbox">Milk</li>'; }, 1500);
            setTimeout(() => l.insertAdjacentHTML('beforeend', '<li><input type="checkbox" checked>Bread</li>'), 1600);
            </script>"""))

    def test_a_page_that_only_loads_is_not_read(self):
        for text in ("Loading…", "Un attimo...", "Caricamento in corso"):
            with self.subTest(text=text), self.assertRaisesRegex(page_draw.NotDrawn, "still loading"):
                self.draw(f"<title>Shopping</title><h1>Shopping</h1><p>{text}</p>")

    def test_select_all_and_an_old_price_are_not_items(self):
        self.assert_items(self.draw("""<table><thead><tr><th><input type="checkbox" aria-label="All"></th><th>What</th></tr>
            </thead><tr><td><input type="checkbox"></td><td>Milk</td></tr>
            <tr><td><input type="checkbox" checked></td><td>Bread</td></tr></table>"""))
        self.assertEqual(self.draw("<ul><li>Milk from the farm <s>2</s> 1</li><li>Bread</li></ul>")["items"], [])

    def test_a_page_cannot_answer_in_the_readers_place(self):
        for answer in ("'[]'", "'{\"published\":{\"text\":\"hi\"}}'", "'\"' + 'A'.repeat(3e6) + '\"'"):
            with self.subTest(answer=answer[:20]), self.assertRaises(page_draw.NotDrawn):
                self.draw(f"<p>Milk</p><script>JSON.stringify = () => {answer};</script>")

    def test_the_sandbox_looks_up_no_name(self):
        from supervisor import sandbox
        with TemporaryDirectory() as tmp:
            profile = Path(tmp) / "page.sb"
            profile.write_text(sandbox.page_profile(Path(tmp), core.HOME))
            lookup = ["/usr/bin/perl", "-e", 'print gethostbyname("apple.com") ? "found" : "nothing"']
            done = subprocess.run(sandbox.wrap(profile, lookup), capture_output=True, text=True)
        self.assertEqual(done.stdout, "nothing", done.stderr)

    def test_alert_does_not_block_the_page(self):
        found = self.draw('<script>alert("Shopping");</script><p>Milk</p>')
        self.assertEqual(found["text"], "Milk")

    def test_endless_loop_stops_at_deadline_and_cleans_up(self):
        launched = []
        popen = subprocess.Popen

        def capture(*args, **kwargs):
            proc = popen(*args, **kwargs)
            launched.append((proc, kwargs["cwd"]))
            return proc

        with mock.patch.object(page_draw, "DEADLINE_S", 2), mock.patch.object(subprocess, "Popen", side_effect=capture):
            start = time.monotonic()
            with self.assertRaisesRegex(page_draw.NotDrawn, "the page took too long"):
                self.draw("<script>while (true) {}</script>")
            self.assertLess(time.monotonic() - start, 3)
        (proc, folder), = launched
        self.assertIsNotNone(proc.poll())
        self.assertFalse(folder.exists())
        # Descendants may take a moment to leave the killed process group.
        until = time.monotonic() + 1
        while True:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                break
            if time.monotonic() >= until:
                self.fail("the browser process group survived the deadline")
            time.sleep(0.01)

    def test_raw_page_cannot_load_local_http_or_a_file_outside_its_folder(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
        requests = []

        class ImageHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.end_headers()
                self.wfile.write(svg)

            def log_message(self, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), ImageHandler))
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 1)
        self.addCleanup(server.shutdown)
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        self.addCleanup(conn.close)
        conn.request("GET", "/direct.svg")
        response = conn.getresponse()
        self.assertEqual((response.status, response.read()), (200, svg))

        outside = self.root / "outside.svg"
        outside.write_bytes(svg)
        found = page_draw.read(f"""<!doctype html>
            <p id="http">HTTP pending</p><p id="file">File pending</p>
            <script>
                function load(id, name, url) {{
                    const status = document.getElementById(id);
                    const image = new Image();
                    image.onload = () => status.textContent = `${{name}} loaded`;
                    image.onerror = () => status.textContent = `${{name}} blocked`;
                    image.src = url;
                    document.body.append(image);
                }}
                load('http', 'HTTP', 'http://127.0.0.1:{server.server_port}/page.svg');
                load('file', 'File', '{outside.as_uri()}');
            </script>
        """, "{}")
        self.assertEqual(found["text"], "HTTP blocked · File blocked")
        self.assertEqual(requests, ["/direct.svg"])
