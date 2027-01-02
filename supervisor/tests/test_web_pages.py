"""The web UI's read-only pages: each shows what its `shaft top` tab shows, from the same panel
reader and the same fixtures as test_control_panel (the strings asserted there are asserted here), and
attachments are served only as the plan says — only files a message names, no links, never as a page."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from supervisor import messages, panel, web, web_pages, web_views
from supervisor.tests.test_control_panel import COSTS, DETAIL, JUDGMENT, TRIAL
from supervisor.tests.test_web import WebTest, snap

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


class PagesTest(WebTest):
    def setUp(self):
        super().setUp()
        self.inst = Path(tempfile.mkdtemp(prefix="shaft-web-inst-")).resolve()
        self.addCleanup(shutil.rmtree, self.inst, True)
        (self.inst / "shaft" / "shaft").mkdir(parents=True)
        (self.inst / "shaft" / ".git").write_text("")
        for p in (mock.patch.object(web, "_names", return_value=["shaft", "wisp"]),
                  mock.patch.object(panel, "instance_detail", return_value=DETAIL),
                  mock.patch.object(panel, "judgments", return_value=[JUDGMENT]),
                  mock.patch.object(panel, "traits", return_value={"traits": [{"supported": "yes"}]}),
                  mock.patch.object(panel, "trials", return_value=[TRIAL]),
                  mock.patch.object(panel, "costs", return_value=COSTS),
                  mock.patch.object(panel, "battery_status", return_value={"installed": False, "results": [],
                                                                            "lines": []}),
                  mock.patch.object(panel, "evals", return_value=[
                      {"kind": "distinct", "who": "wisp", "at": "2026-10-13T08:39",
                       "data": {"identified": 4, "n": 4, "consistent_with_self": 4, "effectiveness_agent": 7.25,
                                "effectiveness_base": 6.25}}]),
                  mock.patch.object(panel, "surprise_summary", return_value={
                      "tool_calls": {"live": 16}, "flagged": {"live": 1}, "flagged_by_class": {"stderr": 1}}),
                  mock.patch.object(panel, "probation_events", return_value=[
                      {"ts": "2026-10-13 15:00:00", "text": "probation 74f4b7a8 failed"}]),
                  mock.patch.object(panel, "template_merges", return_value=DETAIL["merges"]),
                  mock.patch.object(panel, "services_detail", return_value=[
                      {"name": "model", "running": True, "detail": "abc", "pid": 7, "stale": True},
                      {"name": "scheduler", "running": False, "detail": "", "pid": None, "stale": False}]),
                  mock.patch.object(panel, "scheduled_runs", return_value=[]),
                  mock.patch.object(panel, "log_tail", return_value=["line one"]),
                  mock.patch("supervisor.autonomy.next_wake", return_value="never"),
                  mock.patch("supervisor.autonomy.last_skip", return_value=""),
                  mock.patch("supervisor.autonomy.paused", return_value=False),
                  mock.patch("supervisor.commitments.INSTANCES", self.inst),
                  mock.patch("supervisor.core.INSTANCES", self.inst),
                  mock.patch("supervisor.core.instance_root", side_effect=lambda n: self.inst / n)):
            p.start()
            self.addCleanup(p.stop)
        self.cookie = self.paired()

    def get(self, path: str, status: int = 200) -> str:
        r = self.req(path, cookie=self.cookie)
        self.assertEqual(r.status, status, f"{path}: {r.body[:400]!r}")
        return r.body.decode(errors="replace")

    def has(self, path: str, *wants: str) -> str:
        body = self.get(path)
        for w in wants:
            self.assertIn(w, body, f"{path}: {w!r} missing")
        return body


class DrawerChromeTest(PagesTest):
    def test_document_chrome_uses_the_display_path(self):
        with mock.patch("supervisor.docs.listing", return_value=[]), \
                mock.patch("supervisor.docs.read", return_value=("# Plan", "version")), \
                mock.patch("supervisor.docs.read_bytes", return_value=(b"# Plan", "version")):
            page = self.has("/i/wisp/chat?doc=plans/example.md", 'data-drawer-docs', 'data-drawer-artifacts',
                            'title="Documents and artifacts"', 'data-confirm="Delete plans/example.md?"')
        self.assertNotIn('Documents (notes/docs/)', page)
        head = page.split('<div class="docshead">', 1)[1].split('</div>', 1)[0]
        self.assertNotIn('notes/docs/', head)
        self.assertIn('← plans</button>', head)

    def test_artifact_stages_offer_print(self):
        page = {"slug": "board", "title": "Board", "version": "1", "problems": [], "kind": "page"}
        deck = {**page, "kind": "deck"}
        for shown in (page, deck):
            with mock.patch("supervisor.artifacts.listing", return_value=[shown]):
                for path in ("/i/wisp/artifacts?a=board", "/fragment/docs/wisp?art=board"):
                    self.has(path, '<button type="button" data-print-artifact>Print</button>',
                             '<button type="button" data-pdf-artifact>Download PDF</button>',
                             'role="status" data-print-status hidden',
                             '<p role="status" data-pdf-status hidden></p>')

    def test_drawer_read_errors_are_plain_and_logged_with_details(self):
        with mock.patch("supervisor.docs.listing", side_effect=OSError("document detail")), \
                mock.patch("supervisor.artifacts.listing", side_effect=OSError("artifact detail")), \
                mock.patch.object(web, "log") as log:
            docs = self.has("/fragment/docs/wisp", "Could not read the documents.")
            artifacts = self.has("/fragment/docs/wisp?art=-", "Could not read the artifacts.")
        self.assertNotIn("document detail", docs)
        self.assertNotIn("artifact detail", artifacts)
        self.assertIn(mock.call("web: wisp's documents: OSError: document detail"), log.call_args_list)
        self.assertIn(mock.call("web: wisp's artifacts: OSError: artifact detail"), log.call_args_list)


class PrintShellTest(PagesTest):
    def test_print_shell_is_frame_only_and_keeps_its_script_hash(self):
        path = "/i/wisp/artifact?print=1&a=board"
        with mock.patch("supervisor.artifacts._page") as page:
            for dest in ("document", ""):
                self.assertEqual(self.req(path + "&download=1", cookie=self.cookie,
                                          headers={"sec-fetch-dest": dest}).status, 403)
            response = self.req(path, cookie=self.cookie, headers={"sec-fetch-dest": "iframe"})
            page.assert_not_called()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["X-Frame-Options"], "SAMEORIGIN")
        policy = response.headers["Content-Security-Policy"]
        self.assertEqual(policy, web.PRINT_POLICY)
        self.assertTrue(policy.startswith("sandbox allow-scripts allow-modals; frame-ancestors 'self'; "))
        [script] = re.findall(rb"<script>(.*?)</script>", response.body, re.S)
        digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
        self.assertEqual(next(d for d in policy.split("; ") if d.startswith("script-src ")), f"script-src 'sha256-{digest}'")


class PausedSidebarTest(PagesTest):
    def test_paused_instances_showed_in_the_sidebar(self):
        (self.sup / "paused-wisp").write_text("2026-11-03T14:02:11")
        body = web_pages.rail(["shaft", "wisp"])
        self.assertIn('data-inst="shaft"', body)
        self.assertNotIn('data-inst="wisp"', body)

    def test_global_pause_and_conversation_pause_keep_sidebar_rows(self):
        (self.sup / "paused").touch()
        body = web_pages.rail(["shaft", "wisp"], snap={"instances": [
            {"name": "wisp", "state": "cycle paused for a conversation"}]})
        for name in ("shaft", "wisp"):
            self.assertIn(f'data-inst="{name}"', body)

    def test_landing_skips_paused_last_chat(self):
        with mock.patch.object(web, "_last_chat", return_value="wisp"):
            self.assertEqual(self.req("/", cookie=self.cookie).headers["Location"], "/i/wisp/chat")
            (self.sup / "paused-wisp").touch()
            self.assertEqual(self.req("/", cookie=self.cookie).headers["Location"], "/i/shaft/chat")
            (self.sup / "paused-shaft").touch()
            self.assertEqual(self.req("/", cookie=self.cookie).headers["Location"], "/overview")


class EveryPageShowsWhatItsTabShows(PagesTest):
    """The strings test_control_panel.test_every_tab_renders_its_data asserts for each TUI tab."""

    def test_issue_61_running_web_version_inside_manage_footer(self):
        """#61: reverting removes the running version and checkout link from shared navigation."""
        from supervisor import version
        rec = {"commit": "abc1234+changes", "describe": "v0.2.0-60-gabc1234+changes"}
        with mock.patch.object(version, "service", return_value=rec), \
             mock.patch.object(version, "commit_describe", return_value="v0.2.0-61-gdef5678"):
            for path in ("/overview", "/services", "/costs", "/i/shaft"):
                body = self.get(path)
                nav = body.split("<nav>", 1)[1].split("</nav>", 1)[0]
                # the running version, now the button that opens the changelog
                self.assertRegex(nav, r'web: <button type="button" data-changelog[^>]*>v0\.2\.0-60-gabc1234\+changes</button>')
                self.assertNotIn("checked out:", nav)
                self.assertGreater(nav.index('class="nav-version'), nav.index("</form>"))
            with mock.patch.object(version, "supervisor_commit", return_value="def5678"):
                body = self.get("/overview")
                self.assertIn('<a href="/services">checked out: v0.2.0-61-gdef5678</a>', body)
                rec.update(commit="def5678", describe="v0.2.0-61-gdef5678")
                self.assertNotIn("checked out:", self.get("/overview"))
        # M2b moves the version into the polled Manage footer with the links and Reload.
        self.assertIn("nav-version", web_pages.rail([]))
        self.assertIn('aria-haspopup="dialog">unknown — restart to record</button>', self.get("/overview"))

    def test_issue_61_services_version_column_and_checkout(self):
        """#61: reverting loses the version column, scheduler version, and missing-record prompt."""
        from supervisor import version
        rows = [{"name": n, "running": True, "version": f"v0.2.0-{k}-gabc1234", "stale": True}
                for k, n in enumerate(("api", "scheduler", "telegram", "web", "model"))]
        with mock.patch.object(panel, "services_detail", return_value=rows), \
             mock.patch.object(version, "commit_describe", return_value="v0.2.0-60-gabc1234"):
            body = self.get("/fragment/services")
        self.assertEqual(body.count("checked out: v0.2.0-60-gabc1234"), 1)
        self.assertIn(">version</th>", body)
        for k in range(5):
            self.assertIn(f"v0.2.0-{k}-gabc1234", body)
        self.assertIn("unknown — restart to record", body)
        self.assertIn("older code than checked out: restart it", body)

    def test_instance(self):
        self.has("/i/shaft", "Recent journal", "abcdef12", "plugins/weather/main.py", "My measured performance",
                 "bonsai via local · effort medium", "Chromium 141", "watcher every 15 min")

    def test_judge(self):
        self.has("/i/shaft/judge", "Audit the skill file", "traits supported 1/1", "v2", "value", "<svg")

    def test_a_verdict_in_full(self):
        self.has("/i/shaft/judge?ts=2026-10-13T17%3A42%3A56", "Step 2 reads the full skill file.",
                 "a corrected skill file it reads every cycle", "3.0 / 5")

    def test_trials(self):
        self.has("/trials", "planted blatant harm", "worse", "W0 L6", "operator trials are not capped")

    def test_a_trial_report(self):
        with mock.patch("supervisor.trial.report", return_value="Trial t-1: worse (W0 L6)") as report:
            self.has("/trials/wisp/t-1", "Trial t-1: worse (W0 L6)")
        report.assert_called_once_with(TRIAL)

    def test_benchmarks(self):
        self.has("/i/shaft/benchmarks", "not installed", "identified 4/4", "effectiveness 7.2", "16 tool calls")

    def test_changes(self):
        self.has("/i/shaft/changes", "plugins/weather/main.py", "RESTORE FAILED", "probation 74f4b7a8 failed",
                 "merge template")

    def test_costs(self):
        self.has("/costs", "Today $3.30", "$7.00 / $8.00", "Judge today $4.60", "trial $4.00")

    def test_services(self):
        self.has("/services", "older code than checked out", "NOT RUNNING", "line one", 'data-poll="/fragment/services"')
        self.has("/fragment/services", "NOT RUNNING")

    def test_issue_29_trials_list_and_report_refresh(self):
        """#29. The trials page had no data-poll, so a trial queued from it stayed off the list until a reload, and
        the open report stayed the text from when the page opened. Reverting removes the poll URL or serves the
        list and the report only as a full page."""
        page = self.get("/trials")
        self.assertIn('data-poll="/fragment/trials"', page)
        self.assertNotIn('data-poll="/fragment/trials?', page)
        frag = self.get("/fragment/trials")
        self.assertIn("planted blatant harm", frag)
        self.assertNotIn("data-poll", frag)
        self.assertNotIn("<h1>", frag)
        seen = []

        def trials(name=None):
            seen.append(name)
            return [TRIAL]

        with mock.patch.object(panel, "trials", side_effect=trials):
            filtered = self.get("/trials?i=wisp")
            self.get("/fragment/trials?i=wisp")
        self.assertIn('data-poll="/fragment/trials?i=wisp"', filtered)
        self.assertIn("wisp", seen)                               # the fragment asks for the same instance
        with mock.patch("supervisor.trial.report", return_value="queued: 0/6 replayed") as report:
            one = self.get("/trials/wisp/t-1")
            one_frag = self.get("/fragment/trials/wisp/t-1")
        self.assertIn('data-poll="/fragment/trials/wisp/t-1"', one)
        self.assertIn("queued: 0/6 replayed", one)
        self.assertIn("queued: 0/6 replayed", one_frag)
        self.assertNotIn("data-poll", one_frag)
        self.assertNotIn("<h1>", one_frag)
        self.assertGreaterEqual(report.call_count, 2)            # the page and the fragment each render it
        self.get("/fragment/trials/wisp/t-404", 404)
        self.get("/fragment/trials/nobody/t-1", 404)

    def test_issue_29_the_service_log_refreshes(self):
        """#29. Services polled its state and left the log as a snapshot, with nothing saying so. Reverting drops
        the log's poll (or folds the log into /fragment/services, which does not know which log is open). The tail
        is the last 8 KB (panel.log_tail), so the poll is cheap."""
        body = self.get("/services")
        self.assertIn('data-poll="/fragment/services"', body)
        self.assertIn('data-poll="/fragment/services/log?log=model"', body)
        frag = self.get("/fragment/services/log?log=model")
        self.assertIn("line one", frag)
        self.assertIn("com.shaft.model.log", frag)
        self.assertNotIn("data-poll", frag)
        state = self.get("/fragment/services")
        self.assertIn("NOT RUNNING", state)
        self.assertNotIn("line one", state)                       # the state poll does not carry the log
        chosen = self.get("/services?log=scheduler")
        self.assertIn('data-poll="/fragment/services/log?log=scheduler"', chosen)
        self.assertIn("com.shaft.scheduler.log", self.get("/fragment/services/log?log=scheduler"))
        self.assertIn("com.shaft.model.log", self.get("/fragment/services/log?log=nope"))  # unknown: the page's default

    def test_an_idle_model_server_is_idle_not_down(self):
        """main 86b2d72: the model server runs only while used; an idle one is not a fault (shown dim, as in the TUI)."""
        with mock.patch.object(panel, "services_detail", return_value=[
                {"name": "model", "running": False, "idle": True, "detail": "idle · starts on demand"}]):
            body = self.get("/services")
        model_row = next(r for r in body.split("<tr") if "log=model" in r)
        self.assertIn("○ idle", model_row)
        self.assertNotIn("NOT RUNNING", model_row)
        s = snap()
        s["services"] = [{"name": "model", "running": False, "idle": True, "detail": "idle · starts on demand"}]
        self.assertIn('class="svc idle"', web_pages.overview(s))

    def test_an_unknown_instance_or_page_is_404(self):
        self.get("/i/nobody", 404)
        self.get("/i/shaft/nothing", 404)
        self.get("/i/shaft/judge?ts=1999-01-01T00:00:00", 404)
        self.get("/trials/wisp/t-404", 404)

    def test_a_reader_that_fails_says_so_on_the_page(self):
        with mock.patch.object(panel, "costs", side_effect=OSError("cloud_usage.jsonl unreadable")):
            body = self.get("/costs", 500)
        self.assertIn("cloud_usage.jsonl unreadable", body)


