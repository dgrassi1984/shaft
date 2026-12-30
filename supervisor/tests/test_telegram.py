"""Telegram (the operator, 2026-10-13): one bot per instance, ONE paired account, live conversation through the API,
instances' messages to the operator forwarded from their own bot. Against a fake Bot API server."""
from __future__ import annotations

import errno
import http.client
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from supervisor import messages, pushes, telegram, core, reply_links

TOK = {"wisp": "111:wisp-secret", "shaft": "222:shaft-secret"}
ME, STRANGER = {"id": 42, "username": "operator"}, {"id": 666, "username": "someone"}


class FakeBotAPI:
    FILE = b"%PDF-1.7 fake"

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []      # (token, method, params)
        self.next_id = 100
        self.fail = set()
        self.reject_html = False
        self.uploads: list[str] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):                     # /file/bot<token>/<path>: a file the operator sent
                data = fake.FILE
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                _, bot, method = self.path.split("/", 2)
                token = bot.removeprefix("bot")
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers["Content-Type"].startswith("multipart/form-data"):
                    fake.uploads.append(raw.decode("latin-1"))
                    params = {}
                else:
                    params = json.loads(raw or b"{}")
                fake.calls.append((token, method, params))
                if method in fake.fail or token not in TOK.values():
                    body, code = {"ok": False, "description": "Unauthorized"}, 401
                elif fake.reject_html and params.get("parse_mode"):
                    body, code = {"ok": False, "description": "Bad Request: can't parse entities: bad tag"}, 400
                elif method == "getMe":
                    body, code = {"ok": True, "result": {"username": "wisp_shaft_bot"}}, 200
                elif method in ("sendMessage", "sendPhoto", "sendDocument"):
                    fake.next_id += 1
                    body, code = {"ok": True, "result": {"message_id": fake.next_id}}, 200
                elif method == "getFile":
                    body, code = {"ok": True, "result": {"file_path": f"documents/{params.get('file_id')}"}}, 200
                else:
                    body, code = {"ok": True, "result": True}, 200
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def sent(self, token=None):
        return [(t, p) for t, m, p in self.calls if m == "sendMessage" and (token is None or t == token)]


def _msg(user, text, mid=1, chat_type="private", reply_to=None):
    m = {"message_id": mid, "from": user, "chat": {"id": user["id"], "type": chat_type}, "text": text}
    if reply_to:
        m["reply_to_message"] = reply_to
    return {"update_id": mid, "message": m}


class RestartRefusalTest(unittest.TestCase):
    def test_api_connection_errors_retry_during_the_restart_only(self):
        from supervisor import api
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "SUP_DIR", Path(tmp)), \
                mock.patch.object(telegram, "secrets_env", return_value={"SHAFT_API_KEY": "fake"}), \
                mock.patch.object(api, "allowed_logins", return_value={"operator"}):
            for why in (urllib.error.URLError(ConnectionRefusedError()), http.client.RemoteDisconnected()):
                with self.subTest(why=why), mock.patch.object(telegram.urllib.request, "urlopen", side_effect=why):
                    with self.assertRaises(telegram.TelegramError) as failed:
                        telegram._api("completions", "example", [], 1)
                    self.assertFalse(telegram._restart_refusal(failed.exception, False))
                    with core.restart_barrier():
                        self.assertTrue(telegram._restart_refusal(failed.exception, False))
                    self.assertTrue(telegram._restart_refusal(failed.exception, True))


class PlannedStatusTest(unittest.TestCase):
    def test_plan_is_sent_from_the_instances_bot(self):
        """Guard Telegram hiding the reply plan while its non-streaming API request waits."""
        with mock.patch.object(telegram, "paired_id", return_value=42), \
                mock.patch.object(telegram, "tokens", return_value=TOK), \
                mock.patch.object(telegram, "send") as send:
            telegram._planned("wisp", "up to 8 calls / 200 s: Read sources")
            send.assert_called_once_with(TOK["wisp"], 42, "planned · up to 8 calls / 200 s: Read sources")

    def test_failed_plan_notice_does_not_discard_the_reply(self):
        """Guard a failed Telegram plan notice aborting an otherwise successful conversation reply."""
        with mock.patch.object(telegram, "paired_id", return_value=42), \
                mock.patch.object(telegram, "tokens", return_value=TOK), \
                mock.patch.object(telegram, "send", side_effect=telegram.TelegramError("offline")), \
                mock.patch.object(telegram, "log") as log:
            telegram._planned("wisp", "up to 8 calls / 200 s: Read sources")
            log.assert_called_once()

    def test_unreadable_state_does_not_discard_the_reply(self):
        """A pairing or token read failure used to escape the plan notice and abort the reply."""
        for read in ("paired_id", "tokens"):
            with self.subTest(read=read), mock.patch.object(telegram, "paired_id", return_value=42), \
                    mock.patch.object(telegram, read, side_effect=OSError("unreadable")), \
                    mock.patch.object(telegram, "log") as log:
                telegram._planned("wisp", "Read sources")
                log.assert_called_once()


class TelegramStateTest(unittest.TestCase):
    def setUp(self):
        sup = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state"
        self.enterContext(mock.patch.object(telegram, "SUP_DIR", sup))
        self.sleep = self.enterContext(mock.patch.object(telegram.time, "sleep"))
        self.log = self.enterContext(mock.patch.object(telegram, "log"))
        self.main, self.backup = sup / "telegram.json", sup / "telegram.json.bak"
        self.state = {"paired": {"user_id": 42}, "offsets": {"wisp": 8}, "pending": {"wisp": {"7": {"update_id": 7}}},
                      "requests": {"wisp": {"7": {"batch": [7]}}}, "questions": {"wisp:1": "q.md"}}

    def fail_reads(self, path, *errors):
        real_open, failures = Path.open, iter(errors)

        def open_file(p, mode="r", *args, **kwargs):
            if p == path and mode in ("r", "rb") and (e := next(failures, None)):
                raise e
            return real_open(p, mode, *args, **kwargs)

        return mock.patch.object(Path, "open", open_file)

    def test_update_retries_a_failed_read(self):
        """One failed read used to replace the entire state with the changed field alone."""
        telegram.save(self.state)
        with self.fail_reads(self.main, OSError(errno.EMFILE, "too many descriptors")):
            telegram.update(lambda s: s.update(sent_offset=12))
        self.sleep.assert_called_once()
        self.assertEqual(telegram.load(), dict(self.state, sent_offset=12))
        self.assertEqual(self.backup.read_bytes(), self.main.read_bytes())

    def test_update_refuses_a_state_it_cannot_read(self):
        """Persistent read errors used to look like empty state and let an update erase it."""
        telegram.save(self.state)
        before = self.main.read_bytes()
        with self.fail_reads(self.main, *[OSError(errno.EIO, "read failed")] * 8):
            for operation in (telegram.load, lambda: telegram.update(lambda s: s.clear())):
                with self.assertRaisesRegex(OSError, r"telegram\.json.*read failed") as raised:
                    operation()
                self.assertIsInstance(raised.exception, telegram.StateUnreadable)
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(self.backup.read_bytes(), before)

    def test_first_save_creates_private_main_and_backup(self):
        """The first save used to leave no backup to recover from."""
        self.assertEqual(telegram.load(), {})
        self.assertFalse(self.main.parent.exists())
        telegram.save(self.state)
        self.assertEqual(self.main.read_bytes(), self.backup.read_bytes())
        for path in (self.main, self.backup):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def damaged(self):
        return sorted(self.main.parent.glob("telegram.json.damaged-*"))

    def test_damaged_main_is_preserved_and_restored(self):
        """Truncated, empty, non-object and non-UTF-8 state used to bypass recovery."""
        telegram.save(self.state)
        before = self.main.read_bytes()
        with mock.patch.object(telegram, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 27, 12)
            for damaged in (b'{"paired":', b"", b"[1]", b"\xff"):
                with self.subTest(damaged=damaged):
                    older = set(self.damaged())
                    self.main.write_bytes(damaged)
                    self.assertEqual(telegram.load(), self.state)
                    kept, = set(self.damaged()) - older
                    self.assertEqual(kept.read_bytes(), damaged)
                    self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(self.main.read_bytes(), before)
                    for message in ("FAILED", "restored from its last save", str(kept)):
                        self.assertIn(message, self.log.call_args.args[0])

    def test_both_damaged_start_empty_and_say_so(self):
        """A damaged state used to look like first start without keeping the evidence or alerting the operator."""
        telegram.save(self.state)
        self.main.write_bytes(b"broken main")
        self.backup.write_bytes(b"broken backup")
        self.assertEqual(telegram.load(), {})
        kept, = self.damaged()
        self.assertEqual(kept.read_bytes(), b"broken main")
        kept_backup, = self.main.parent.glob("telegram.json.bak.damaged-*")
        self.assertEqual(kept_backup.read_bytes(), b"broken backup")
        self.assertIn(str(kept_backup), self.log.call_args.args[0])
        self.assertEqual(self.main.read_bytes(), b"{}")
        self.assertEqual(self.backup.read_bytes(), b"{}")
        for message in ("FAILED", str(kept), "not answered yet", "answer nobody until `shaft telegram pair`"):
            self.assertIn(message, self.log.call_args.args[0])

    def test_unreadable_backup_leaves_both_files_alone(self):
        """The old fallback could erase a damaged main while the only good copy was temporarily unreadable."""
        telegram.save(self.state)
        before = self.backup.read_bytes()
        self.main.write_bytes(b"broken")
        with self.fail_reads(self.backup, OSError(errno.EIO, "backup read failed")):
            with self.assertRaisesRegex(OSError, r"telegram\.json\.bak.*backup read failed"):
                telegram.update(lambda s: s.clear())
        self.assertEqual(self.main.read_bytes(), b"broken")
        self.assertEqual(self.backup.read_bytes(), before)
        self.assertEqual(self.damaged(), [])

    def test_failed_damage_copy_leaves_both_files_alone(self):
        """A damaged main used to be overwritten even when its original bytes could not be preserved."""
        telegram.save(self.state)
        before = self.backup.read_bytes()
        self.main.write_bytes(b"broken")
        with mock.patch.object(telegram.os, "link", side_effect=OSError(errno.ENOSPC, "disk full")):
            with self.assertRaisesRegex(OSError, "could not keep a damaged copy"):
                telegram.update(lambda s: s.clear())
        self.assertEqual(self.main.read_bytes(), b"broken")
        self.assertEqual(self.backup.read_bytes(), before)
        self.assertEqual(self.damaged(), [])

    def test_missing_main_restores_existing_backup(self):
        """A missing main used to look like first start even when a backup was present."""
        self.main.parent.mkdir()
        self.backup.write_text(json.dumps(self.state))
        self.assertEqual(telegram.load(), self.state)
        self.assertEqual(self.main.read_bytes(), self.backup.read_bytes())
        self.assertEqual(self.damaged(), [])

    def test_concurrent_processes_do_not_lose_updates(self):
        """Two processes used to race both the state read and the fixed temporary file."""
        telegram.save({})
        worker = """
import sys
import time
from pathlib import Path
from supervisor import telegram
telegram.SUP_DIR = Path(sys.argv[1])
def increment(state):
    time.sleep(0.001)     # overlap the workers' read/modify/write transactions
    key = sys.argv[2]
    state[key] = state.get(key, 0) + 1
for _ in range(50):
    telegram.update(increment)
"""
        def run(key):
            return subprocess.run([sys.executable, "-W", "ignore", "-c", worker, str(self.main.parent), key],
                                  capture_output=True, text=True, timeout=120)      # a loaded Mac is slow, not wrong

        with ThreadPoolExecutor(max_workers=2) as pool:
            for result in pool.map(run, ("a", "b")):
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(telegram.load(), {"a": 50, "b": 50})
        self.assertEqual(self.main.read_bytes(), self.backup.read_bytes())

    def test_poll_retries_start_and_an_update_it_could_not_take(self):
        """An unreadable startup or intake state used to stop polling or lose the update."""
        telegram.save({"offsets": {"wisp": 7}})
        stop, offsets = threading.Event(), []
        upd = {"update_id": 7}
        real_load = telegram.load
        errors = iter(("startup", None, None, "loop load", None, "take"))

        def load():
            # Startup retries, then quarantine and the replay snapshot read succeed. Fail the loop read
            # and the read that takes the first fetched update. All later reads go through.
            if why := next(errors, None):
                raise OSError(errno.EIO, why)
            return real_load()

        def call(token, method, *, offset, **kwargs):
            offsets.append(offset)
            self.assertLessEqual(len(offsets), 3)
            if offset == 8:
                stop.set()
                return []
            return [upd]

        with mock.patch.object(telegram, "load", side_effect=load), \
                mock.patch.object(stop, "wait", return_value=False) as wait, \
                mock.patch.object(telegram, "instance_names", return_value=["wisp"]), \
                mock.patch.object(telegram, "call", side_effect=call), \
                mock.patch.object(telegram, "handle_update", return_value=None) as handle:
            telegram.poll("wisp", TOK["wisp"], stop)
            self.assertEqual(wait.call_args_list, [mock.call(30)] * 3)
            handle.assert_called_once()
            self.assertEqual(handle.call_args.args[-1], upd)
        self.assertEqual(offsets, [7, 7, 8])
        self.assertEqual(telegram.load().get("pending"), {})


