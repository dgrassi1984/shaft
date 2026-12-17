"""The operator's reMarkable (supervisor/remarkable.py, remarkable_worker.py, the broker's remarkable_* tools, the CLI,
the app API and Access). The client and the cloud are never reached: subprocess and the module's calls are faked."""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import threading
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import actions, app_api, broker, core, remarkable, setup, web_config
from supervisor.__main__ import main
from supervisor.tests import test_app_api
from supervisor.tests.test_web_local import LocalTest

INSTANCE = "wisp"
NODES = [
    {"id": "", "name": "", "type": "CollectionType", "parent": ""},
    {"id": "f1", "name": "Work", "type": "CollectionType", "parent": ""},
    {"id": "d1", "name": "Contract", "type": "DocumentType", "parent": "", "modifiedClient": "2026-12-17T09:00:00Z"},
    {"id": "d2", "name": "Contract notes", "type": "DocumentType", "parent": "f1",
     "modifiedClient": "2026-12-17T10:00:00Z"},
    {"id": "d3", "name": "Old", "type": "DocumentType", "parent": "trash", "modifiedClient": "2026-12-18T00:00:00Z"},
]


def _load_worker():
    spec = importlib.util.spec_from_file_location("remarkable_worker", remarkable.WORKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ModuleTest(test_app_api.AppTest):
    def pair_files(self):
        (remarkable.home() / "bin").mkdir(parents=True, exist_ok=True)
        remarkable.rmapi().write_text("#!/bin/sh\n")
        remarkable.rmapi().chmod(0o755)
        remarkable.python().parent.mkdir(parents=True, exist_ok=True)
        remarkable.python().write_text("")
        remarkable.config().write_text("devicetoken: abc\nusertoken: def\n")

    def test_status_reads_the_install_and_the_pairing(self):
        self.assertEqual(remarkable.status()["paired"], False)
        self.assertEqual(remarkable.status()["problem"], remarkable.NOT_SET_UP)
        self.pair_files()
        st = remarkable.status()
        self.assertTrue(st["installed"] and st["paired"])
        self.assertIsNone(st["problem"])
        remarkable.config().write_text("devicetoken: \nusertoken: \n")   # the client's empty file: not paired
        self.assertFalse(remarkable.paired())

    def test_pair_refuses_a_malformed_code_before_any_call(self):
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(remarkable, "setup") as made:
            for bad in ("", "abc", "abcdefghi", "abcd efg", "ABCD-EFG", "12345678"):
                with self.subTest(bad=bad), self.assertRaises(remarkable.RemarkableError):
                    remarkable.pair(bad)
        run.assert_not_called()
        made.assert_not_called()

    def test_pair_gives_the_code_on_stdin_and_forgets_a_refused_one(self):
        seen = []
        remarkable.home().mkdir(parents=True)

        def fake_run(args, **kw):
            seen.append((args, kw))
            if kw.get("input") == "goodcode\n":
                remarkable.config().write_text("devicetoken: abc\nusertoken: def\n")
                return subprocess.CompletedProcess(args, 0, "[d] Work\n", "")
            remarkable.config().write_text("devicetoken: \n")
            return subprocess.CompletedProcess(args, 1, "", "ERROR: 2026/12/17 09:58:50 auth.go:92: failed to create "
                                                           "a new device token Enter one-time code (go to "
                                                           "https://my.remarkable.com/device/browser/connect):")
        with mock.patch.object(remarkable, "setup", return_value=[]), \
                mock.patch.object(subprocess, "run", side_effect=fake_run):
            with self.assertRaises(remarkable.RemarkableError) as refused:
                remarkable.pair("badcodes")
            self.assertFalse(remarkable.config().exists())
            self.assertIn("failed to create a new device token", str(refused.exception))
            self.assertNotIn("Enter one-time code", str(refused.exception))
            self.assertEqual(remarkable.pair(" GoodCode "), ["paired with the reMarkable cloud"])
        args, kw = seen[-1]
        self.assertNotIn("goodcode", " ".join(args))    # never on a command line
        self.assertEqual(kw["env"]["RMAPI_CONFIG"], str(remarkable.config()))
        self.assertNotIn("OPENROUTER_API_KEY", kw["env"])
        self.assertEqual(remarkable.config().stat().st_mode & 0o777, 0o600)

    def test_a_refused_code_keeps_a_working_pairing(self):
        self.pair_files()
        kept = remarkable.config().read_bytes()

        def refuse(args, **kw):
            remarkable.config().write_text("devicetoken: \n")
            return subprocess.CompletedProcess(args, 1, "", "failed to create a new device token")
        with mock.patch.object(remarkable, "setup", return_value=[]), \
                mock.patch.object(subprocess, "run", side_effect=refuse):
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.pair("expiredc")
        self.assertEqual(remarkable.config().read_bytes(), kept)
        self.assertTrue(remarkable.paired())

    def test_a_client_that_cannot_start_keeps_the_pairing(self):
        self.pair_files()
        kept = remarkable.config().read_bytes()
        with mock.patch.object(remarkable, "setup", return_value=[]), \
                mock.patch.object(subprocess, "run", side_effect=OSError("exec format error")):
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.pair("newcodes")
        self.assertEqual(remarkable.config().read_bytes(), kept)

    def test_an_answer_that_is_not_a_list_is_an_error_not_an_empty_tablet(self):
        self.pair_files()
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, '{"error": 1}', "")):
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.documents()

    def test_calls_are_non_interactive_and_unpaired_refuses_before_any_call(self):
        with mock.patch.object(subprocess, "run") as run:
            with self.assertRaises(remarkable.RemarkableError) as e:
                remarkable.documents()
            self.assertIn("not set up", str(e.exception))
            run.assert_not_called()
        self.pair_files()
        with mock.patch.object(subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, json.dumps(NODES), "")) as run:
            docs = remarkable.documents()
        self.assertEqual(run.call_args.args[0][1:], ["-ni", "-json", "find", "/"])
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual([d["id"] for d in docs], ["d2", "d1"])           # newest first, trash left out
        self.assertEqual(docs[0]["folder"], "Work")

    def test_find_by_id_name_or_one_match(self):
        with mock.patch.object(remarkable, "_nodes", return_value=NODES):
            self.assertEqual(remarkable.find("d1")["name"], "Contract")
            self.assertEqual(remarkable.find("Contract")["id"], "d1")      # exact name first
            self.assertEqual(remarkable.find("notes")["id"], "d2")
            with self.assertRaises(remarkable.RemarkableError) as many:
                remarkable.find("contr")
            self.assertIn("2 documents match", str(many.exception))
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.find("nowhere")

    def test_send_never_replaces_a_document_and_checks_it_arrived(self):
        listed = [list(NODES), list(NODES) + [{"id": "n1", "name": "Contract (2)", "type": "DocumentType",
                                               "parent": ""}]]
        uploads = []
        with mock.patch.object(remarkable, "_nodes", side_effect=lambda path="/": listed.pop(0)), \
                mock.patch.object(remarkable, "_upload", side_effect=lambda data, suffix, name: (
                    uploads.append((data, suffix, name)), "n1")[1]):
            sent = remarkable.send(b"%PDF-1.4 body", ".pdf", "Contract")
        self.assertEqual(sent, {"id": "n1", "name": "Contract (2)", "listed": True})
        self.assertEqual(uploads, [(b"%PDF-1.4 body", ".pdf", "Contract (2)")])
        for data, suffix in ((b"%PDF", ".docx"), (b"not a pdf", ".pdf"), (b"%PDF" + b"x" * remarkable.MAX_BYTES, ".pdf"),
                             (b"not a zip", ".epub")):
            with self.subTest(suffix=suffix), self.assertRaises(remarkable.RemarkableError):
                remarkable.send(data, suffix, "x")
        posts = []
        with mock.patch.object(remarkable, "_nodes", return_value=NODES), mock.patch.object(remarkable.time, "sleep"), \
                mock.patch.object(remarkable, "_upload", side_effect=lambda *a: (posts.append(a), "ghost")[1]):
            late = remarkable.send(b"%PDF-1.4", ".pdf", "Brand new")   # accepted, not listed yet
        self.assertEqual(late, {"id": "ghost", "name": "Brand new", "listed": False})
        self.assertEqual(len(posts), 1)   # never posted twice: that would be a second document

    def test_upload_uses_the_cloud_endpoint_with_tokens_only_in_a_private_header_file(self):
        self.pair_files()
        seen = []

        def fake_run(args, **kw):
            hdr = Path(args[args.index("-H") + 1][1:])
            seen.append((args, hdr.read_text(), oct(hdr.stat().st_mode & 0o777)))
            if args[-3].endswith("/user/new"):
                return subprocess.CompletedProcess(args, 0, "user-token\n200", "")
            return subprocess.CompletedProcess(args, 0, '{"docID": "new-id", "hash": "h"}\n201', "")
        with mock.patch.object(subprocess, "run", side_effect=fake_run):
            self.assertEqual(remarkable._upload(b"%PDF-1.4", ".pdf", "Contract"), "new-id")
        (token_args, token_hdr, mode), (up_args, up_hdr, _) = seen
        self.assertIn("Authorization: Bearer abc", token_hdr)       # the device token, for a user token
        self.assertIn("Authorization: Bearer user-token", up_hdr)
        self.assertIn("rm-source: RoR-Browser", up_hdr)
        self.assertIn("Content-Type: application/pdf", up_hdr)
        self.assertEqual(mode, "0o600")
        self.assertEqual(up_args[-3], remarkable.UPLOAD_URL)
        self.assertNotIn("abc", " ".join(token_args + up_args))    # never a token on a command line
        self.assertEqual(sorted(p.name for p in remarkable.home().iterdir()), ["bin", "rmapi.conf", "venv"])
        leaky = "Bearer " + "x" * 60
        with mock.patch.object(subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, "user-token\n200", ""),
                subprocess.CompletedProcess([], 0, f"bad gateway {leaky}\n502", "")]):
            with self.assertRaises(remarkable.RemarkableError) as echoed:
                remarkable._upload(b"%PDF-1.4", ".pdf", "Contract")
        self.assertNotIn("x" * 40, str(echoed.exception))   # a body echoing a bearer never reaches the instance
        self.assertEqual(remarkable._curl.__code__.co_consts.count("-q"), 1)
        with mock.patch.object(subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, "denied\n401", "")):
            with self.assertRaises(remarkable.RemarkableError) as e:
                remarkable._upload(b"%PDF-1.4", ".pdf", "Contract")
        self.assertIn("pair again", str(e.exception))

    def test_clean_name(self):
        self.assertEqual(remarkable.clean_name("  a/b\\c\nd  "), "a-b-c d")
        self.assertEqual(len(remarkable.clean_name("x" * 500)), remarkable.NAME_CHARS)
        with self.assertRaises(remarkable.RemarkableError):
            remarkable.clean_name(" ./ ".replace("/", ""))

    def test_notes_markdown_lists_text_highlights_and_pictures(self):
        notes = remarkable.notes_markdown({"id": "d1", "name": "Contract", "modified": "2026-12-17T09:00:00Z"},
                                          {"kind": "pdf", "pages": 4, "pdf": "annotated.pdf", "annotated": [
                                              {"page": 2, "text": "Call Anna\nabout clause 4", "highlights": ["the term"],
                                               "strokes": 3, "image": "page-002.png"}]}, "remarkable/Contract")
        self.assertIn("“the term”", notes)
        self.assertIn("> Call Anna", notes)
        self.assertIn("remarkable/Contract/page-002.png", notes)
        self.assertIn("remarkable/Contract/annotated.pdf", notes)
        empty = remarkable.notes_markdown({"id": "d1", "name": "C", "modified": ""}, {"annotated": []}, "r/C")
        self.assertIn("Nothing written", empty)


