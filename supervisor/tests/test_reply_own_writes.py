"""A reply's document and artifact cards are what its own tool calls wrote.

Bug 2026-12-21: replies in different threads of one instance run at the same time, and a reply's cards were every
change between its start and its end. An answer that only made a promise showed a document and an artifact as
changed, which a reply in another thread had just rebuilt. The agent now looks at notes/docs/ and notes/artifacts/
around each of its calls (template writes.py) and says what each wrote; the API passes that to the web chat.
"""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor.tests.test_autonomy_gaps_template import InstanceFixture   # first: it puts template/ on the path
from shaft import talk, writes
from shaft.llm import Reply
from shaft.tools import Toolbox
from supervisor import api, web_chat
from supervisor.tests import test_api


class FingerprintTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "notes" / "docs").mkdir(parents=True)
        (self.root / "notes" / "artifacts").mkdir(parents=True)

    def put(self, rel, text):
        p = self.root / "notes" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def test_moved_names_created_changed_and_removed_documents_and_artifacts(self):
        self.put("docs/keep.md", "same")
        self.put("docs/edit.md", "v1")
        self.put("docs/gone.md", "bye")
        self.put("artifacts/board/index.html", "v1")
        self.put("artifacts/still/index.html", "same")
        before = writes.fingerprint(self.root)
        self.put("docs/edit.md", "version two")
        self.put("docs/sub/new.md", "hello")
        (self.root / "notes" / "docs" / "gone.md").unlink()
        self.put("docs/notes.txt", "not a document")
        self.put("artifacts/board/index.html", "version two")
        self.put("artifacts/fresh/index.html", "new")
        self.assertEqual(writes.moved(before, writes.fingerprint(self.root)),
                         {"docs": ["edit.md", "gone.md", "sub/new.md"], "docs_created": ["sub/new.md"],
                          "artifacts": ["board", "fresh"], "artifacts_created": ["fresh"]})

    def test_a_symbolic_link_is_neither_followed_nor_listed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("x")
        (self.root / "notes" / "docs" / "link").symlink_to(outside)
        (self.root / "notes" / "artifacts").rmdir()
        (self.root / "notes" / "artifacts").symlink_to(outside)
        self.assertEqual(writes.fingerprint(self.root), {})

    def test_created_is_the_reply_s_and_a_read_only_call_is_never_credited(self):
        w = writes.Watch(self.root)
        w.start("write_file")
        self.put("docs/plan.md", "v1")
        self.assertEqual(w.end()["docs_created"], ["plan.md"])
        w.start("write_file")
        self.put("docs/plan.md", "version two")
        self.assertEqual(w.end()["docs_created"], ["plan.md"])      # still created by this reply
        w.start("web_search")
        self.put("docs/other.md", "another thread wrote this meanwhile")
        self.assertEqual(w.end(), writes.NOTHING)

    def test_a_watch_that_could_not_look_says_so(self):
        w = writes.Watch(self.root)
        with mock.patch.object(writes, "fingerprint", side_effect=OSError("gone")):
            w.start()
        self.assertIsNone(w.end())
        w.start()
        self.put("docs/plan.md", "x")
        self.assertEqual(w.end()["docs"], ["plan.md"])


def call(name, args, cid="1"):
    return {"id": cid, "name": name, "arguments": json.dumps(args)}


class AgentEventsTest(InstanceFixture, unittest.TestCase):
    def events(self, replies, view_out):
        client = mock.Mock()
        client.stream.side_effect = replies
        box = Toolbox(self.root)
        talk._respond(client, self.cfg, box, [{"role": "user", "content": "Write the plan."}],
                      talk.JsonView(out=view_out))
        return [json.loads(line) for line in view_out.getvalue().splitlines()]

    def test_each_call_says_what_it_wrote_and_the_reply_says_it_does(self):
        out = io.StringIO()
        evs = self.events([Reply("", tool_calls=[call("write_file", {"path": "notes/docs/plan.md", "content": "x"},
                                                      "1"),
                                                 call("read_file", {"path": "notes/docs/plan.md"}, "2")]),
                           Reply("Done.")], out)
        self.assertEqual([e["type"] for e in evs if e["type"] in ("writes_tracked",)], ["writes_tracked"])
        ends = [e for e in evs if e["type"] == "tool_end"]
        self.assertEqual([e["name"] for e in ends], ["write_file", "read_file"])
        self.assertEqual(ends[0]["wrote"]["docs"], ["plan.md"])
        self.assertEqual(ends[0]["wrote"]["docs_created"], ["plan.md"])
        self.assertEqual(ends[1]["wrote"], writes.NOTHING)