class InterimTest(unittest.TestCase):
    """Chat working lines on Telegram: one quiet message in italics, edited as lines come, deleted when the reply ends."""

    def run_interim(self, lines, owner=42, token="T"):
        calls, done = [], threading.Event()

        def call(tok, method, **params):
            calls.append((tok, method, params))
            if method == "deleteMessage":
                done.set()
            return {"message_id": 7} if method == "sendMessage" else True
        with mock.patch.object(telegram, "call", call), mock.patch.object(telegram, "paired_id", return_value=owner), \
                mock.patch.object(telegram, "tokens", return_value={"wisp": token} if token else {}), \
                mock.patch.object(telegram.Interim, "CLOSE_AFTER_S", 0), mock.patch.object(telegram, "log"):
            interim = telegram.Interim("wisp")
            for line in lines:
                interim.add(line)
            time.sleep(0.2)                      # sent while the reply runs; lines still queued at close are dropped
            interim.close()
            done.wait(5 if owner and token else 0.3)
            time.sleep(0.05)
        return calls

    def test_lines_are_one_quiet_message_edited_then_deleted(self):
        """Bug guarded: a working line sent as a loud message of its own each time, left beside the answer, or its
        text taken as HTML."""
        calls = self.run_interim(["Controllo il  meteo.", "Ora <scrivo> la nota."])
        self.assertEqual([m for _, m, _ in calls], ["sendMessage", "editMessageText", "deleteMessage"])
        sent, edited, deleted = (c[2] for c in calls)
        self.assertEqual((sent["chat_id"], sent["text"], sent["disable_notification"]), (42, "<i>Controllo il meteo.</i>", True))
        self.assertEqual((edited["message_id"], edited["text"]),
                         (7, "<i>Controllo il meteo.</i>\n<i>Ora &lt;scrivo&gt; la nota.</i>"))
        self.assertEqual((deleted["chat_id"], deleted["message_id"]), (42, 7))

    def test_closed_it_sends_nothing_more_and_still_deletes(self):
        """Codex review: a line queued behind a slow send reached the chat after the answer. Closed, queued lines are
        dropped; the message already sent is still deleted."""
        calls, gate, done = [], threading.Event(), threading.Event()

        def call(tok, method, **params):
            calls.append(method)
            if method == "sendMessage":
                gate.wait(5)                     # Telegram slow on the first line
                return {"message_id": 7}
            if method == "deleteMessage":
                done.set()
            return True
        with mock.patch.object(telegram, "call", call), mock.patch.object(telegram, "paired_id", return_value=42), \
                mock.patch.object(telegram, "tokens", return_value={"wisp": "T"}), \
                mock.patch.object(telegram.Interim, "CLOSE_AFTER_S", 0), mock.patch.object(telegram, "log"):
            interim = telegram.Interim("wisp")
            interim.add("one")
            time.sleep(0.1)
            interim.add("two")
            interim.close()
            interim.add("three")
            gate.set()
            done.wait(5)
        self.assertEqual(calls, ["sendMessage", "deleteMessage"])

    def test_a_new_pairing_gets_none_of_the_lines(self):
        """Codex review: lines of a reply begun for one account must never reach an account paired meanwhile."""
        calls, paired = [], [42]

        def call(tok, method, **params):
            calls.append(method)
            return {"message_id": 7}
        with mock.patch.object(telegram, "call", call), mock.patch.object(telegram, "paired_id", lambda: paired[0]), \
                mock.patch.object(telegram, "tokens", return_value={"wisp": "T"}), mock.patch.object(telegram, "log"):
            interim = telegram.Interim("wisp")
            paired[0] = 99
            interim.add("one")
            interim.close()
            time.sleep(0.3)
        self.assertEqual(calls, [])

    def test_a_failed_delete_is_tried_again(self):
        """Codex review: one 503 on delete left the working lines beside the answer for good."""
        calls, done = [], threading.Event()

        def call(tok, method, **params):
            calls.append(method)
            if method == "deleteMessage" and calls.count("deleteMessage") == 1:
                err = telegram.TelegramError("deleteMessage: HTTP 503")
                err.code = 503
                raise err
            if method == "deleteMessage":
                done.set()
            return {"message_id": 7}
        with mock.patch.object(telegram, "call", call), mock.patch.object(telegram, "paired_id", return_value=42), \
                mock.patch.object(telegram, "tokens", return_value={"wisp": "T"}), mock.patch.object(telegram, "log"), \
                mock.patch.object(telegram.Interim, "CLOSE_AFTER_S", 0), mock.patch.object(telegram.Interim, "RETRY_S", 0):
            interim = telegram.Interim("wisp")
            interim.add("one")
            time.sleep(0.2)
            interim.close()
            done.wait(5)
        self.assertEqual(calls, ["sendMessage", "deleteMessage", "deleteMessage"])

    def test_nothing_is_sent_without_a_paired_account_or_bot(self):
        self.assertEqual(self.run_interim(["Controllo."], owner=None), [])
        self.assertEqual(self.run_interim(["Controllo."], token=None), [])


class InterjectionRetryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(telegram, "SUP_DIR", Path(self.enterContext(tempfile.TemporaryDirectory()))))
        self.enterContext(mock.patch.object(telegram.Chat, "_typing"))
        self.enterContext(mock.patch.object(telegram, "send"))
        self.enterContext(mock.patch.object(telegram, "log"))
        self.enterContext(mock.patch.object(reply_links, "record"))
        self.chat = telegram.Chat("example", "token")

    def handle(self, upd):
        return self.chat.handle(upd["message"], upd["update_id"])

    def test_failed_interjection_blocks_later_ones_during_restart_retry(self):
        a, b, c = [_msg(ME, text, mid=i) for i, text in enumerate(("A", "B", "C"), 20)]
        for upd in (a, b, c):
            telegram._take(self.chat.name, upd)
        asks, submitted = [], []

        def interject(name, messages):
            text = messages[-1]["content"]
            if text == "B":
                raise telegram.TelegramError(core.RESTARTING_SAID)
            submitted.append(text)
            return True

        def ask(name, history, request_id=""):
            asks.append(history[-1]["content"])
            if len(asks) == 1:
                self.handle(b)
                raise telegram.TelegramError(core.RESTARTING_SAID)
            if len(asks) == 2:
                self.handle(c)
                return "answer A", len(submitted)
            self.assertEqual(sorted(telegram._pending(telegram.load(), name)), ["21", "22"])
            return "answer BC", 0

        with mock.patch.object(telegram, "ask_api", ask), \
                mock.patch.object(telegram, "interject_api", interject), \
                mock.patch.object(telegram, "RESTART_RETRY_S", 0):
            self.handle(a)
        self.assertEqual(asks, ["A", "A", "B\n\nC"])
        self.assertEqual(submitted, [])
        self.assertEqual(telegram._pending(telegram.load(), self.chat.name), {})

    def test_an_interjection_taken_whose_answer_was_lost_is_not_sent_again(self):
        """Review of 2026-12-18: the API had it and the reply heard it; counted as never sent, it was asked again."""
        a, b = [_msg(ME, text, mid=i) for i, text in enumerate(("A", "B"), 20)]
        for upd in (a, b):
            telegram._take(self.chat.name, upd)
        asks = []

        def ask(name, history, request_id=""):
            asks.append(history[-1]["content"])
            self.handle(b)
            return "answer AB", 1
        with mock.patch.object(telegram, "ask_api", ask), \
                mock.patch.object(telegram, "interject_api", side_effect=telegram.TelegramError("connection reset")):
            self.handle(a)
        self.assertEqual(asks, ["A"])
        self.assertEqual(telegram._pending(telegram.load(), self.chat.name), {})

    def test_replay_preserves_submitted_prefix_and_queues_the_rest(self):
        a, b, c, d = [_msg(ME, text, mid=i) for i, text in enumerate(("A", "B", "C", "D"), 20)]
        for upd in (a, b, c, d):
            telegram._take(self.chat.name, upd)

        def ask(name, history, request_id=""):
            self.handle(b)
            self.handle(c)
            self.handle(d)
            raise SystemExit

        with mock.patch.object(telegram, "ask_api", ask), \
                mock.patch.object(telegram, "interject_api", side_effect=[True, False]) as interject:
            with self.assertRaises(SystemExit):
                self.handle(a)
            self.assertEqual(interject.call_count, 2)
        record = telegram._request(self.chat.name, 20)
        self.assertEqual(record["joined"], [21, 22, 23])
        self.assertEqual(record["submitted"], [21, 22])      # 22 was tried: the API's count tells whether it was taken
        self.chat = telegram.Chat(self.chat.name, "token")
        asks = []

        def replay(name, history, request_id=""):
            asks.append(history[-1]["content"])
            if len(asks) == 1:
                return "answer AB", 1, True
            self.assertEqual(sorted(telegram._pending(telegram.load(), name)), ["22", "23"])
            return "answer CD", 0

        with mock.patch.object(telegram, "ask_api", replay):
            self.handle(a)
        self.assertEqual(asks, ["A", "C\n\nD"])
        self.assertEqual(telegram._pending(telegram.load(), self.chat.name), {})

    def test_replay_of_legacy_request_uses_joined_ids(self):
        a, b = [_msg(ME, text, mid=i) for i, text in enumerate(("A", "B"), 20)]
        for upd in (a, b):
            telegram._take(self.chat.name, upd)
        telegram.save({**telegram.load(), "requests": {self.chat.name: {"20": {
            "batch": [20], "joined": [21], "payload": [{"role": "user", "content": "A"}]}}}})
        with mock.patch.object(telegram, "ask_api", return_value=("answer AB", 1, True)) as ask:
            self.handle(a)
            ask.assert_called_once()
        self.assertEqual(telegram._pending(telegram.load(), self.chat.name), {})


class TelegramTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(pushes, "QUIET_HOURS", None))
        self.project = Path(tempfile.mkdtemp(prefix="shaft-tg-")).resolve()
        self.addCleanup(shutil.rmtree, self.project, True)
        self.sup = self.project / ".supervisor"
        self.sup.mkdir()
        self.api = FakeBotAPI()
        self.addCleanup(self.api.server.shutdown)
        self.asked = []
        env = {telegram.token_key(n): t for n, t in TOK.items()}
        for p in (mock.patch.object(telegram, "SUP_DIR", self.sup), mock.patch.object(telegram, "API_BASE", self.api.url),
                  mock.patch.object(telegram, "secrets_env", lambda: env),
                  mock.patch.object(telegram, "instance_names", lambda: ["shaft", "wisp", "kiln"]),
                  mock.patch.object(telegram, "log", lambda *_: None),
                  mock.patch.object(telegram, "ask_api", self._ask),
                  mock.patch.object(messages, "SUP_DIR", self.sup),
                  mock.patch.object(messages, "OPERATOR_INBOX", self.sup / "operator-inbox"),
                  mock.patch.object(messages, "INSTANCES", self.project / "instances"),
                  mock.patch.object(messages, "log", lambda *_: None)):
            p.start()
            self.addCleanup(p.stop)
        messages._cache.update(key=None, rows=[])
        self.chat = telegram.Chat("wisp", TOK["wisp"])

    def _ask(self, name, history, request_id=""):
        self.asked.append((name, [dict(h) for h in history]))
        return f"answer {len(self.asked)}", 0

    def upd(self, u, chat=None):
        telegram.handle_update("wisp", TOK["wisp"], chat or self.chat, u)

    def pair(self):
        code = telegram.new_pairing_code()
        self.upd(_msg(ME, f"/pair {code}"))
        return code

    def test_only_one_account_pairs_and_only_it_is_answered(self):
        self.upd(_msg(ME, "hello"))                                   # not paired yet: silence
        self.upd(_msg(ME, "/pair WRONG123"))
        self.assertEqual(self.api.sent(), [])
        code = self.pair()
        self.assertEqual(telegram.paired_id(), 42)
        self.assertIn("Paired", self.api.sent()[-1][1]["text"])
        n = len(self.api.calls)
        self.upd(_msg(STRANGER, f"/pair {code}", mid=5))              # the code is spent; a second account never pairs
        self.upd(_msg(STRANGER, "hi wisp", mid=6))
        self.assertEqual(len(self.api.calls), n)                      # nothing answered, nothing asked
        self.assertEqual(self.asked, [])
        self.assertEqual(telegram.paired_id(), 42)
        with self.assertRaisesRegex(telegram.TelegramError, "already paired"):
            telegram.new_pairing_code()                               # only `shaft telegram unpair` frees it
        self.upd(_msg(ME, "group hi", mid=7, chat_type="group"))      # groups are ignored, even from the owner
        self.assertEqual(self.asked, [])

    def test_an_expired_code_does_not_pair(self):
        code = telegram.new_pairing_code()
        telegram.update(lambda s: s["pairing"].update(until=datetime(2020, 1, 1).isoformat()))
        self.upd(_msg(ME, f"/pair {code}"))
        self.assertIsNone(telegram.paired_id())

    def test_a_message_is_a_turn_of_a_live_conversation(self):
        self.pair()
        self.upd(_msg(ME, "what did you find?", mid=10))
        self.upd(_msg(ME, "and then?", mid=11))
        self.assertEqual([h["content"] for h in self.asked[1][1]], ["what did you find?", "answer 1", "and then?"])
        self.assertEqual([p["text"] for _, p in self.api.sent(TOK["wisp"])][-2:], ["answer 1", "answer 2"])
        self.chat.last -= telegram.IDLE_MINUTES * 60 + 1                 # idle: the API wrote it up — a new one
        self.upd(_msg(ME, "new topic", mid=12))
        self.assertEqual([h["content"] for h in self.asked[2][1]], ["new topic"])
        self.upd(_msg(ME, "/new", mid=13))
        self.upd(_msg(ME, "fresh", mid=14))
        self.assertEqual(len(self.asked[3][1]), 1)

    def test_a_message_taken_just_before_a_restart_is_still_answered(self):
        """B11 (review 2026-10-24): poll saved the next offset, then a daemon thread handled the message. A restart in
        between (the service updated, the Mac rebooted) lost it: Telegram never sent it again and nothing kept it."""
        self.pair()
        real_call, real_handle = telegram.call, telegram.Chat.handle
        first = []

        def handle(chat, msg, update_id=None):
            if not first:                                  # the service stops while this one is being handled
                first.append(msg)
                raise SystemExit
            return real_handle(chat, msg, update_id)

        def service(updates):
            stop = threading.Event()

            def call(token, method, *a, **k):
                if method == "getUpdates":
                    stop.set()
                    return updates
                return real_call(token, method, *a, **k)
            return stop, call

        def settle():
            for _ in range(200):
                if not (telegram.load().get("pending") or {}).get("wisp"):
                    return
                time.sleep(0.02)
        with mock.patch.object(telegram.Chat, "handle", handle):
            stop, call = service([_msg(ME, "are you there?", mid=7)])
            with mock.patch.object(telegram, "call", call):
                telegram.poll("wisp", TOK["wisp"], stop)
                for _ in range(200):
                    if first:
                        break
                    time.sleep(0.02)
            self.assertEqual(telegram.load()["offsets"]["wisp"], 8)        # taken: Telegram will not send it again
            for _ in range(2):                                            # the restarted service, then another one
                stop, call = service([])
                with mock.patch.object(telegram, "call", call):
                    telegram.poll("wisp", TOK["wisp"], stop)
                    settle()
        self.assertEqual([h[1][-1]["content"] for h in self.asked], ["are you there?"])   # answered, and only once
        self.assertEqual(telegram.load().get("pending") or {}, {})

    def restart_while(self, heard: bool):
        """Message A (update 30) is being answered when B (update 31) arrives and joins it, heard by A's reply or too
        late for it. Then the service stops — while A's answer is sent (heard) or while B's follow-up reply runs (too
        late) — and starts again. Returns what was asked, (text, request id), and what was pending at the restart."""
        self.pair()
        real_call, real_send, stuck = telegram.call, telegram.send, threading.Event()
        self.addCleanup(stuck.set)
        asking, joined, asks = threading.Event(), threading.Event(), []

        def ask(name, history, request_id=""):
            asks.append((history[-1]["content"], request_id))
            if len(asks) == 1:                                   # A's reply: B arrives meanwhile
                asking.set()
                joined.wait(10)
                return "answer A", 1 if heard else 0
            if len(asks) == 2 and not heard:                     # B's follow-up: the service stops during it
                stuck.wait(30)
                raise SystemExit                                 # that service is gone: its thread does nothing more
            if heard:                                            # restarted: the API's kept answer for A
                return "answer A", 1, True
            return f"answer {len(asks)}", 0

        def interject(name, messages):
            joined.set()
            return heard

        def send(token, chat_id, text, reply_to=None):
            if heard and text == "answer A" and not getattr(send, "once", False):
                send.once = True                                 # the service stops while A's answer is sent
                stuck.wait(30)
                raise SystemExit                                 # that service is gone: its thread does nothing more
            return real_send(token, chat_id, text, reply_to)

        def service(batches):
            stop = threading.Event()

            def call(token, method, *a, **k):
                if method != "getUpdates":
                    return real_call(token, method, *a, **k)
                if not batches:
                    stop.set()
                    return []
                batch = batches.pop(0)
                return batch() if callable(batch) else batch
            return stop, call

        def b_once_a_is_replying():
            asking.wait(10)
            return [_msg(ME, "and skip Friday", mid=31)]

        def pending():
            return sorted((telegram.load().get("pending") or {}).get("wisp") or {})
        with mock.patch.object(telegram, "ask_api", ask), mock.patch.object(telegram, "interject_api", interject), \
                mock.patch.object(telegram, "send", send):
            stop, call = service([[_msg(ME, "check my calendar", mid=30)], b_once_a_is_replying])
            with mock.patch.object(telegram, "call", call):
                telegram.poll("wisp", TOK["wisp"], stop)
                for _ in range(200):                             # until the service would stop
                    if (heard and getattr(send, "once", False)) or (not heard and len(asks) == 2):
                        break
                    time.sleep(0.02)
            at_restart = pending()
            stop, call = service([])
            with mock.patch.object(telegram, "call", call):
                telegram.poll("wisp", TOK["wisp"], stop)
                for _ in range(200):
                    if not pending():
                        break
                    time.sleep(0.02)
        self.assertEqual(pending(), [])
        return asks, at_restart

    def test_a_restart_after_a_heard_interjection_runs_neither_message_again(self):
        """Codex on e77d5e5: an interjection was acknowledged as soon as its handler returned, though it lived only in
        Chat.inflight; and a replayed update ran its request again. Now B is done once A's reply heard it, and A's
        replay carries A's update id, by which the API answers it from what it already answered (no second run)."""
        asks, at_restart = self.restart_while(heard=True)
        self.assertEqual(at_restart, ["30"])                     # B was heard: done; A was not answered yet
        self.assertEqual(asks, [("check my calendar", "telegram-wisp-30"), ("check my calendar", "telegram-wisp-30")])

    def test_a_restart_before_a_late_interjection_is_answered_answers_it(self):
        """Too late for A's reply, B lived only in memory until its own reply: a restart then lost it."""
        asks, at_restart = self.restart_while(heard=False)
        self.assertEqual(at_restart, ["31"])                     # A was answered; B was not yet
        self.assertEqual([rid for _, rid in asks], ["telegram-wisp-30", "telegram-wisp-31", "telegram-wisp-31"])
        self.assertEqual(asks[-1][0], "and skip Friday")

    def services(self, first: list, ask, send=None, interject=None, until=lambda: True):
        """A first service that takes `first` (update batches, or callables giving one) and stops once until() holds,
        then a restarted one; returns what was pending at the restart."""
        real_call = telegram.call

        def service(batches):
            stop = threading.Event()

            def call(token, method, *a, **k):
                if method != "getUpdates":
                    return real_call(token, method, *a, **k)
                if not batches:
                    stop.set()
                    return []
                batch = batches.pop(0)
                return batch() if callable(batch) else batch
            return stop, call

        def pending():
            return sorted((telegram.load().get("pending") or {}).get("wisp") or {})
        patches = [mock.patch.object(telegram, "ask_api", ask)]
        if send:
            patches.append(mock.patch.object(telegram, "send", send))
        if interject:
            patches.append(mock.patch.object(telegram, "interject_api", interject))
        for p in patches:
            p.start()
        try:
            stop, call = service(list(first))
            with mock.patch.object(telegram, "call", call):
                telegram.poll("wisp", TOK["wisp"], stop)
                for _ in range(200):
                    if until():
                        break
                    time.sleep(0.02)
            at_restart = pending()
            stop, call = service([])
            with mock.patch.object(telegram, "call", call):
                telegram.poll("wisp", TOK["wisp"], stop)
                for _ in range(200):
                    if not pending():
                        break
                    time.sleep(0.02)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(pending(), [])
        return at_restart

    def test_an_answer_telegram_would_not_take_is_delivered_after_a_restart(self):
        """Codex, final review of the integration: the API answered, sendMessage failed (503), and both _converse and
        _dispatch marked the update done: the answer was never delivered. Now it stays pending, and the restarted
        service delivers the API's kept answer (same request id) without running the reply again."""
        self.pair()
        real_send, asks, failed = telegram.send, [], []

        def ask(name, history, request_id=""):
            asks.append(request_id)
            return "answer A", 0, len(asks) > 1                  # the second time: the API's kept answer

        def send(token, chat_id, text, reply_to=None):
            if text == "answer A" and len(asks) == 1:
                failed.append(text)
                err = telegram.TelegramError("sendMessage: HTTP 503 Service Unavailable")
                err.code = 503
                raise err
            return real_send(token, chat_id, text, reply_to)
        with mock.patch.object(telegram, "SEND_RETRY_S", (0, 0), create=True):
            at_restart = self.services([[_msg(ME, "check my calendar", mid=30)]], ask, send=send,
                                       until=lambda: len(failed) >= 3)
        self.assertEqual(at_restart, ["30"], "an answer never delivered was marked done")
        self.assertEqual(asks, ["telegram-wisp-30", "telegram-wisp-30"])
        self.assertIn("answer A", [p["text"] for _, p in self.api.sent(TOK["wisp"])])

    def test_a_chat_telegram_refuses_for_good_is_logged_and_done(self):
        self.pair()
        logged = []

        def send(token, chat_id, text, reply_to=None):
            err = telegram.TelegramError("sendMessage: HTTP 400 Bad Request: chat not found")
            err.code = 400
            raise err

        def refused_and_done():          # the refusal is logged just before the update is marked done: wait for both
            return any("FAILED" in l for l in logged) and not telegram._pending(telegram.load(), "wisp")
        with mock.patch.object(telegram, "log", logged.append), mock.patch.object(telegram, "SEND_RETRY_S", (0,), create=True):
            at_restart = self.services([[_msg(ME, "hi", mid=30)]], lambda n, h, request_id="": ("answer", 0),
                                       send=send, until=refused_and_done)
        self.assertEqual(at_restart, [])                          # permanent: done, not retried forever
        self.assertTrue(any("FAILED" in l and "chat not found" in l for l in logged), logged)

    def test_a_kept_answer_that_heard_an_interjection_does_not_run_it_again(self):
        """Codex, final review of the integration: the kept answer says how many interjections it heard, but which
        ones was taken from memory at the moment: after a restart B was not there, and ran again on its own. The
        updates each request heard are kept with it in the pending state."""
        self.pair()
        asking, joined, stuck, asks = threading.Event(), threading.Event(), threading.Event(), []
        self.addCleanup(stuck.set)

        def ask(name, history, request_id=""):
            asks.append((history[-1]["content"], request_id))
            if len(asks) == 1:                                   # A's reply: B joins, then the service stops
                asking.set()
                stuck.wait(30)
                raise SystemExit                                 # that service is gone: its thread does nothing more
            return "answer A", 1, True                           # restarted: the API's kept answer heard B

        def interject(name, messages):
            joined.set()
            return True

        def b_once_a_is_replying():
            asking.wait(10)
            return [_msg(ME, "and skip Friday", mid=31)]
        real_handle = telegram.Chat.handle

        restarted = threading.Event()

        def handle(chat, msg, update_id=None):                   # B comes back after A's kept answer did
            if update_id == 31 and restarted.is_set():
                time.sleep(0.5)
            return real_handle(chat, msg, update_id)

        def stop_first():
            if joined.is_set():
                time.sleep(0.2)
                restarted.set()
                return True
            return False
        with mock.patch.object(telegram.Chat, "handle", handle):
            at_restart = self.services([[_msg(ME, "check my calendar", mid=30)], b_once_a_is_replying], ask,
                                       interject=interject, until=stop_first)
        self.assertEqual(at_restart, ["30", "31"])
        self.assertEqual(asks[1:], [("check my calendar", "telegram-wisp-30")], "B ran again after the restart")

    def failing_send(self, fail_times: int, during=None):
        """telegram.send failing (503) the first `fail_times` times it sends an answer; `during()` runs at the first."""
        real_send, failures = telegram.send, []

        def send(token, chat_id, text, reply_to=None):
            if text.startswith("answer") and len(failures) < fail_times:
                failures.append(text)
                if during and len(failures) == 1:
                    during()
                err = telegram.TelegramError("sendMessage: HTTP 503 Service Unavailable")
                err.code = 503
                raise err
            return real_send(token, chat_id, text, reply_to)
        return send

    def test_an_older_worker_finishing_leaves_the_newer_ones_conversation_alone(self):
        """Codex on 8c84f11: A's worker let go of the conversation before delivering its answer, B started a new one
        meanwhile, and A's cleanup then wiped B's state, so C, sent while B replied, did not join it."""
        self.pair()
        b_asking, release_b, joined = threading.Event(), threading.Event(), []
        self.addCleanup(release_b.set)

        def ask(name, history, request_id=""):
            self.asked.append((name, [dict(h) for h in history]))
            if history[-1]["content"] == "and B":
                b_asking.set()
                release_b.wait(10)
                return f"answer {len(self.asked)}", len(joined)   # B's reply heard C
            return f"answer {len(self.asked)}", 0

        real_send, b = telegram.send, []

        def send(token, chat_id, text, reply_to=None):
            if text == "answer 1" and not b:               # A's answer is being delivered: B arrives
                b.append(threading.Thread(target=self.upd, args=(_msg(ME, "and B", mid=51),)))
                b[0].start()
                b_asking.wait(10)
            return real_send(token, chat_id, text, reply_to)

        def interject(name, messages):
            joined.append(messages[-1]["content"])
            return True
        with mock.patch.object(telegram, "ask_api", ask), mock.patch.object(telegram, "send", send), \
                mock.patch.object(telegram, "interject_api", interject):
            self.upd(_msg(ME, "A", mid=50))                    # A's worker: answered, delivered, gone
            self.upd(_msg(ME, "and C", mid=52))                # while B replies
            release_b.set()
            b[0].join(10)
        self.assertEqual(joined, ["and C"], "C did not join B's running reply")
        self.assertEqual([h[1][-1]["content"] for h in self.asked], ["A", "and B"])

    def test_a_reply_that_could_not_be_delivered_lets_the_next_message_start_a_new_one(self):
        """Codex on de2191f: when delivery gave up, _converse returned with inflight=[] (a follow-up was due) and never
        cleared it, so every later message joined a worker that no longer existed."""
        first = self._slow_reply(heard=0)
        self.upd(_msg(ME, "and skip Friday", mid=41))              # too late for it: a follow-up is due
        with mock.patch.object(telegram, "send", self.failing_send(99)), \
                mock.patch.object(telegram, "SEND_RETRY_S", (0,)):
            self.release.set()
            first.join(10)
        self.assertIsNone(self.chat.inflight, "a worker that gave up still owns the conversation")
        self.upd(_msg(ME, "are you there?", mid=42))
        self.assertEqual(self.asked[-1][1][-1]["content"], "are you there?", "it joined a worker that was gone")

    def test_a_message_sent_while_an_answer_is_retried_joins_the_follow_up(self):
        """Codex on de2191f: one sent while the answer was being sent again was not queued for the follow-up."""
        first = self._slow_reply(heard=0)
        self.upd(_msg(ME, "and skip Friday", mid=41))
        during = lambda: self.upd(_msg(ME, "and Monday", mid=42))   # noqa: E731
        with mock.patch.object(telegram, "send", self.failing_send(1, during)), \
                mock.patch.object(telegram, "SEND_RETRY_S", (0,)):
            self.release.set()
            first.join(10)
        self.assertEqual(len(self.asked), 2, "a second follow-up instead of one for both")
        self.assertEqual(self.asked[1][1][-1]["content"], "and skip Friday\n\nand Monday")
        self.assertEqual(telegram.load().get("pending") or {}, {})

    def test_a_follow_up_replayed_after_a_restart_sends_all_of_its_messages(self):
        """Codex on de2191f: after a restart a follow-up for [B, C] was rebuilt from B's update alone, and both were
        marked done. The request's payload is kept with its record."""
        self.pair()
        asking, joined, stuck, asks = threading.Event(), threading.Event(), threading.Event(), []
        self.addCleanup(stuck.set)

        def ask(name, history, request_id=""):
            asks.append((history[-1]["content"], request_id))
            if len(asks) == 1:
                asking.set()
                joined.wait(10)
                return "answer A", 0
            if len(asks) == 2:                                   # the follow-up: the service stops during it
                stuck.wait(30)
                raise SystemExit
            return "answer BC", 0

        real_join = telegram._record_join

        def record_join(name, key, update_id):
            real_join(name, key, update_id)
            if len(telegram._request(name, key)["joined"]) == 2:
                joined.set()

        def b_and_c():
            asking.wait(10)
            return [_msg(ME, "and skip Friday", mid=31), _msg(ME, "and Monday", mid=32)]
        with mock.patch.object(telegram, "_record_join", record_join):
            at_restart = self.services([[_msg(ME, "check my calendar", mid=30)], b_and_c], ask,
                                       interject=lambda *_: False, until=lambda: len(asks) >= 2)
        self.assertEqual(at_restart, ["31", "32"])
        self.assertEqual(asks[2], ("and skip Friday\n\nand Monday", "telegram-wisp-31"), "the replay lost C")

    def _slow_incoming_files(self, ready):
        real = telegram.incoming_files

        def incoming_files(msg):
            if msg["message_id"] == 31:
                ready.wait(1)
            return real(msg)

        return mock.patch.object(telegram, "incoming_files", incoming_files)

    def test_a_batch_joins_a_running_reply_in_update_order(self):
        self.pair()
        asking, c_joined, both_joined = threading.Event(), threading.Event(), threading.Event()
        asks, joined = [], []
        real_join = telegram._record_join

        def ask(name, history, request_id=""):
            asks.append(history[-1]["content"])
            if len(asks) == 1:
                asking.set()
                both_joined.wait(4)
            return "answer", 0

        def record_join(name, key, update_id):
            real_join(name, key, update_id)
            joined[:] = telegram._request(name, key)["joined"]
            if update_id == 32:
                c_joined.set()                    # B can proceed once C has actually joined
            if len(joined) == 2:
                both_joined.set()

        def batch():
            self.assertTrue(asking.wait(3))
            return [_msg(ME, "B", mid=31), _msg(ME, "C", mid=32)]

        with self._slow_incoming_files(c_joined), mock.patch.object(telegram, "_record_join", record_join):
            self.services([[_msg(ME, "A", mid=30)], batch], ask,
                          interject=lambda *_: False, until=lambda: not telegram._pending(telegram.load(), "wisp"))
        self.assertEqual(joined, [31, 32])
        self.assertEqual(asks, ["A", "B\n\nC"])

    def _check_first_update_claims_reply(self, replay):
        self.pair()
        c_asking, joined = threading.Event(), threading.Event()
        asks, joins = [], []
        real_join = telegram._record_join
        batch = [_msg(ME, "B", mid=31), _msg(ME, "C", mid=32)]

        def ask(name, history, request_id=""):
            asks.append((history[-1]["content"], request_id))
            if len(asks) == 1:
                if request_id == "telegram-wisp-32":
                    c_asking.set()                # B can proceed once C has actually claimed the reply
                joined.wait(4)
            return "answer", 0

        def record_join(name, key, update_id):
            real_join(name, key, update_id)
            joins.append((key, telegram._request(name, key)["joined"]))
            joined.set()

        if replay:
            for upd in reversed(batch):           # replay orders by update ID, not insertion order
                telegram._take("wisp", upd)
        with self._slow_incoming_files(c_asking), mock.patch.object(telegram, "_record_join", record_join):
            self.services([] if replay else [batch], ask,
                          interject=lambda *_: False, until=lambda: not telegram._pending(telegram.load(), "wisp"))
        self.assertEqual(asks, [("B", "telegram-wisp-31"), ("C", "telegram-wisp-32")])
        self.assertEqual(joins, [(31, [32])])

    def test_first_update_in_a_batch_claims_the_reply(self):
        self._check_first_update_claims_reply(replay=False)

    def test_first_pending_update_at_restart_claims_the_reply(self):
        self._check_first_update_claims_reply(replay=True)

    def _two_open_requests_at_a_restart(self, b_joined_a):
        """A's answer was not delivered yet, B has a request of its own that C joined, and D arrives after the start."""
        self.pair()
        a, b, c, d = (_msg(ME, text, mid=mid) for text, mid in (("A", 30), ("B", 31), ("C", 32), ("D", 33)))
        for upd in (a, b, c):
            telegram._take("wisp", upd)
        telegram._record_request("wisp", [30], [{"role": "user", "content": "A"}])
        if b_joined_a:
            telegram._record_join("wisp", 30, 31)
        telegram._record_request("wisp", [31], [{"role": "user", "content": "A"},
                                                {"role": "assistant", "content": "answer A"},
                                                {"role": "user", "content": "B"}])
        telegram._record_join("wisp", 31, 32)
        asks, d_joined, real_join = [], threading.Event(), telegram._record_join

        def ask(name, history, request_id=""):
            asks.append((history[-1]["content"], request_id))
            if request_id == "telegram-wisp-30":
                d_joined.wait(1)                  # D gets ahead here if it is taken beside A's replay
                return "answer A", 0, True
            return "answer", 0

        def record_join(name, key, update_id):
            real_join(name, key, update_id)
            if update_id == 33:
                d_joined.set()

        with mock.patch.object(telegram, "_record_join", record_join):
            at_restart = self.services([[d]], ask, interject=lambda *_: False,
                                       until=lambda: not telegram._pending(telegram.load(), "wisp"))
        self.assertEqual(at_restart, [], "a message was left for the next start")
        self.assertEqual(asks, [("A", "telegram-wisp-30"), ("B", "telegram-wisp-31"), ("C", "telegram-wisp-32"),
                                ("D", "telegram-wisp-33")])
        self.assertEqual(telegram._requests(telegram.load(), "wisp"), {})

    def test_two_requests_replayed_at_a_restart_keep_their_messages_and_order(self):
        """Grok, review of the order fix: B joined A's replay instead of being replayed itself, so C, skipped as
        answered with B, came after the newer D."""
        self._two_open_requests_at_a_restart(b_joined_a=False)

    def test_a_follow_up_and_what_joined_it_keep_their_order_at_a_restart(self):
        """Codex, second review: B, too late for A's answer, was its follow-up when the service stopped; D joined A's
        replay, and B and D were answered before C."""
        self._two_open_requests_at_a_restart(b_joined_a=True)

    def _replay(self, plain, requests, fail=()):
        """One start with updates 30, 31, 32 (A, B, C) pending and `requests` stored ({head: (batch, joined)}). Returns
        what was asked, by text and request id. Nothing may be left for the next start."""
        self.pair()
        texts = {30: "A", 31: "B", 32: "C"}
        for mid, text in texts.items():
            telegram._take("wisp", _msg(ME, text, mid=mid))
        for key, (batch, joined) in requests.items():
            telegram._record_request("wisp", batch, [{"role": "user", "content": "\n\n".join(texts[i] for i in batch)}])
            for i in joined:
                telegram._record_join("wisp", key, i)
        self.assertEqual({30, 31, 32} - set(requests) - {i for b, j in requests.values() for i in b + j}, set(plain))
        asks, late = [], threading.Event()

        def ask(name, history, request_id=""):
            asks.append((history[-1]["content"], request_id))
            if len(asks) == 1:
                late.wait(0.5)                    # time for the others to join this one, where they are not held back
            if request_id in fail:
                raise telegram.TelegramError("no model")
            return "answer", 0, any(request_id == f"telegram-wisp-{k}" for k in requests)

        left = self.services([], ask, interject=lambda *_: False,
                             until=lambda: not telegram._pending(telegram.load(), "wisp"))
        self.assertEqual(left, [], "a message was left for the next start")
        return asks

    def test_a_request_behind_an_unrecorded_message_is_replayed_as_it_was(self):
        """Codex, third review: B's request [B, C] joined the replay of A, which had none: B's kept answer was given for
        other messages and C was left for the next start."""
        self.assertEqual(self._replay([30], {31: ([31, 32], [])}),
                         [("A", "telegram-wisp-30"), ("B\n\nC", "telegram-wisp-31")])

    def test_a_last_request_is_not_merged_into_the_message_before_it(self):
        """Codex, third review: C, with a kept answer, was run again under B's id."""
        self.assertEqual(self._replay([30, 31], {32: ([32], [])}),
                         [("A", "telegram-wisp-30"), ("B", "telegram-wisp-31"), ("C", "telegram-wisp-32")])

    def test_a_message_left_out_of_a_request_is_answered_in_its_place(self):
        """Codex, third review: C had joined A before the restart and B only joins it now: they were answered C, B."""
        self.assertEqual(self._replay([31], {30: ([30], [32])}),
                         [("A", "telegram-wisp-30"), ("B\n\nC", "telegram-wisp-31")])

    def test_a_refused_follow_up_counts_all_its_messages(self):
        """Codex, fourth review: a follow-up for [A, B, C] was refused and its notice spoke of one message."""
        self.assertEqual(self._replay([], {30: ([30, 31, 32], [])}, fail={"telegram-wisp-30"}),
                         [("A\n\nB\n\nC", "telegram-wisp-30")])
        said = [p["text"] for _, p in self.api.sent() if "no answer" in p["text"]]
        self.assertEqual(len(said), 1)
        self.assertIn("nor to the 2 message(s)", said[0])

    def test_a_refused_replay_says_what_it_leaves_unanswered_and_the_rest_goes_on(self):
        """Codex, second and third review: A's replay was refused; B, which had joined it, was done without a word, and
        C, joined to B, waited for the next start."""
        asks = self._replay([], {30: ([30], [31]), 31: ([31], [32])}, fail={"telegram-wisp-30"})
        self.assertEqual(asks, [("A", "telegram-wisp-30"), ("C", "telegram-wisp-32")])
        said = [p["text"] for _, p in self.api.sent() if "no answer" in p["text"]]
        self.assertEqual(len(said), 1)
        self.assertIn("nor to the 1 message(s)", said[0])

    def test_dispatch_returns_after_placement_while_the_reply_is_running(self):
        self.pair()
        prepared, asking, release = threading.Event(), threading.Event(), threading.Event()
        polled = threading.Event()
        returned = []

        def incoming_files(msg):
            polled.wait(1)
            prepared.set()
            return []

        def ask(name, history, request_id=""):
            asking.set()
            release.wait(4)
            return "answer", 0

        def next_batch():
            try:
                returned.append(prepared.is_set())
                polled.set()
                self.assertTrue(asking.wait(3))
                self.assertTrue(telegram._pending(telegram.load(), "wisp"))
            finally:
                release.set()
            return []

        with mock.patch.object(telegram, "incoming_files", incoming_files):
            self.services([[_msg(ME, "A", mid=30)], next_batch], ask,
                          until=lambda: not telegram._pending(telegram.load(), "wisp"))
        self.assertEqual(returned, [True])

    def test_an_update_whose_handler_keeps_failing_is_quarantined_after_three_starts(self):
        """Codex on de2191f: a handler that kept failing was retried at every start, forever."""
        self.pair()
        logged, tries = [], []

        def handle(chat, msg, update_id=None):
            tries.append(update_id)
            raise RuntimeError("this message breaks the handler")
        real_call = telegram.call
        with mock.patch.object(telegram.Chat, "handle", handle), mock.patch.object(telegram, "log", logged.append):
            for start in range(5):
                stop, batches = threading.Event(), [[_msg(ME, "boom", mid=77)]] if start == 0 else []

                def call(token, method, *a, batches=batches, stop=stop, **k):
                    if method != "getUpdates":
                        return real_call(token, method, *a, **k)
                    if not batches:
                        stop.set()
                        return []
                    return batches.pop(0)
                with mock.patch.object(telegram, "call", call):
                    telegram.poll("wisp", TOK["wisp"], stop)
                    time.sleep(0.3)
        self.assertEqual(tries, [77, 77, 77], "retried at every start")
        self.assertEqual(telegram.load().get("pending") or {}, {})
        self.assertIn("77", (telegram.load().get("quarantined") or {}).get("wisp") or {})
        self.assertTrue(any("FAILED" in l and "77" in l and "quarantine" in l for l in logged), logged)

    def test_restart_refusals_retry_the_same_pending_message(self):
        self.pair()
        self.upd(_msg(ME, "earlier", mid=19))
        previous = [dict(h) for h in self.chat.history]
        upd = _msg(ME, "hi", mid=20)
        telegram._take("wisp", upd)
        asks = []
        sent_before = len(self.api.sent())

        def ask(name, history, request_id=""):
            self.assertTrue(self.chat.mu.acquire(blocking=False))
            self.chat.mu.release()
            asks.append((request_id, [dict(h) for h in history]))
            if len(asks) <= 2:
                self.assertIn("20", telegram._pending(telegram.load(), name))
                raise telegram.TelegramError(core.RESTARTING_SAID)
            return "answer", 0, False

        real_thread = threading.Thread
        threads = []

        def thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            threads.append(worker)
            return worker

        with mock.patch.object(telegram, "ask_api", ask), \
                mock.patch.object(telegram, "RESTART_RETRY_S", 0), \
                mock.patch.object(telegram, "_done", wraps=telegram._done) as done, \
                mock.patch.object(telegram.threading, "Thread", side_effect=thread):
            telegram._dispatch("wisp", TOK["wisp"], self.chat, upd)
            threads[0].join(3)
            self.assertFalse(threads[0].is_alive())
            done.assert_called_once_with("wisp", 20)
        message = {"role": "user", "content": "hi"}
        self.assertEqual(asks, [("telegram-wisp-20", previous + [message])] * 3)
        self.assertEqual(self.chat.history, previous + [message, {"role": "assistant", "content": "answer"}])
        self.assertEqual([p["text"] for _, p in self.api.sent()[sent_before:]], ["answer"])
        self.assertEqual(telegram._pending(telegram.load(), "wisp"), {})
        self.assertIsNone(telegram._request("wisp", 20))

    def test_stopping_during_restart_retry_leaves_the_update_pending(self):
        self.pair()
        upd = _msg(ME, "hi", mid=20)
        telegram._take("wisp", upd)
        sent_before = len(self.api.sent())
        refused = threading.Event()
        result = []

        def ask(*args, **kwargs):
            refused.set()
            raise telegram.TelegramError(core.RESTARTING_SAID)

        with mock.patch.object(telegram, "ask_api", side_effect=ask) as asked, \
                mock.patch.object(telegram, "_done", wraps=telegram._done) as done:
            worker = threading.Thread(target=lambda: result.append(
                telegram.handle_update("wisp", TOK["wisp"], self.chat, upd)))
            worker.start()
            try:
                self.assertTrue(refused.wait(2))
            finally:
                self.chat.stop.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
            asked.assert_called_once()
            done.assert_not_called()
        self.assertEqual(result, ["pending"])
        self.assertEqual(telegram._pending(telegram.load(), "wisp"), {"20": upd})
        self.assertEqual(telegram._request("wisp", 20)["payload"], [{"role": "user", "content": "hi"}])
        self.assertEqual(len(self.api.sent()), sent_before)

    def test_api_failure_is_said_not_swallowed(self):
        self.pair()
        with mock.patch.object(telegram, "ask_api", side_effect=telegram.TelegramError("the API is not reachable")):
            self.upd(_msg(ME, "hi", mid=20))
        self.assertIn("(no answer: the API is not reachable)", self.api.sent()[-1][1]["text"])
        self.assertEqual(self.chat.history, [])                      # the failed turn is not kept

    # the operator, 2026-10-16: "When I send a message via telegram while the instance is still working on my previous
    # message, it should be injected immediately into it." Before, it waited on the chat's lock for the whole first
    # reply and got its own reply after it; the running reply never saw it.
    def _slow_reply(self, heard):
        """The first reply runs until released and says it heard `heard` of the messages sent meanwhile."""
        self.release, self.interjected = threading.Event(), []

        def ask(name, history, request_id=""):
            self.asked.append((name, [dict(h) for h in history]))
            if len(self.asked) == 1:
                self.release.wait(10)
                return "answer 1", heard
            return f"answer {len(self.asked)}", 0

        def interject(name, messages):
            self.interjected.append([m["content"] for m in messages])
            return True

        for p in (mock.patch.object(telegram, "ask_api", ask), mock.patch.object(telegram, "interject_api", interject)):
            p.start()
            self.addCleanup(p.stop)
        self.pair()
        first = threading.Thread(target=self.upd, args=(_msg(ME, "check my calendar", mid=40),))
        first.start()
        for _ in range(100):
            if self.asked:
                break
            time.sleep(0.02)
        return first

    def test_a_message_during_a_reply_joins_it_instead_of_waiting(self):
        first = self._slow_reply(heard=1)
        t0 = time.monotonic()
        self.upd(_msg(ME, "and skip Friday", mid=41))                 # returns at once: it does not wait
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(self.interjected, [["check my calendar", "and skip Friday"]])   # the conversation's key
        self.release.set()
        first.join(10)
        self.assertEqual(len(self.asked), 1)                          # one reply covered both: none answered twice
        self.assertEqual([h["content"] for h in self.chat.history],
                         ["check my calendar", "and skip Friday", "answer 1"])
        self.assertEqual([p["text"] for _, p in self.api.sent(TOK["wisp"])][-1:], ["answer 1"])
        self.assertIsNone(self.chat.inflight)

    def test_a_message_the_reply_did_not_hear_is_answered_straight_after(self):
        first = self._slow_reply(heard=0)                             # too late for it, or an old agent
        self.upd(_msg(ME, "and skip Friday", mid=41))
        self.upd(_msg(ME, "and Monday", mid=42))
        self.release.set()
        first.join(10)
        self.assertEqual(len(self.asked), 2)
        self.assertEqual([h["content"] for h in self.asked[1][1]],
                         ["check my calendar", "answer 1", "and skip Friday\n\nand Monday"])
        self.assertEqual([p["text"] for _, p in self.api.sent(TOK["wisp"])][-2:], ["answer 1", "answer 2"])
        self.assertIsNone(self.chat.inflight)

    def test_new_during_a_reply_does_not_pull_the_conversation_from_under_it(self):
        first = self._slow_reply(heard=0)
        self.upd(_msg(ME, "/new", mid=41))
        self.assertIn("still replying", self.api.sent()[-1][1]["text"])
        self.release.set()
        first.join(10)
        self.assertEqual([h["content"] for h in self.chat.history], ["check my calendar", "answer 1"])

    def test_instances_messages_arrive_from_their_own_bot_and_a_reply_answers_the_question(self):
        self.pair()
        self.assertEqual(telegram.forward_new(), 0)                  # first run: from now on, no backlog
        inbox = self.sup / "operator-inbox"
        inbox.mkdir()
        for who, kind, text, alert in (("wisp", "question", "Notify once or every time?", "telegram"),
                                       ("kiln", "note", "no bot", "telegram"),
                                       ("wisp", "note", "routed to the web UI", "web")):
            path = inbox / f"20991231-235959-0000{len(text):02d}-from-{who}.md"
            path.write_text(f"From: {who}\nKind: {kind}\n\n{text}\n")
            messages.record(self.sup, path, who, "operator", kind, datetime(2099, 12, 31, 23, 59, 59), text,
                            alert=(alert, "test"))
        # kiln has no bot: skipped, not stuck; wisp's note was routed to the web (channel.py): not sent here
        self.assertEqual(telegram.forward_new(), 1)
        self.assertNotIn("routed to the web UI", [p["text"] for _, p in self.api.sent(TOK["wisp"])])
        (tok, p), = self.api.sent(TOK["wisp"])[-1:]
        self.assertEqual(p["chat_id"], 42)
        self.assertEqual(p["text"], "❓ <b>Question</b>\n\nNotify once or every time?")   # its own bot: no "from wisp"
        self.assertEqual(telegram.forward_new(), 0)                  # sent once
        mid = self.api.next_id
        shown = "❓ Question\n\nNotify once or every time?"     # Telegram quotes the rendered text
        self.upd(_msg(ME, "Once.", mid=30, reply_to={"message_id": mid, "text": shown}))
        self.assertTrue(self.asked[-1][1][-1]["content"].startswith("> ❓ Question"))
        left = sorted(p.read_text() for p in inbox.glob("*-from-wisp.md"))
        self.assertEqual(len(left), 1)                               # the question, answered, is archived
        self.assertIn("routed to the web UI", left[0])                # the note stays

    def test_a_failed_forward_is_retried(self):
        self.pair()
        telegram.forward_new()
        inbox = self.sup / "operator-inbox"
        inbox.mkdir()
        path = inbox / "20991231-235959-000001-from-wisp.md"
        path.write_text("x")
        messages.record(self.sup, path, "wisp", "operator", "note", datetime(2099, 12, 31, 23, 59, 59), "later",
                        alert=("telegram", "test"))
        self.api.fail.add("sendMessage")
        self.assertEqual(telegram.forward_new(), 0)
        self.api.fail.clear()
        self.assertEqual(telegram.forward_new(), 1)
        self.assertEqual(self.api.sent(TOK["wisp"])[-1][1]["text"], "later")   # a note is just its text, no "📝 Note from wisp" header

    def test_a_message_logged_after_a_later_stamped_one_is_still_forwarded(self):
        """Codex review 2026-10-20: forward_new skipped every row stamped before the last one it sent — but a message is
        stamped before it is logged, so of two sent at once the earlier-stamped one can be logged second, and was lost."""
        self.pair()
        telegram.forward_new()
        inbox = self.sup / "operator-inbox"
        inbox.mkdir()
        for k, (at, text) in enumerate(((datetime(2099, 12, 31, 23, 59, 59), "stamped second, logged first"),
                                        (datetime(2099, 12, 31, 23, 59, 58), "stamped first, logged second"))):
            path = inbox / f"2099123{k}-from-wisp.md"
            path.write_text("x")
            messages.record(self.sup, path, "wisp", "operator", "note", at, text, alert=("telegram", "test"))
            self.assertEqual(telegram.forward_new(), 1)
            self.assertEqual(self.api.sent(TOK["wisp"])[-1][1]["text"], text)

    def test_the_older_timestamp_cursor_resumes_where_it_was(self):
        """A state saved before the log offsets (sent_cursor "ts|file") resumes at the first row logged after it."""
        self.pair()
        inbox = self.sup / "operator-inbox"
        inbox.mkdir()
        for k, text in enumerate(("sent before", "not yet sent")):
            path = inbox / f"2099123{k}-from-wisp.md"
            path.write_text("x")
            messages.record(self.sup, path, "wisp", "operator", "note", datetime(2099, 12, 31, 23, 59, k), text,
                            alert=("telegram", "test"))
        telegram.update(lambda s: (s.pop("sent_offset", None),
                                   s.__setitem__("sent_cursor", "2099-12-31T23:59:00|20991230-from-wisp.md")))
        self.assertEqual(telegram.forward_new(), 1)
        self.assertEqual(self.api.sent(TOK["wisp"])[-1][1]["text"], "not yet sent")
        self.assertNotIn("sent_cursor", telegram.load())

    def test_commands(self):
        self.pair()
        with mock.patch("supervisor.autonomy.start_wake", return_value="started a cycle for wisp"):
            self.upd(_msg(ME, "/wake", mid=40))
        self.assertEqual(self.api.sent()[-1][1]["text"], "started a cycle for wisp")
        with mock.patch("supervisor.dashboard.instance_state", return_value={
                "state": "idle", "since": "", "doing": "", "goal": "", "next_wake": "21:30", "calls_today": 3,
                "usd_today": 0.12}):
            self.upd(_msg(ME, "/status", mid=41))
        self.assertIn("next wake 21:30", self.api.sent()[-1][1]["text"])
        self.assertEqual(self.asked, [])                              # commands are not conversation turns

    def test_the_token_never_reaches_an_error_or_log(self):
        with mock.patch.object(telegram, "API_BASE", "http://127.0.0.1:9"):   # nothing listens there
            with self.assertRaises(telegram.TelegramError) as ctx:
                telegram.call(TOK["wisp"], "getMe", http_timeout=2)
        self.assertNotIn("wisp-secret", str(ctx.exception))
        with self.assertRaises(telegram.TelegramError) as ctx:
            telegram.call("999:bad", "getMe")
        self.assertNotIn("999:bad", str(ctx.exception))

    def test_long_answers_are_split(self):
        ids = telegram.send(TOK["wisp"], 42, "x" * (telegram.MAX_TEXT * 2 + 10))
        self.assertEqual(len(ids), 3)
        self.assertTrue(all(len(p["text"]) <= telegram.MAX_TEXT for _, p in self.api.sent()))

    def test_markdown_arrives_formatted_and_a_refused_part_as_plain_text(self):
        """the operator, 2026-10-13: "It currently is raw markdown"."""
        telegram.send(TOK["wisp"], 42, "**Done**: `a < b` — see [PR](https://x.org/p?a=1&b=2)")
        (_, p), = self.api.sent()
        self.assertEqual(p["parse_mode"], "HTML")
        self.assertEqual(p["text"], '<b>Done</b>: <code>a &lt; b</code> — see <a href="https://x.org/p?a=1&amp;b=2">PR</a>')
        self.api.reject_html = True
        telegram.send(TOK["wisp"], 42, "**odd** text")
        last = self.api.sent()[-1][1]
        self.assertNotIn("parse_mode", last)                     # sent again, plain: never lost
        self.assertEqual(last["text"], "**odd** text")


    def test_token_command_checks_with_telegram_before_saving(self):
        saved = {}
        with mock.patch("supervisor.telegram.set_secret_env", lambda k, v: saved.update({k: v})), \
                mock.patch("sys.stdin", io.StringIO("999:bad\n")), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(telegram.command("token", "wisp"), 1)
        self.assertEqual(saved, {})
        self.assertIn("not saved", out.getvalue())
        with mock.patch("supervisor.telegram.set_secret_env", lambda k, v: saved.update({k: v})), \
                mock.patch("sys.stdin", io.StringIO(TOK["wisp"] + "\n")), mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(telegram.command("token", "wisp"), 0)
        self.assertEqual(saved, {"TELEGRAM_TOKEN_WISP": TOK["wisp"]})