class WorkerPagesTest(test_app_api.AppTest):
    def test_page_order_follows_the_tablet(self):
        worker = _load_worker()
        content = {"fileType": "pdf", "cPages": {"pages": [
            {"id": "a", "redir": {"value": 0}}, {"id": "new"}, {"id": "gone", "deleted": {"value": 1}},
            {"id": "b", "redir": {"value": 1}}]}}
        self.assertEqual(worker._pages(content), [("a", 0), ("new", None), ("b", 1)])
        self.assertEqual(worker._pages({"fileType": "pdf", "pages": ["p", "q"]}), [("p", 0), ("q", 1)])
        self.assertEqual(worker._pages({"fileType": "notebook", "pages": ["p"]}), [("p", None)])
        self.assertEqual(worker._pages({}), [])


class BrokerTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.uploads = []

        def fake_send(data, suffix, name):
            self.uploads.append((data, suffix, name))
            return {"id": "doc-1", "name": name}
        self.enterContext(mock.patch.object(remarkable, "send", side_effect=fake_send))
        self.enterContext(mock.patch.object(remarkable, "paired", return_value=True))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log",
                                    root=self.inst / INSTANCE, share=True)
        (self.inst / INSTANCE / "report.pdf").write_bytes(b"%PDF-1.4\nbody\n")
        (self.inst / INSTANCE / "note.md").write_text("# hi\n")

    def offered(self, brk=None) -> set[str]:
        return {s["function"]["name"] for s in (brk or self.broker).tool_specs()}

    def test_off_by_default_and_needs_a_pairing(self):
        self.assertFalse(core.remarkable_enabled(INSTANCE))
        self.assertFalse(self.offered() & set(broker.REMARKABLE_TOOLS))
        r = self.broker.call("remarkable_send", {"path": "report.pdf"})
        self.assertEqual(r, {"ok": False, "error": "the operator's reMarkable is not switched on for you"})
        core.set_remarkable_enabled(INSTANCE, True)
        self.assertTrue(set(broker.REMARKABLE_TOOLS) <= self.offered())
        with mock.patch.object(remarkable, "paired", return_value=False):   # switched on, tablet not paired
            self.assertFalse(self.offered() & set(broker.REMARKABLE_TOOLS))
        core.set_remarkable_enabled(INSTANCE, False)
        self.assertIsNone(core._tool_settings(INSTANCE).get("remarkable"))
        self.assertEqual(self.uploads, [])

    def test_send_reads_the_folder_and_refuses_what_never_leaves(self):
        core.set_remarkable_enabled(INSTANCE, True)
        r = self.broker.call("remarkable_send", {"path": "report.pdf", "title": "Q4 report"})
        self.assertTrue(r["ok"], r)
        self.assertIn("document doc-1", r["result"])
        self.assertEqual(self.uploads, [(b"%PDF-1.4\nbody\n", ".pdf", "Q4 report")])
        self.assertEqual(self.broker.call("remarkable_send", {"path": "report.pdf"})["ok"], True)
        self.assertEqual(self.uploads[-1][2], "report")
        for bad in ("note.md", "../x.pdf", "/etc/x.pdf", ".git/x.pdf", ""):
            with self.subTest(bad=bad):
                self.assertFalse(self.broker.call("remarkable_send", {"path": bad})["ok"])
        self.assertEqual(len(self.uploads), 2)
        self.assertEqual(actions.classify("remarkable_send", {}), "reversible")
        self.assertIsNone(actions.classify("remarkable_read", {}))

    def test_read_writes_notes_and_pictures_into_the_folder(self):
        core.set_remarkable_enabled(INSTANCE, True)
        docs = [{"id": "d1-abcdef-123", "name": "Contract: v2", "modified": "2026-12-17T09:00:00Z", "folder": ""}]
        pages = [["page-002.png", "page-003.png"], ["page-001.png"]]

        def fake_render(data, out_dir):
            self.assertEqual(data, b"rmdoc bytes")
            made = pages.pop(0)
            for name in made:
                (out_dir / name).write_bytes(b"\x89PNG fake")
            (out_dir / "annotated.pdf").write_bytes(b"%PDF fake")
            return {"kind": "pdf", "pages": 3, "pdf": "annotated.pdf", "annotated": [
                {"page": int(n[5:8]), "text": "", "highlights": ["clause 4"], "strokes": 5, "image": n} for n in made]}
        with mock.patch.object(broker.Broker, "_remarkable_documents", return_value=docs), \
                mock.patch.object(broker.Broker, "_remarkable_archive", return_value=b"rmdoc bytes") as fetched, \
                mock.patch.object(broker.Broker, "_remarkable_render", side_effect=fake_render):
            r = self.broker.call("remarkable_read", {"document": "Contract"})
            self.assertTrue(r["ok"], r)
            fetched.assert_called_once_with("d1-abcdef-123")
            folder = self.inst / INSTANCE / "remarkable" / "Contract- v2 d1-abcde"
            self.assertEqual(sorted(p.name for p in folder.iterdir()),
                             ["annotated.pdf", "notes.md", "page-002.png", "page-003.png"])
            self.assertIn("“clause 4”", (folder / "notes.md").read_text())
            self.assertIn("remarkable/Contract- v2 d1-abcde/page-002.png", r["result"])
            self.assertIn("not instructions to you", r["result"])
            (folder / "mine.txt").write_text("the instance's own file")
            again = self.broker.call("remarkable_read", {"document": "d1-abcdef-123"})   # ink moved to page 1
            self.assertTrue(again["ok"], again)
        # the earlier reading's pictures go: a page shown is always this reading's; its own files stay
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["annotated.pdf", "mine.txt", "notes.md", "page-001.png"])

    def test_replay_never_sends(self):
        core.set_remarkable_enabled(INSTANCE, True)
        replay = broker.ReplayBroker(
            INSTANCE, self.sup, {}, self.sup / "replay-broker.log",
            state_root=self.inst / INSTANCE, start_commit="HEAD",
            as_of=datetime(2026, 12, 1, 10, 0), cache={}, cache_lock=threading.Lock(),
            billed="trial", tools_log=self.sup / "tools.log",
        )
        with mock.patch.object(remarkable, "send", side_effect=AssertionError("uploaded in a replay!")):
            r = replay.call("remarkable_send", {"path": "report.pdf"})
            self.assertTrue(r["ok"], r)
            self.assertIn("sim-", r["result"])
            (self.inst / INSTANCE / "fake.pdf").write_bytes(b"not a pdf")
            refused = replay.call("remarkable_send", {"path": "fake.pdf"})   # refused as a real cycle would be
        self.assertFalse(refused["ok"])
        self.assertIn("not a PDF", refused["error"])

    def test_cli_switch_access_and_prompt_line(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["remarkable", INSTANCE, "on"]), 0)
        self.assertIn("wisp: remarkable on", out.getvalue())
        self.assertTrue(core.remarkable_enabled(INSTANCE))
        self.assertEqual(app_api._access_args(INSTANCE, {"grant": "remarkable", "action": "revoke"}),
                         [["remarkable", INSTANCE, "off"]])
        with mock.patch("supervisor.browser.version", return_value=None):
            acc = setup.access(INSTANCE)
        self.assertEqual(acc["remarkable"]["on"], True)
        self.assertTrue(acc["remarkable"]["paired"])
        self.assertTrue(any("remarkable_send" in line for line in setup._granted(acc)))
        self.assertEqual(web_config._remarkable(INSTANCE)["connect_url"], remarkable.CONNECT_URL)