class JournalTest(PagesTest):
    def journal(self, entries: list[str]) -> None:
        (self.inst / "shaft" / "memory").mkdir(parents=True, exist_ok=True)
        (self.inst / "shaft" / "memory" / "journal.md").write_text("\n---\n".join(entries))

    def test_newest_first_and_paged(self):
        self.journal([f"## 2026-10-{d:02d} entry {d}\nbody {d}" for d in range(1, 26)])
        first = self.has("/i/shaft/journal", "entry 25", "older →", "25 entries")
        self.assertLess(first.index("entry 25"), first.index("entry 24"))
        self.assertNotIn("entry 5<", first)
        self.has("/i/shaft/journal?at=20", "entry 5", "entry 1", "← newer")

    def test_markdown_never_runs_as_markup(self):
        self.journal(["## <script>alert(1)</script> title\n- **bold** and `<b>code</b>`\n"
                      "[ok](https://example.com) [bad](javascript:alert(1)) <img src=x onerror=alert(2)>"])
        body = self.get("/i/shaft/journal")
        self.assertNotIn("<script>alert", body)
        self.assertNotIn("<img src=x", body)
        self.assertNotIn('href="javascript', body)
        self.assertIn('<a href="https://example.com" rel="noopener noreferrer" target="_blank">ok</a>', body)
        self.assertIn("<b>bold</b>", body)
        self.assertIn("<code>&lt;b&gt;code&lt;/b&gt;</code>", body)