class ReplyIdentityTest(unittest.TestCase):
    def test_forwarded_message_text_omits_attachment_paths(self):
        """Bug: Telegram forwarded the file list in the text as well as sending the files."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "picture.png"
            path.write_bytes(b"image")
            atts = [{"name": path.name, "path": str(path), "bytes": 5}]
            for words, kind, expected in (("See this.", "question", "❓ **Question**\n\nSee this."),
                                          ("", "note", "(a file)")):
                with self.subTest(words=words):
                    state = {"sent_offset": 0}
                    row = {"from": "wisp", "to": "operator", "alert": "telegram", "file": "stable.md",
                           "kind": kind, "text": (words + messages.attachment_lines(atts, "path")).strip(),
                           "attachments": atts}
                    with mock.patch.object(telegram, "load", return_value=state), \
                         mock.patch.object(telegram, "paired_id", return_value=42), \
                         mock.patch.object(telegram, "update", side_effect=lambda f: f(state)), \
                         mock.patch.object(messages, "appended", return_value=([(row, 100)], 100)), \
                         mock.patch.object(telegram, "send", return_value=[101]) as send, \
                         mock.patch.object(telegram, "send_file") as send_file, \
                         mock.patch.object(pushes, "digest", return_value=0):
                        self.assertEqual(telegram.forward_new(TOK), 1)
                    send.assert_called_once_with(TOK["wisp"], 42, expected)
                    send_file.assert_called_once_with(TOK["wisp"], 42, path.name, b"image", 101)

    def test_every_forwarded_part_names_its_message(self):
        state = {"sent_offset": 0}
        row = {"from": "wisp", "to": "operator", "alert": "telegram", "file": "stable.md", "text": "Keep?"}
        with mock.patch.object(telegram, "load", return_value=state), \
             mock.patch.object(telegram, "paired_id", return_value=42), \
             mock.patch.object(telegram, "update", side_effect=lambda f: f(state)), \
             mock.patch.object(messages, "appended", return_value=([(row, 100)], 100)), \
             mock.patch.object(telegram, "send", return_value=[101, 102]), \
             mock.patch.object(pushes, "digest", return_value=0):
            self.assertEqual(telegram.forward_new(TOK), 1)
        self.assertEqual(state["replies"], {"wisp:101": "stable.md", "wisp:102": "stable.md"})

    def test_reply_to_forwarded_message_records_identity_without_network(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "SUP_DIR", Path(tmp)):
            row = {"file": "stable.md", "from": "wisp", "to": "operator", "text": "Keep?",
                   "ts": datetime.now().isoformat()}
            (Path(tmp) / "messages.jsonl").write_text(json.dumps(row) + "\n")
            with mock.patch.object(telegram, "load", return_value={"replies": {"wisp:101": "stable.md"}}), \
                 mock.patch.object(telegram, "answer_question"), \
                 mock.patch.object(telegram.Chat, "_converse", return_value=True):
                chat = telegram.Chat("wisp", TOK["wisp"])
                chat.handle(_msg(ME, "Yes", mid=102, reply_to={"message_id": 101, "text": "Keep?"})["message"])
            self.assertEqual(reply_links.records()[0]["in_reply_to"], "stable.md")
            self.assertEqual(reply_links.records()[0]["client"], "telegram")


class MarkdownTest(unittest.TestCase):
    def test_table_separators_alone_are_text(self):
        self.assertEqual(telegram.to_html("|---|\n|---|"), "|---|\n|---|")

    def test_blocks(self):
        md = ("## Findings\n\n- first\n  - nested *it*\n- [x] done\n\n> quoted **b**\n> two\n\n"
              "| model | success |\n|---|---:|\n| mimo | 86% |\n\n```python\nif a < b:\n    x = '<ok>'\n```\n---")
        out = telegram.to_html(md)
        self.assertIn("<b>Findings</b>", out)
        self.assertIn("• first\n  • nested <i>it</i>\n• ☑ done", out)
        self.assertIn("<blockquote>quoted <b>b</b>\ntwo</blockquote>", out)
        self.assertIn("<pre>model  success\nmimo   86%</pre>", out)
        self.assertIn('<pre><code class="language-python">if a &lt; b:\n    x = \'&lt;ok&gt;\'</code></pre>', out)
        self.assertTrue(out.endswith("──────────"))

    def test_text_that_only_looks_like_markup_is_left_alone(self):
        self.assertEqual(telegram.to_html("snake_case_name, 2*3*4 and <tag> & co"),
                         "snake_case_name, 2*3*4 and &lt;tag&gt; &amp; co")
        self.assertEqual(telegram.to_html("`**not bold**`"), "<code>**not bold**</code>")

    def test_a_code_block_cut_by_the_split_is_closed_and_reopened(self):
        parts = telegram.split_markdown("```py\n" + "line\n" * 800 + "```", 1000)
        self.assertGreater(len(parts), 3)
        for p in parts:
            self.assertEqual(p.count("```") % 2, 0, p[:40])
            self.assertTrue(p.startswith("```py"))
            self.assertIn('<code class="language-py">', telegram.to_html(p))


class ToldTheyCanReachOperatorTest(unittest.TestCase):
    """the operator, 2026-10-13: "ensure that the instances know they can contact me via telegram"."""

    def test_send_message_names_the_bot_only_when_it_works(self):
        from supervisor import broker
        b = broker.Broker.__new__(broker.Broker)
        b.name, b.disabled, b.grants_allowed = "wisp", set(), False
        b.as_of = None
        b._orders_line = lambda: ""   # the standing orders' own block: test_orders
        from supervisor import channel
        with mock.patch.object(telegram, "reachable", return_value="@SampleAssistantBot"), \
                mock.patch.object(channel, "route", return_value=("telegram", "the operator last wrote to wisp there")):
            spec = next(t for t in b.tool_specs() if t["function"]["name"] == "send_message")
        self.assertIn("Your own Telegram bot is @SampleAssistantBot", spec["function"]["description"])
        self.assertIn("routes device notifications to them on Telegram (the operator last wrote to wisp there)",
                      spec["function"]["description"])
        self.assertNotIn("@SampleAssistantBot", broker.SPECS["send_message"]["function"]["description"])   # not shared
        with mock.patch.object(telegram, "reachable", return_value=""), \
                mock.patch.object(channel, "route", return_value=("web", "the operator set it for wisp")):
            spec = next(t for t in b.tool_specs() if t["function"]["name"] == "send_message")
        self.assertNotIn("Telegram bot", spec["function"]["description"])
        self.assertIn("routes device notifications to them in the web UI (the operator set it for wisp)", spec["function"]["description"])

    def test_a_bot_does_not_make_the_instance_think_its_messages_go_to_telegram(self):
        """The bug (2026-10-20): with a bot set up, send_message said every message to the operator reached them "at
        once on their phone, on Telegram" — even for an instance the operator wants to hear from in the web UI."""
        from supervisor import broker, channel
        b = broker.Broker.__new__(broker.Broker)
        b.name, b.disabled, b.grants_allowed = "wisp", set(), False
        b.as_of = None
        b._orders_line = lambda: ""   # the standing orders' own block: test_orders
        with mock.patch.object(telegram, "reachable", return_value="@SampleAssistantBot"), \
                mock.patch.object(channel, "route", return_value=("web", "the operator set it for wisp")):
            text = next(t for t in b.tool_specs() if t["function"]["name"] == "send_message")["function"]["description"]
        self.assertNotIn("at once on their phone, on Telegram", text)
        self.assertIn("in the web UI", text)

    def test_reachable_needs_token_bot_pairing_and_the_service(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-tg-"))
        self.addCleanup(shutil.rmtree, sup, True)
        env = {telegram.token_key("wisp"): TOK["wisp"]}
        with mock.patch.object(telegram, "SUP_DIR", sup), mock.patch.object(telegram, "secrets_env", lambda: env), \
                mock.patch("supervisor.version.service", return_value={"pid": 1}) as svc:
            self.assertEqual(telegram.reachable("wisp"), "")              # no bot name, not paired
            telegram.remember_bot("wisp", "SampleAssistantBot")
            self.assertEqual(telegram.reachable("wisp"), "")              # not paired
            telegram.update(lambda s: s.__setitem__("paired", {"user_id": 42}))
            self.assertEqual(telegram.reachable("wisp"), "@SampleAssistantBot")
            self.assertEqual(telegram.reachable("shaft"), "")             # no token for shaft here
            svc.return_value = None
            self.assertEqual(telegram.reachable("wisp"), "")              # service down


if __name__ == "__main__":
    unittest.main()