class ApiForwardTest(unittest.TestCase):
    EVENTS = [{"type": "writes_tracked"}, {"type": "status", "phase": "waiting for the model"},
              {"type": "tool_start", "name": "write_file", "args": "{}"},
              {"type": "tool_end", "name": "write_file", "ok": True, "brief": "ok",
               "wrote": {"docs": ["plan.md"], "docs_created": [], "artifacts": [], "artifacts_created": []}},
              {"type": "content", "text": "Done."}, {"type": "turn_end", "steps": 2, "ended_by": "answer"}]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for target, name, value in ((api, "TALKS", root / "talks.json"), (api, "log", mock.Mock()),
                                    (api, "busy_with", mock.Mock(return_value=None)),
                                    (api, "Reply", mock.Mock(return_value=mock.MagicMock(f=None))),
                                    (test_api, "EVENTS", self.EVENTS), ("supervisor.core", "SUP_DIR", root)):
            p = (mock.patch(f"{target}.{name}", value) if isinstance(target, str)
                 else mock.patch.object(target, name, value))
            p.start()
            self.addCleanup(p.stop)

    def stream(self, channel):
        handler = api.Handler.__new__(api.Handler)
        handler.conversations, handler.live, handler.reply_queue = api.Conversations(), mock.Mock(), api.ReplyQueue()
        handler.headers, handler.wfile = {}, io.BytesIO()
        handler.send_response = handler.send_header = handler.end_headers = mock.Mock()
        handler._client_gone = lambda: False

        def run(*args, driver, **kwargs):
            driver(test_api.FakeProc())
            return 0
        with mock.patch.object(api, "run_agent", side_effect=run):
            handler._chat("example", [{"role": "user", "content": "hello"}], True, "test", "web-a", channel=channel)
        return [json.loads(line[6:]).get("shaft_event") for line in handler.wfile.getvalue().decode().splitlines()
                if line.startswith("data: {")]

    def test_the_web_chat_hears_what_each_call_wrote(self):
        got = [e for e in self.stream("web") if e and e["type"] in ("writes_tracked", "wrote")]
        self.assertEqual(got, [{"type": "writes_tracked"},
                               {"type": "wrote", "wrote": {"docs": ["plan.md"], "docs_created": [], "artifacts": [],
                                                           "artifacts_created": []}}])

    def test_another_client_s_typed_stream_is_as_before(self):
        self.assertEqual([e for e in self.stream("api") if e], [])


class ReplyCardsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target, name, value in ((web_chat, "SUP_DIR", self.root), ("supervisor.core", "SUP_DIR", self.root),
                                    ("supervisor.feedback", "by_target", mock.Mock(return_value={})),
                                    (web_chat, "log", mock.Mock()), ("supervisor.webpush", "notify", mock.Mock()),
                                    ("supervisor.doc_comments", "parse_answer",
                                     mock.Mock(return_value={"answered": [], "opened": []}))):
            p = (mock.patch(f"{target}.{name}", value) if isinstance(target, str)
                 else mock.patch.object(target, name, value))
            p.start()
            self.addCleanup(p.stop)

    def finish(self, events, docs_now, arts_made, listing=(), stopped=False):
        c = dict(id="web-this", instance="wisp", login="operator@example.com", title="Thread", created="2026-01-01",
                 state="replying", turns=[{"role": "user", "content": "look into it", "ts": "2026-12-21T17:52:00"}],
                 talks=[], reply={"waiting": None, "interjections": 0, "docs_before": {}})
        web_chat.save(c)
        relay = web_chat.Relay(c["id"])
        relay.stopped = stopped
        for se in events:
            relay.note_writes(se)
        with mock.patch.object(web_chat, "_docs_now", return_value=docs_now), \
                mock.patch.object(web_chat, "_artifacts_made", return_value=arts_made), \
                mock.patch("supervisor.artifacts.listing", return_value=list(listing)):
            web_chat._finish(relay, "On it.", [], None, 0)
        return web_chat.load(c["id"])["turns"][-1]

    def wrote(self, docs=(), created=(), arts=(), arts_created=()):
        return {"type": "wrote", "wrote": {"docs": list(docs), "docs_created": list(created),
                                           "artifacts": list(arts), "artifacts_created": list(arts_created)}}

    def test_another_thread_s_writes_are_not_this_reply_s_cards(self):
        """The 2026-12-21 case: a document and an artifact rebuilt in another thread while this reply ran."""
        turn = self.finish([{"type": "writes_tracked"}, self.wrote()], {"list.md": "rebuilt"},
                           [{"slug": "shelf", "title": "Shelf", "created": False}],
                           [{"slug": "shelf", "title": "Shelf", "mtime": 2}])
        self.assertNotIn("docs", turn)
        self.assertNotIn("artifacts", turn)

    def test_a_reply_without_calls_has_no_cards_whatever_changed(self):
        turn = self.finish([{"type": "writes_tracked"}], {"list.md": "rebuilt"},
                           [{"slug": "shelf", "title": "Shelf", "created": False}])
        self.assertNotIn("docs", turn)
        self.assertNotIn("artifacts", turn)

    def test_its_own_writes_get_cards_beside_another_thread_s(self):
        turn = self.finish([{"type": "writes_tracked"},
                            self.wrote(["plan.md", "gone.md"], ["plan.md"], ["board"], ["board"]),
                            self.wrote(["notes.md"])],
                           {"list.md": "rebuilt", "plan.md": "new", "notes.md": "edited"},
                           [{"slug": "shelf", "title": "Shelf", "created": False}],
                           [{"slug": "shelf", "title": "Shelf", "mtime": 3},
                            {"slug": "board", "title": "Board", "mtime": 2}])
        self.assertEqual(turn["docs"], [{"path": "notes.md", "created": False}, {"path": "plan.md", "created": True}])
        self.assertEqual(turn["artifacts"], [{"slug": "board", "title": "Board", "created": True}])

    def test_a_stopped_reply_shows_every_change_as_before(self):
        """Stopped mid-call, it never heard what that call wrote: no card may go missing."""
        turn = self.finish([{"type": "writes_tracked"}], {"plan.md": "x"}, [], stopped=True)
        self.assertEqual(turn["docs"], [{"path": "plan.md", "created": True}])

    def test_an_older_agent_or_a_call_it_could_not_see_shows_every_change_as_before(self):
        for events in ([], [{"type": "writes_tracked"}, {"type": "wrote", "wrote": None}],
                       [{"type": "writes_tracked"}, {"type": "wrote", "wrote": {"docs": 1}}]):
            with self.subTest(events=events):
                turn = self.finish(events, {"plan.md": "x"}, [{"slug": "board", "title": "B", "created": True}])
                self.assertEqual(turn["docs"], [{"path": "plan.md", "created": True}])
                self.assertEqual([a["slug"] for a in turn["artifacts"]], ["board"])


if __name__ == "__main__":
    unittest.main()