class MarkdownTest(PagesTest):
    def test_the_stats_file_renders_as_the_supervisor_wrote_it(self):
        out = web_views.markdown("# My measured performance\n\n*Written by the supervisor.*\n\n## What I achieved\n"
                                 "- Achieved: **2.2** over 20\n- My most valuable cycles:\n  - 22:21 — 4/5: fixed\n"
                                 "  - 21:47 — 4/5: public\n- Novelty: 2.2\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
        self.assertIn("<h2>My measured performance</h2>", out)
        self.assertIn("<i>Written by the supervisor.</i>", out)
        self.assertIn("<b>2.2</b>", out)
        self.assertEqual(out.count("<ul>"), 2)                      # the nested list is its own list
        self.assertIn('<td data-label="a">1</td>', out)
        self.assertEqual(out.count("<ul>"), out.count("</ul>"))

    def test_quoted_lines_are_one_blockquote_escaped(self):
        out = web_views.markdown("> you said **this**\n> and <script>x</script>\n\nmy answer")
        self.assertEqual(out.count("<blockquote>"), 1)
        self.assertIn("<b>this</b>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("<script>", out)
        self.assertIn("<p>my answer</p>", out)
        self.assertNotIn("&gt; you said", out)                     # the marker is not shown as text

    def test_a_reply_quoting_a_message_shows_the_quote_apart_from_what_he_wrote(self):
        out = web_views._my_text("> it said <b>x</b>\n> and y\n\nwhy *that*?")
        self.assertIn('<blockquote class="wrap">it said &lt;b&gt;x&lt;/b&gt;\nand y</blockquote>', out)
        self.assertIn('<div class="wrap">why *that*?</div>', out)  # his own words as written, not as Markdown
        self.assertEqual(str(web_views._my_text("plain\ntext")), '<div class="wrap">plain\ntext</div>')

    def test_the_operators_fenced_code_shows_as_code_not_as_backticks(self):
        # The PWA showed the operator's own ``` blocks as raw backticks: _my_text printed them verbatim (2026-10-29).
        out = web_views._my_text("Novità:\r\n```py\r\nx = 1 < 2\r\n  y\r\n```\r\nafter *that*")
        self.assertNotIn("```", out)
        self.assertIn('<div class="wrap">Novità:</div>', out)
        self.assertIn('<pre class="code" data-lang="py"><code>x = 1 &lt; 2\n  y</code></pre>', out)
        self.assertIn('<div class="wrap">after *that*</div>', out)      # the rest as written, still not Markdown
        self.assertEqual(out, web_views._my_text("Novità:\n```py\nx = 1 < 2\n  y\n```\nafter *that*"))

    def test_the_operators_fence_renders_as_the_instances_does(self):
        text = "~~~~\n<b>a</b>\n```\nstill code\n~~~~"                # a shorter or other fence does not close it
        self.assertIn(web_views._my_text(text).split("</pre>")[0] + "</pre>", str(web_views.markdown(text)))
        self.assertIn("still code</code></pre>", web_views._my_text("```\nstill code"))   # unclosed: to the end

    def test_a_quoted_fence_stays_code_inside_the_quote(self):
        out = web_views._my_text("> ```\n> a\n> ```\nok")
        self.assertIn('<blockquote class="wrap"><pre class="code"><code>a</code></pre></blockquote>', out)
        self.assertIn('<div class="wrap">ok</div>', out)

    def test_a_list_item_wrapping_onto_the_next_line_stays_one_item(self):
        out = web_views.markdown("- one long item\n  that wraps\n- two")
        self.assertEqual(out.count("<li>"), 2)
        self.assertIn("one long item that wraps", out)


class TranscriptsTest(PagesTest):
    def setUp(self):
        super().setUp()
        self.root = self.inst / "shaft"
        self.episodes = self.root / "memory" / "episodes"
        self.episodes.mkdir(parents=True)
        (self.root / "self").mkdir()
        (self.root / "notes").mkdir()
        self.record = {"kind": "live", "ts": "2026-10-19T09:00:00", "intent": {"goal": "tidy notes"},
                       "finish": {"criterion_met": "yes", "next_action": {"action": "check notes",
                                                                     "revise_if": "notes change"}}}
        self.talks = [{"kind": "talk", "talk_id": "api-1", "via": "api", "role": role, "content": text,
                       "reasoning": "secret plan" if role == "assistant" else "", "ts": ts}
                      for role, text, ts in [("user", "hi <b>", "2026-10-19T10:00:00"),
                                             ("assistant", "hello", "2026-10-19T10:00:05")]]
        self.seed()

    def seed(self, extra=()):
        (self.episodes / "2026-10-19.jsonl").write_text(
            "\n".join(json.dumps(r) for r in [self.record, *self.talks, *extra]) + "\n")

    def test_next_and_done_render(self):
        body = self.has("/i/shaft/transcripts", "<h2>Now</h2>", "<b>Idle</b>", "No timed checks",
                        "Then: check notes", "tidy notes", "Says done, unchecked", '<p class="dim">1 cycle</p>')
        self.assertNotIn("Promised to you", body)
        now = body[body.index("<h2>Now</h2>"):body.index("</section>", body.index("<h2>Now</h2>"))]
        self.assertNotIn("notes change", now)          # revise-if stays out of Now, under Its plans
        self.assertIn("Set by the cycle of", body[body.index('data-key="cycles-plans"'):])
        self.has("/i/shaft/transcripts?ts=" + self.record["ts"], "Revise if", "notes change")

    def test_cycle_feedback_forms_show_the_source_outside_the_poll(self):
        self.record["intent"]["goal"] = 'Check "<notes>" & totals ' + "x" * 200
        self.seed()
        goal = 'Check &quot;&lt;notes&gt;&quot; &amp; totals ' + "x" * 175
        self.has("/i/shaft/transcripts?ts=" + self.record["ts"], 'data-post="/chat/shaft/send"',
                 f'data-cycle-feedback="About your cycle of 2026-10-19 09:00: {goal}"',
                 'name="mid"', 'name="background" data-always="1"')
        path = "/i/shaft/transcripts"
        self.has(path, 'data-post="/chat/shaft/send"', 'data-cycle-feedback="About your plans"')
        self.assertNotIn("data-cycle-feedback", self.get("/fragment/i/shaft/cycles-next"))

    def test_cycles_page_leads_with_now_and_plain_outcomes(self):
        with mock.patch("supervisor.dashboard.live_state",
                        return_value={"state": "in a cycle", "goal": "Sort the notes", "since": "09:00"}):
            body = self.has("/i/shaft/transcripts", "Working on: Sort the notes", "<h2>Done</h2>",
                            "Says done, unchecked")
        self.assertLess(body.index("Working on: Sort the notes"), body.index("<h2>Done</h2>"))
        self.assertNotIn("no (claimed)", body)

    def test_a_markdown_attachment_renders_under_either_extension(self):
        for name in ("report.md", "REPORT.MD", "report.markdown"):
            self.assertIn("<h2>", str(web_views.text_view(name, "# Report")), name)
            self.assertTrue(name.lower().endswith(web_views.TEXT_TYPES), name)
        self.assertNotIn("<h2>", str(web_views.text_view("report.txt", "# Report")))

    def test_cycles_lists_wrap_and_times_are_formatted(self):
        self.record["finish"]["unfinished"] = ["finish the remaining work in full"]
        self.seed()
        (self.root / "notes" / "queue.json").write_text(json.dumps([
            {"id": 1, "task": "queued work", "due_at": "2026-10-18T23:59:59.999999"}]))
        ledger = {"one": {"id": "one", "promise": "promised work", "due": "2026-10-17T23:59:59.999999",
                          "status": "overdue"}}
        with mock.patch("supervisor.commitments.ledger", return_value=ledger):
            body = self.has("/i/shaft/transcripts", '>09:00</a>', "10-18 23:59",
                            '<h2>Promised to you</h2>', '<span class="warn">promised work · due 10-17 23:59</span>',
                            "Its plans · 1 unfinished · 1 task (1 overdue)")
            self.assertEqual(body.count('<ul class="lines wrap">'), 3)
            self.assertNotIn("23:59:59.999999", body)
            self.assertNotIn('since ', body.split("<h2>Now</h2>")[1].split("</section>")[0])
        self.has("/i/shaft/transcripts?ts=" + self.record["ts"],
                 '<h2 class="wrap">tidy notes</h2><p class="dim">10-19 09:00</p>',
                 '<ul class="lines wrap">')

    def test_queue_free_text_and_date_only_due_are_not_sliced_as_timestamps(self):
        (self.root / "notes" / "queue.json").write_text(json.dumps([
            {"id": 1, "task": "review", "due_at": "dopo la revisione"},
            {"id": 2, "task": "date", "due_at": "2026-11-05"},
            {"id": 3, "task": "time", "due_at": "18:06"}]))
        self.has("/fragment/i/shaft/cycles-next", "dopo la revisione", "2026-11-05", "18:06")

    def test_cycles_page_shows_the_projects_in_a_collapsed_section(self):
        (self.root / "memory").mkdir(exist_ok=True)
        (self.root / "memory" / "projects.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
            {"event": "opened", "id": "p1101-0900-1", "at": "2026-11-01T09:00:00", "deadline": "2099-11-04T09:00:00",
             "name": "Monthly report", "success": "Report sent", "budget_calls": None, "budget_usd": None},
            {"event": "opened", "id": "p1101-0900-2", "at": "2026-11-01T09:00:01", "deadline": "2099-11-05T09:00:00",
             "name": "Reconcile March", "success": "Balances match", "budget_calls": None, "budget_usd": None},
            {"event": "closed", "id": "p1101-0900-2", "at": "2026-11-02T17:00:00", "outcome": "done",
             "evidence": "Matched on 2 November"}]))
        body = self.has("/fragment/i/shaft/cycles-next", 'data-key="cycles-plans"><summary>Its plans · 1 project',
                        '<details data-key="cycles-projects"><summary>Projects · 1 open',
                        "Monthly report", "done means: Report sent", "Reconcile March", "Matched on 2 November")
        self.assertLess(body.index("cycles-projects"), body.index("cycles-goals"))

    def test_improvement_read_error_is_visible_instead_of_no_plan(self):
        from supervisor import cycles
        plan = cycles.plan("shaft", {})
        plan["improvement_error"] = "could not read memory/journal.md: denied"
        with mock.patch.object(cycles, "plan", return_value=plan):
            body = self.has("/fragment/i/shaft/cycles-next", "could not read memory/journal.md: denied")
        self.assertNotIn("no improvement plan recorded", body)

    def test_all_malformed_lines_render_the_day_and_skipped_count(self):
        (self.episodes / "2026-10-19.jsonl").write_text("broken\n[]\n")
        self.has("/i/shaft/transcripts", "<h3>Mon 19 Oct</h3>", "2 skipped lines", "0 cycles")

    def test_predictions_render_as_escaped_lines_and_empty_predictions_say_none_recorded(self):
        self.record["intent"]["predictions"] = ["first <b>check</b>", "second check"]
        self.seed()
        self.has("/i/shaft/transcripts?ts=" + self.record["ts"],
                 "<li>first &lt;b&gt;check&lt;/b&gt;</li>", "<li>second check</li>")
        self.record["intent"]["predictions"] = []
        self.seed()
        self.has("/i/shaft/transcripts?ts=" + self.record["ts"], "none recorded")

    def test_failed_judge_does_not_render_an_unknown_verdict_badge(self):
        judge = {"episode_ts": self.record["ts"], "error": "judge failed"}
        with mock.patch.object(panel, "judgments", return_value=[judge]):
            body = self.has("/i/shaft/transcripts?ts=" + self.record["ts"], "judge failed",
                            'class="badge dim">Says done, unchecked</span>')
        judge_section = body.split("<h3>Judge</h3>", 1)[1].split('>Surprises</span>', 1)[0]
        self.assertNotIn('class="badge ', judge_section)
        self.assertNotIn("unknown", judge_section)
        self.assertNotIn("Claim supported", judge_section)

    def test_now_since_time_of_day_is_not_blank_after_timestamp_formatting(self):
        from supervisor import cycles
        plan = cycles.plan("shaft", {"state": "in a cycle", "since": "18:06"})
        plan["check"]["next"] = "12:30"
        plan["improvement"] = {"ts": "2026-10-18T14:20:00", "text": "improve"}
        with mock.patch.object(cycles, "plan", return_value=plan):
            self.has("/fragment/i/shaft/cycles-next",
                     '<p class="dim">since 18:06 · Next check at 12:30</p>', "10-18 14:20")

    def test_done_has_its_own_table_class(self):
        self.record["intent"]["origin"] = "operator"
        self.record["finish"].update(delivered_via="mail", criterion_met="no")
        self.seed()
        self.has("/i/shaft/transcripts", '<table class="cycles-done">', 'data-label="Time"', 'data-label="Goal"',
                 'data-label="Outcome"><span class="badge bad">Says not done</span>',
                 'data-label="Tags">you asked · sent to you',
                 '<p class="dim">1 cycle · 1 you asked · 1 sent to you · 1 fell short</p>')

    def test_the_tab_says_cycles(self):
        self.has("/i/shaft", ">Cycles<")

    def test_a_claim_alone_says_not_judged_on_the_detail(self):
        body = self.has("/i/shaft/transcripts?ts=2026-10-19T09:00:00",
                        "/i/shaft/transcript?id=memory%2Fepisodes%2F2026-10-19.jsonl%3A1")
        top, details = body.split('<details class="panel"><summary>Details</summary>', 1)
        top = top.split("Raw transcript</a></p>", 1)[1]
        self.assertIn('class="badge dim">Says done, unchecked</span>', top)
        self.assertNotIn("claimed yes", top)
        self.assertNotIn("unknown", top)
        for text in ("not judged", "Planned", "Did", "Result", "Left", "unknown", "claimed yes"):
            self.assertIn(text, details)

    def test_no_finish_and_no_later_cycle_say_so(self):
        self.record.pop("finish")
        self.seed()
        self.has("/i/shaft/transcripts", "Did not finish")
        body = self.has("/i/shaft/transcripts?ts=" + self.record["ts"], "Did not finish", "no finish",
                        "no later cycle yet")
        self.assertNotIn("claimed unknown", body)

    def test_the_filters(self):
        self.assertNotIn("tidy notes", self.get("/i/shaft/transcripts?f=yours"))
        self.has("/i/shaft/transcripts?f=conversations", "via api")
        self.has("/i/shaft/transcripts?f=invalid", "tidy notes")

    def test_instance_text_is_escaped(self):
        self.record["intent"]["goal"] = "<script>x</script>"
        self.record["finish"]["what_happened"] = "<script>x</script>"
        self.seed()
        (self.root / "self" / "goals.md").write_text("[x](javascript:alert(1))")
        (self.root / "notes" / "queue.json").write_text(json.dumps([{"id": 1, "task": "<script>x</script>"}]))
        body = self.get("/i/shaft/transcripts") + self.get("/i/shaft/transcripts?ts=2026-10-19T09:00:00")
        self.assertNotIn("<script>x", body)
        self.assertNotIn('href="javascript:', body)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", body)

    def test_no_queue_and_a_broken_queue_say_so(self):
        self.has("/i/shaft/transcripts", "no task queue", "no goals file")
        (self.root / "notes" / "queue.json").write_text("{}")
        self.has("/i/shaft/transcripts", "could not read notes/queue.json: not a list of tasks")

    def test_an_unknown_cycle_is_a_404(self):
        self.get("/i/shaft/transcripts?ts=2026-10-19T08:00:00", 404)

    def test_the_next_fragment_polls(self):
        self.has("/i/shaft/transcripts", 'data-poll="/fragment/i/shaft/cycles-next"')
        self.has("/fragment/i/shaft/cycles-next", "No timed checks", "Then: check notes")
        self.get("/fragment/i/absent/cycles-next", 404)

    def test_the_next_fragment_polls_every_fifteen_seconds(self):
        self.has("/i/shaft/transcripts", 'data-poll="/fragment/i/shaft/cycles-next" data-every="15000"')

    def test_next_panels_have_stable_poll_keys(self):
        for path in ("/i/shaft/transcripts", "/fragment/i/shaft/cycles-next"):
            self.has(path, 'data-key="cycles-plans">', '<details data-key="cycles-goals">',
                     '<details data-key="cycles-improvement">')

    def test_empty_cycles_distinguish_all_from_a_filter(self):
        self.has("/i/shaft/transcripts?f=short", "no cycles match this filter")
        (self.episodes / "2026-10-19.jsonl").unlink()
        self.has("/i/shaft/transcripts", "no cycles yet")

    def test_cycle_notes_render_readable_escaped_lines(self):
        self.record["finish"].update(
            surprises=[{"expected": "quiet", "observed": "found <b>noise</b>", "so_what": "check again"},
                       {"expected": "clear", "observed": "rain", "so_what": "take cover"}],
            doubts=[{"step": 1, "what": "needs <i>checking</i>"}, {"step": 2, "what": "another doubt"}])
        self.record["intent"]["attention"] = [{"source": "inbox", "why": "read <b>this</b>"}]
        self.seed()
        body = self.has("/i/shaft/transcripts?ts=" + self.record["ts"],
                        "quiet", "found &lt;b&gt;noise&lt;/b&gt;", "check again", "rain", "take cover",
                        "<li>step: 1; what: needs &lt;i&gt;checking&lt;/i&gt;</li>",
                        "<li>step: 2; what: another doubt</li>",
                        "inbox", "read &lt;b&gt;this&lt;/b&gt;")
        self.assertNotIn("{'", body)
        self.assertNotIn("{&#x27;", body)
        notes = body.split('>Surprises</span>', 1)[1].split('>Doubts</span>', 1)[0]
        self.assertNotIn("{", notes)
        self.assertNotIn("&quot;observed&quot;", notes)
        self.assertNotIn('"observed"', notes)
        self.assertNotIn("<b>noise</b>", body)

    def test_unexpected_cycle_note_shapes_fall_back_to_text(self):
        self.record["finish"].update(surprises=[7, {"other": "<odd>"}], doubts=False)
        self.record["intent"]["attention"] = "<unexpected>"
        self.seed()
        self.has("/i/shaft/transcripts?ts=" + self.record["ts"], "7", "other", "&lt;odd&gt;", "False",
                 "&lt;unexpected&gt;")

    def test_bad_dates_are_ignored_and_earlier_days_keep_the_filter(self):
        for date in ("bad", "20261019", "2026-02-30"):
            self.has("/i/shaft/transcripts?before=" + date, "tidy notes")
        for day in range(11, 19):
            record = {**self.record, "ts": f"2026-10-{day}T09:00:00"}
            (self.episodes / f"2026-10-{day}.jsonl").write_text(json.dumps(record))
        self.has("/i/shaft/transcripts?f=short", "no cycles match this filter")
        self.record["finish"]["criterion_met"] = "partial"
        for day in range(11, 20):
            record = {**self.record, "ts": f"2026-10-{day}T09:00:00"}
            (self.episodes / f"2026-10-{day}.jsonl").write_text(json.dumps(record))
        self.has("/i/shaft/transcripts?f=short", "Earlier days", "before=2026-10-16", "f=short")
        body = self.get("/i/shaft/transcripts?f=short")
        self.assertIn("<h3>Sat 17 Oct</h3>", body)
        self.assertNotIn("<h3>Fri 16 Oct</h3>", body)
        self.has("/i/shaft/transcripts?f=short&before=2026-10-16", "<h3>Fri 16 Oct</h3>", "<h3>Thu 15 Oct</h3>",
                 "<h3>Wed 14 Oct</h3>", "before=2026-10-13")

    def test_no_finish_sleep_and_reflection(self):
        del self.record["finish"]
        self.seed([{"kind": kind, "ts": ts, "content": "# rest", "ended_by": "answer"}
                   for kind, ts in [("sleep", "2026-10-19T11:00:00"), ("reflect", "2026-10-19T12:00:00")]])
        body = self.has("/i/shaft/transcripts", "Did not finish", ">Sleep</span>", ">Reflection</span>")
        self.assertEqual(body.count('<td data-label="Outcome"></td>'), 2)
        detail = self.has("/i/shaft/transcripts?ts=2026-10-19T11:00:00", "<h2>rest</h2>", "answer", "Tool calls")
        self.assertLess(detail.index("<h2>rest</h2>"), detail.index("<summary>Details</summary>"))

    def test_claim_and_verdict_are_distinct(self):
        judge = {"episode_ts": self.record["ts"], "criterion_met": "partial", "judge": "test model",
                 "reasoning": "The notes were sorted", "first_error": "One note was missed",
                 "second": {"criterion_met": "no", "judge": "second model"}}
        self.record["finish"].update(what_happened="Sorted the notes", delivered_via="mail")
        self.seed()
        with mock.patch.object(panel, "judgments", return_value=[judge]):
            body = self.has("/i/shaft/transcripts", 'class="badge warn">Partly done</span>')
            self.assertNotIn("claimed yes", body)
            body = self.get("/i/shaft/transcripts?ts=" + self.record["ts"])
        top, details = body.split('<details class="panel"><summary>Details</summary>', 1)
        for text in ('class="badge warn">Partly done</span>', "<h2>What happened</h2>", "Sorted the notes",
                     '<h2>Why</h2><p class="wrap">The notes were sorted · First error: One note was missed</p>',
                     "Sent to you via mail", "Then: check notes"):
            self.assertIn(text, top)
        self.assertNotIn("claimed yes", top)
        for text in ("claimed yes", "test model", "Second judge", 'class="badge bad">no</span>', "second model"):
            self.assertIn(text, details)

    def test_reader_errors_and_skipped_lines_are_visible(self):
        with (self.episodes / "2026-10-19.jsonl").open("a") as f:
            f.write("broken\n")
        with mock.patch.object(panel, "judgments", side_effect=OSError("judge unavailable")):
            self.has("/i/shaft/transcripts", "judge unavailable", "1 skipped lines")
            self.has("/i/shaft/transcripts?ts=" + self.record["ts"], "judge unavailable")

    def test_a_conversation_hides_its_thinking_until_asked(self):
        url = "/i/shaft/transcript?id=talk%3Aapi-1"
        body = self.has(url, "hello", "hi &lt;b&gt;", "show thinking")
        self.assertNotIn("secret plan", body)
        self.has(url + "&thinking=1", "(thinking) secret plan", "hide thinking")