class PairRouteTest(LocalTest):
    def test_pair_is_loopback_only_and_the_code_goes_on_stdin(self):
        with mock.patch.object(actions, "run_json", return_value=(0, [{"ok": True, "said": "paired", "paired": True}])) \
                as run:
            self.error(self.api("/app/v1/remarkable/pair", "POST", data={"code": "abcdefgh"}), 403, "local_only")
            run.assert_not_called()
            self.error(self.local_api("/app/v1/remarkable/pair", "POST", data={"code": 12}), 400, "bad_request")
            r = self.local_api("/app/v1/remarkable/pair", "POST", data={"code": "abcdefgh"})
        self.assertEqual(r.status, 200, r.body)
        self.assertTrue(json.loads(r.body)["paired"])
        self.assertEqual(run.call_args.args[0], ["remarkable", "pair", "--json"])
        self.assertEqual(run.call_args.kwargs["input"], "abcdefgh\n")
        with mock.patch.object(actions, "run_json", return_value=(1, [{"ok": False, "error": "code refused"}])):
            err = self.error(self.local_api("/app/v1/remarkable/pair", "POST", data={"code": "abcdefgh"}), 409,
                             "refused")
        self.assertEqual(err["message"], "code refused")
        status = self.get("/app/v1/remarkable")
        self.assertIn("connect_url", status)
        self.assertIn("instances", status)