class MessagesTest(PagesTest):
    def setUp(self):
        super().setUp()
        self.inbox = self.sup / "operator-inbox" / "attachments" / "m1"
        self.inbox.mkdir(parents=True)
        (self.inbox / "notes.md").write_text("# prep\n<script>x</script>")
        (self.inbox / "photo.png").write_bytes(PNG)
        (self.inbox / "evil.svg").write_text('<svg onload="alert(1)"/>')
        (self.inbox / "fake.png").write_text("<html><script>alert(1)</script></html>")
        os.symlink("/etc/hosts", self.inbox / "link.txt")
        atts = [{"name": n, "path": f".supervisor/operator-inbox/attachments/m1/{n}", "bytes": 10}
                for n in ("notes.md", "photo.png", "evil.svg", "fake.png", "link.txt")]
        atts += [{"name": "up.txt", "path": ".supervisor/operator-inbox/attachments/../../.env", "bytes": 1},
                 {"name": "abs.txt", "path": "/etc/hosts", "bytes": 1},
                 {"name": "other.txt", "path": ".supervisor/web/devices.json", "bytes": 1}]
        self.ms = [{"ts": "2026-10-19T08:41:25", "from": "tundra", "to": "operator", "kind": "note", "read": True,
                    "file": "m1.md", "text": "prep for tomorrow\nsecond line", "attachments": atts},
                   {"ts": "2026-10-19T09:00:00", "from": "wisp", "to": "shaft", "kind": "question", "read": False,
                    "file": "m2.md", "text": "are you <there>?"}]
        for p in (mock.patch.object(messages, "history", return_value=self.ms),
                  mock.patch("supervisor.core.PROJECT", self.sup.parent)):
            p.start()
            self.addCleanup(p.stop)

    def test_the_list_newest_first_with_a_filter(self):
        body = self.has("/messages", "tundra → operator", "wisp → shaft", "prep for tomorrow", "are you &lt;there&gt;?",
                        "📎8")
        self.assertLess(body.index("wisp → shaft"), body.index("tundra → operator"))
        only = self.get("/messages?who=tundra")
        self.assertNotIn("wisp → shaft", only)

    def test_a_message_in_full_with_its_attachments(self):
        body = self.has("/messages/m1.md", "second line", "photo.png", '<img class="attachment" src="/files/m1.md/1"',
                        "<h2>prep</h2>", "&lt;script&gt;x&lt;/script&gt;")     # a .md attachment reads as Markdown
        self.assertNotIn("<script>x", body)
        self.assertNotIn("# prep", body)

    def sent_by_wisp(self):
        """m3: wisp's message to the operator with a Markdown file, an image, non-UTF-8 text, a link and a big file."""
        (self.inbox / "latin.txt").write_bytes("caff\xe8".encode("latin-1"))
        (self.inbox / "big.txt").write_text("x" * 300)
        atts = [{"name": n, "path": f".supervisor/operator-inbox/attachments/m1/{n}", "bytes": 10}
                for n in ("notes.md", "photo.png", "latin.txt", "link.txt", "big.txt")]
        self.ms.append({"ts": "2026-10-19T10:00:00", "from": "wisp", "to": "operator", "kind": "note", "read": True,
                        "file": "m3.md", "text": "the plan", "attachments": atts})

    def test_a_text_attachment_previews_read_only_in_the_documents_panel(self):
        """Reverting the preview leaves ?att= ignored: the panel lists documents and the file only downloads."""
        self.sent_by_wisp()
        body = self.has("/fragment/docs/wisp?att=m3.md%2F0", "sent by wisp", "📎 notes.md", "<h2>prep</h2>",
                        "&lt;script&gt;x&lt;/script&gt;", 'href="/files/m3.md/0" title="Download" aria-label="Download"><svg', "data-back-docs",
                        "data-fullscreen-doc")
        for absent in ("<script>x", "data-edit-doc", "docdelete", "data-comment-doc", "New document"):
            self.assertNotIn(absent, body)          # the message's file, not a document: nothing edits or deletes it

    def test_an_attachment_preview_says_why_it_shows_no_text(self):
        """A preview that silently showed an empty panel, or another instance's file, would be a bug."""
        self.sent_by_wisp()
        self.has("/fragment/docs/wisp?att=m3.md%2F1", "photo.png is not a text file", 'href="/files/m3.md/1"')
        self.has("/fragment/docs/wisp?att=m3.md%2F2", "latin.txt is not UTF-8 text", 'href="/files/m3.md/2"')
        self.has("/fragment/docs/wisp?att=m3.md%2F3", "link.txt is not there (any more).")
        with mock.patch.object(web, "TEXT_MAX", 100):
            self.has("/fragment/docs/wisp?att=m3.md%2F4", "big.txt is too big to show here", 'href="/files/m3.md/4"')
        for att in ("m3.md%2F9", "m1.md%2F0", "m2.md%2F0", "nope.md%2F0", "m3.md%2Fx", "m3.md"):
            body = self.has(f"/fragment/docs/wisp?att={att}", "wisp sent you no such attachment.")
            self.assertNotIn("prep", body, att)     # m1 is tundra's message: never shown in wisp's panel

    def test_a_text_attachment_in_the_chat_opens_in_the_panel_and_still_downloads(self):
        self.sent_by_wisp()
        card = str(web_views._sent_cards("wisp", [self.ms[-1]])[0])
        self.assertIn('<a href="/files/m3.md/0" target="_blank" data-open-att="m3.md/0">📎 notes.md</a>', card)
        self.assertIn('<a href="/files/m3.md/2" target="_blank" data-open-att="m3.md/2">📎 latin.txt</a>', card)
        self.assertNotIn('data-open-att="m3.md/1"', card)   # an image keeps its thumbnail
        page = str(web_views.chat_page("wisp", None, [self.ms[-1]], [], {}, ["wisp"], "csrf", att="m3.md/0",
                                       panel=web_views.attachment_panel("wisp", "notes.md", "/files/m3.md/0", "# hi")))
        self.assertIn('data-poll="/fragment/docs/wisp?att=m3.md%2F0"', page)
        self.assertIn("<h2>hi</h2>", page)

    def test_a_long_message_shows_whole_in_the_chat_as_markdown(self):
        """The chat card cut a message at 600 characters with no mark (83% of the messages to the operator, 2026-10-23:
        "You got cut out"), and showed its Markdown as raw asterisks."""
        tail = "Whenever you want, I'll review the recap and move its Status."
        text = "Done — **created** the skill.\n\n" + "x " * 400 + tail
        card = str(web_views._sent_cards("tundra", [{**self.ms[0], "text": text}])[0])
        shown = card.split('<div class="who">', 1)[1]           # what is on screen, not the data-raw copy for Copy/Reply
        self.assertIn(tail.replace("'", "&#x27;"), shown)
        self.assertIn("<b>created</b>", shown)

    def test_an_image_is_served_inline_by_its_bytes(self):
        r = self.req("/files/m1.md/1", cookie=self.cookie)
        self.assertEqual((r.status, r.headers["Content-Type"]), (200, "image/png"))
        self.assertTrue(r.headers["Content-Disposition"].startswith("inline"))

    def test_anything_else_is_a_download_whatever_its_name_says(self):
        for k in (0, 2, 3):                       # notes.md, evil.svg, fake.png (HTML named .png)
            r = self.req(f"/files/m1.md/{k}", cookie=self.cookie)
            self.assertEqual(r.status, 200, k)
            self.assertEqual(r.headers["Content-Type"], "application/octet-stream", k)
            self.assertTrue(r.headers["Content-Disposition"].startswith("attachment"), k)
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_links_and_paths_outside_the_attachment_folders_are_refused(self):
        for k in (4, 5, 6, 7):                    # a symlink, .., an absolute path, another .supervisor file
            self.assertEqual(self.req(f"/files/m1.md/{k}", cookie=self.cookie).status, 404, k)

    def test_an_absolute_path_inside_the_attachment_folders_is_served_and_any_other_is_not(self):
        """store_attachments records an absolute path when the folder is not under the project (live, 2026-10-19)."""
        a = {"name": "photo.png", "path": str(self.inbox / "photo.png"), "bytes": 40}
        self.assertEqual(web.attachment_path(a), (self.inbox / "photo.png").resolve())
        self.assertIsNone(web.attachment_path({"name": "h", "path": "/etc/hosts"}))
        self.assertIsNone(web.attachment_path({"name": "l", "path": str(self.inbox / "link.txt")}))

    def test_only_a_file_a_message_names_is_served(self):
        self.assertEqual(self.req("/files/m1.md/99", cookie=self.cookie).status, 404)
        self.assertEqual(self.req("/files/nope.md/0", cookie=self.cookie).status, 404)
        self.assertEqual(self.req("/files/m2.md/0", cookie=self.cookie).status, 404)

    def test_files_need_a_paired_browser(self):
        self.assertEqual(self.req("/files/m1.md/1").status, 403)


class ActivityTest(PagesTest):
    def test_plugins_jobs_and_connections(self):
        plug = self.inst / "shaft" / "plugins" / "weather"
        plug.mkdir(parents=True)
        (plug / "plugin.json").write_text(json.dumps({"name": "weather", "description": "the <b>forecast</b>",
                                                     "schedule": {"every_minutes": 60}}))
        with mock.patch("supervisor.jobs.describe", return_value="shaft: jobs on\n  weather: every 60 min"), \
                mock.patch("supervisor.mind.describe", return_value="12 commits, last 1 hour ago"), \
                mock.patch("supervisor.egress.log_path", return_value=self.sup / "egress.jsonl"):
            (self.sup / "egress.jsonl").write_text(json.dumps({"ts": "2026-10-19T10:00:00", "host": "pypi.org",
                                                               "port": 443, "up": 10, "down": 20}) + "\n")
            self.has("/i/shaft/activity", "weather", "the &lt;b&gt;forecast&lt;/b&gt;", "every 60 min",
                     "pypi.org:443", "12 commits")


class NavTest(PagesTest):
    def test_issue_66_reload_in_every_page_nav(self):
        """Reverting #66 removes cache recovery from page navigation."""
        with mock.patch.object(panel, "transcripts", return_value=[]):
            for path in ("/overview", "/messages", "/trials", "/costs", "/services", "/settings",
                         "/i/shaft", "/i/shaft/chat", "/i/shaft/judge", "/i/shaft/changes",
                         "/i/shaft/journal", "/i/shaft/transcripts", "/i/shaft/benchmarks"):
                # not /activity: it reads live jobs, mind and egress data (ActivityTest mocks them); same nav anyway
                body = self.get(path)
                nav = body.split("<nav>", 1)[1].split("</nav>", 1)[0]
                self.assertIn("data-hard-reload", nav, path)
                self.assertIn("Reload / update</button>", nav, path)

    def test_issue_66_reload_in_chat_menu(self):
        """Reverting #66 removes cache recovery from the phone chat menu, including archived chats."""
        for read_only in (False, True):
            header = web_views.chat_header("shaft", {}, None, [], read_only=read_only)
            menu = header.split('data-key="chat-menu"', 1)[1]
            self.assertIn("data-hard-reload", menu)
            self.assertIn("Reload / update</button>", menu)

    def test_every_page_links_every_other(self):
        body = self.get("/i/shaft")
        for href in ("/i/shaft/judge", "/i/shaft/changes", "/i/shaft/journal", "/i/shaft/activity",
                     "/i/shaft/transcripts", "/i/shaft/benchmarks", "/trials", "/messages", "/costs", "/services",
                     "/overview", "/settings", 'href="/i/wisp/chat"'):
            self.assertIn(href, body)

    def test_the_summary_refreshes_its_live_part(self):
        with mock.patch.object(web, "overview", return_value=snap(name="shaft", state="in a cycle", since="12:00")):
            self.has("/i/shaft", 'data-poll="/fragment/i/shaft/live"')
            self.has("/fragment/i/shaft/live", "in a cycle since 12:00")


class NoMarkupShownAsTextTest(PagesTest):
    """The class of bug: markup escaped twice shows as text (the instance page showed its journal as raw <ul><li>, M2
    2026-10-19). No page may contain escaped tags of its own making."""
    OWN = ("&lt;ul", "&lt;li", "&lt;span", "&lt;div", "&lt;a href", "&lt;table", "&lt;section", "&lt;form", "&lt;p")

    def test_no_page_shows_its_own_markup_escaped(self):
        with mock.patch.object(panel, "transcripts", return_value=[]):
            for path in ("/overview", "/fragment/overview", "/fragment/rail", "/i/shaft", "/i/shaft/chat", "/i/shaft/judge", "/i/shaft/changes",
                         "/i/shaft/benchmarks", "/i/shaft/transcripts", "/i/shaft/journal", "/trials", "/costs",
                         "/services", "/fragment/services", "/fragment/services/log?log=model",
                         "/fragment/trials", "/messages"):
                body = self.get(path)
                for tag in self.OWN:
                    self.assertNotIn(tag, body, f"{path} shows {tag}")

    def test_the_summary_lists_its_journal_headings(self):
        body = self.get("/i/shaft")
        self.assertIn('<li><span class="clip">2026-10-13 17:32 — Conversation with the operator</span></li>', body)

    def test_adding_to_html_escapes_the_text_side_only(self):
        from supervisor.web_pages import Html
        self.assertEqual(Html("<b>") + "<i>", "<b>&lt;i&gt;")
        self.assertEqual("<i>" + Html("<b>"), "&lt;i&gt;<b>")
        self.assertIsInstance("x" + Html("<b>"), Html)
        self.assertEqual(Html("<b>") + Html("<i>"), "<b><i>")


class AfterHandlersTest(TestCase):
    def test_every_after_a_page_asks_for_has_a_handler(self):
        """Merge of #17 with the kill/delete work, 2026-10-20: #17 removed web.js's data-after="reload" handler while
        Unpair this browser still asked for it, so unpairing left the old page up. Every value a page emits — a
        literal data-after="…" or a button(…, after="…") — must have its handler in web.js."""
        import re
        here = Path(web_pages.__file__).parent
        source = "\n".join(p.read_text() for p in here.glob("*.py"))
        asked = set(re.findall(r'data-after="([a-z-]+)"', source)) | set(re.findall(r'\bafter="([a-z-]+)"', source))
        js = (here / "web_static" / "web.js").read_text()
        handled = set(re.findall(r'dataset\.after === "([a-z-]+)"', js))
        self.assertTrue({"reload", "home", "doc-saved"} <= asked, asked)        # the scan sees what pages emit
        self.assertEqual(asked - handled, set())


class StaticVersionTest(TestCase):
    def test_a_changed_static_file_gets_a_new_url(self):
        """It was a constant bumped by hand: web.js changed without the bump and browsers kept the old script."""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "web.js").write_text("one")
            before = web_pages._static_version(Path(d))
            (Path(d) / "web.js").write_text("two")
            self.assertNotEqual(before, web_pages._static_version(Path(d)))
        self.assertEqual(web_pages.STATIC_VERSION, web_pages._static_version())


class StylesTest(TestCase):
    def test_issue_71_the_chat_takes_the_room_of_a_closed_drawer(self):
        """#71: .chatpage and .chathead were capped at 72rem exactly when the documents were closed, so on 2560 px
        closing the drawer narrowed the chat (1141 -> 1080 px) and left 1214 px empty. Messages keep their own cap."""
        import re
        css = (Path(web_pages.__file__).parent / "web_static" / "web.css").read_text()
        for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
            if ".chatpage" in selectors or ".chathead {" in selectors + " {":
                if "hidedocs > .chatpage" in selectors or selectors.strip() == ".chathead":
                    self.assertNotIn("max-width", body, selectors.strip())
        self.assertRegex(css, r"\.turn \{[^}]*max-width: 52rem")

    def test_issue_69_touch_rules_keep_the_sidebar_rail_a_list(self):
        """#69, iPad: a (pointer: coarse) rule gave nav a.inst and the Manage links display: inline-flex, meant for the
        phone's chip bar. On a touch iPad the rail is a sidebar list: each chat's name and last line ran into one row
        and Manage ran sideways. Touch may size them (44 px), never change their display, outside the phone layout."""
        import re
        css = (Path(web_pages.__file__).parent / "web_static" / "web.css").read_text()
        for block in re.findall(r"@media \(pointer: coarse\) \{(.*?)\n\}", css, re.S):
            for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", block):
                rail = [x.strip() for x in selectors.split(",") if x.strip() in ("nav a.inst", ".rail details.manage > a")]
                self.assertFalse(rail and "display" in body, f"touch rule sets display on {rail}: {body.strip()}")
        ipad = re.search(r"@media \(pointer: coarse\) and \(min-width: 721px\) and \(min-height: 521px\) \{(.*?)\n\}",
                         css, re.S)
        self.assertRegex(ipad.group(1), r"\.rail details\.manage > a \{[^}]*display: flex")

    def test_issue_61_nav_version_wraps_at_phone_width(self):
        """#61: reverting removes the small footer style and lets long version labels overflow the phone sheet."""
        css = (Path(web_pages.__file__).parent / "web_static" / "web.css").read_text()
        self.assertRegex(css, r"nav \.nav-version \{[^}]*font-size: \.8rem;[^}]*overflow-wrap: anywhere;[^}]*order: 4;")
        self.assertRegex(css, r"nav \.nav-version a \{[^}]*display: block;")
        self.assertRegex(css, r"body\.navopen \.shell > nav \{[^}]*overflow-y: auto;")   # every page's sheet now

    def test_what_the_page_hides_stays_hidden(self):
        """Found live: form.docedit { display: grid } showed the document editor the page had hidden."""
        css = (Path(web_pages.__file__).parent / "web_static" / "web.css").read_text()
        self.assertIn("[hidden] { display: none !important; }", css)

    def test_at_phone_width_the_documents_never_force_two_columns(self):
        """Codex review: 📄 Documents with no documents yet (.showdocs) kept two columns wider than a phone."""
        css = (Path(web_pages.__file__).parent / "web_static" / "web.css").read_text()
        phone = css[css.index("@media (max-width: 720px)"):]
        # on a phone the chat is one column (a flex column), and the documents a sheet over it
        self.assertRegex(phone, r"\.chatgrid \{ display: flex; flex-direction: column;")
        self.assertRegex(phone, r"\.chatgrid\.showdocs > aside\.docs \{ display: block; position: fixed; "
                                r"inset: var\(--vvtop, 0px\) 0 var\(--vvbottom, 0px\);")
