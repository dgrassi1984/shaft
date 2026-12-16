"""Contacts app contract and polling, with real link state and a mailbox in process."""
from contextlib import closing, contextmanager, nullcontext, redirect_stderr, redirect_stdout
import fcntl
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from supervisor import app_api, autonomy, contacts, contacts_link, contacts_setup, core, docs, watch, web
from supervisor.__main__ import main
from supervisor.contacts_link import ContactsLink
from supervisor.contacts_wire import b64, dump, load, seq_bytes
from supervisor.tests.contacts_relay import Mailbox
from supervisor.tests.test_app_api import write_or_check_fixtures
from supervisor.tests.contacts_worker import keep_worker
from supervisor.tests.test_contacts_link import contacts_python

ORIGIN = "https://mailbox.example"
HOST = "server.example"
OPERATOR = "operator@example.com"
PREFIX = "/app/v1/contacts"
TOPIC = {"id": "01234567", "name": "Example topic", "note": "Example note", "on": True, "documents": []}
FIELDS = {"name": "Example contact", "instance": "example", "topics": [
    {key: value for key, value in TOPIC.items() if key != "id"}
]}
NOW = 1796893200
KEY = b64(bytes(32))


def setUpModule():
    keep_worker(contacts_python(), unittest.addModuleCleanup)


def example_link(origin=ORIGIN, **fields):
    value = {"v": 1, "r": origin, "c": b64(bytes(24)), "t": KEY, "k": KEY, **fields}
    return "shaft://invite#" + b64(dump(value))


class ContactAppCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path.cwd())))
        self.sup = self.root / "server"
        self.instances = self.root / "agents"
        (self.instances / "example" / "shaft").mkdir(parents=True)
        (self.instances / "example" / ".git").touch()
        self.enterContext(patch.object(core, "secrets_env", return_value={}))
        self.enterContext(patch.object(core, "read_secrets", return_value={}))
        for obj, attr, value in (
            (core, "SUP_DIR", self.sup), (core, "INSTANCES", self.instances),
            (web, "SUP_DIR", self.sup), (web, "LOCAL", False),
        ):
            self.enterContext(patch.object(obj, attr, value))
        self.enterContext(patch.object(web, "allowed_logins", return_value={OPERATOR}))
        self.enterContext(patch.object(web, "allowed_hosts", return_value={HOST}))
        self.enterContext(patch.object(web, "url", return_value="https://" + HOST))
        self.enterContext(patch.object(contacts, "ready", return_value=True))
        self.start_tick = contacts.tick
        self.screen_tick = self.enterContext(patch.object(contacts, "tick", return_value=False))
        link = web.new_pairing("test app")
        request = web.Request("POST", "/app/v1/pair", self.headers(),
                              dump({"link": link, "platform": "ios"}))
        response = web.respond(request)
        self.assertEqual(response.status, 200, response.body)
        credentials = json.loads(response.body)
        self.bearer = f"{credentials['device']}.{credentials['secret']}"

    @staticmethod
    def headers():
        return {"host": HOST, "tailscale-user-login": OPERATOR}

    def request(self, suffix="", data=None, *, status=200, method=None, headers=None, auth=True):
        headers = self.headers() | ({"authorization": "Bearer " + self.bearer} if auth else {}) | (headers or {})
        response = web.respond(web.Request(method or ("POST" if data is not None else "GET"), PREFIX + suffix,
                                           headers, dump(data) if data is not None else b""))
        self.assertEqual(response.status, status, response.body)
        return response

    def request_json(self, *args, **kwargs):
        return json.loads(self.request(*args, **kwargs).body)

    def refusal(self, suffix, data, status=409, code="refused"):
        reply = self.request_json(suffix, data, status=status)["error"]
        self.assertEqual(reply["code"], code)
        self.assertTrue(reply["message"])
        return reply["message"]

    @contextmanager
    def locked_database(self, release=None):
        """Hold the link database as a WAL recovery does, so even a reader is refused; for `release` seconds, or throughout."""
        db = sqlite3.connect(contacts._dir() / "links.db", isolation_level=None, check_same_thread=False)
        timer = threading.Timer(release, db.close) if release else None
        try:
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.execute("BEGIN EXCLUSIVE")
            db.execute("COMMIT")
            if timer:
                timer.start()
            yield
        finally:
            if timer:
                timer.join()
            db.close()

    def seed(self, state, *, ident="0123456789abcdef", side="invited", pairing=None, reason=None, blocked=False,
             channel=None):
        channel = channel or b64(bytes.fromhex(ident).ljust(24, b"\0"))
        with contacts._store() as data:
            data["contacts"][ident] = {**FIELDS, "topics": [TOPIC], "id": ident, "side": side, "mailbox": ORIGIN,
                                       "created_at": NOW, "blocked": blocked, "level": "approve", "revision": 0}
        with contacts._link()._db() as db, db:
            db.execute("INSERT INTO channels(handle, channel, origin, side, state, reason, pairing) VALUES (?,?,?,?,?,?,?)",
                       (ident, channel, ORIGIN, "a" if side == "invited" else "b", state, reason, dump(pairing or {})))
        return ident


class Routes(ContactAppCase):
    def test_auth_etag_and_route_scope(self):
        self.assertEqual(self.request_json(status=401, auth=False)["error"]["code"], "unpaired")
        self.request(status=403, headers={"tailscale-user-login": "other@example.com"})
        self.request(status=403, headers={"host": "other.example"})
        self.request("/mailbox", {}, status=404)
        self.request("/setup", status=405)
        response = self.request()
        self.assertEqual(json.loads(response.body)["contacts"], [])
        self.request(status=304, headers={"if-none-match": response.headers["ETag"]})

    def test_setup_survives_reload_excludes_second_install_and_reports_failure(self):
        entered, release = threading.Event(), threading.Event()

        def install():
            entered.set()
            release.wait(2)
            raise RuntimeError("sensitive installer text")

        with patch.object(contacts, "ready", return_value=False), patch.object(contacts_setup, "setup", side_effect=install) as setup:
            try:
                self.assertTrue(self.request_json("/setup", method="POST")["setting_up"])
                self.assertTrue(entered.wait(2))
                self.assertTrue(self.request_json()["setting_up"])
                self.assertTrue(self.request_json("/setup", {})["setting_up"])
                self.assertEqual(setup.call_count, 1)
            finally:
                release.set()
                thread = next((t for t in threading.enumerate() if t.name == "contacts-setup"), None)
                if thread:
                    thread.join(2)
            reply = self.request_json()
            self.assertFalse(reply["ready"])
            self.assertFalse(reply["setting_up"])
            self.assertIn("Could not install", reply["problem"])
            self.assertNotIn("sensitive installer text", (self.sup / "supervisor.log").read_text())

    def test_refusals_and_open_without_contacting_mailbox(self):
        with patch.object(ContactsLink, "_request", side_effect=AssertionError("network")):
            for origin in ("http://127.0.0.1", "https://127.0.0.1", "https://[::1]", "https://192.168.1.1",
                           "https://[::ffff:127.0.0.1]", "https://10.0.0.1", "https://169.254.169.254"):
                with self.subTest(origin=origin):
                    self.refusal("/open", {"link": example_link(origin)})
                    self.refusal("/accept", {**FIELDS, "link": example_link(origin)})
            self.refusal("/open", {"link": example_link(n="x" * 61)})
            self.refusal("/open", {"link": "invalid"})
            self.refusal("/invite", FIELDS)
            self.refusal("/invite", {**FIELDS, "instance": "missing"})
            self.refusal("/accept", {**FIELDS, "instance": "missing", "link": example_link()})
            self.refusal("/accept", {**FIELDS, "name": "", "link": example_link()})
            self.refusal("/accept", {**FIELDS, "topics": [{"name": "Too long", "note": "x" * 4001}], "link": example_link()})
            self.refusal("/stop", {"stopped": 1})
            self.refusal("/0123456789abcdef/confirm", {"same": False})
            self.refusal("/0123456789abcdef/edit", {"name": "Example"})
            self.refusal("/0123456789abcdef/block", {})
            self.refusal("/0123456789abcdef/unblock", {})
            self.refusal("/0123456789abcdef/remove", {})
            reply = self.request_json("/open", {"link": example_link(n="Example introduction")})
            self.assertEqual(reply["invitation"], {"from": "Example introduction", "mailbox": ORIGIN})
            self.assertEqual(self.request_json("/open", {"link": example_link()})["invitation"]["from"], None)

    def test_invite_literals_check_embedded_ipv4(self):
        for ip in ("64:ff9b::a00:1", "::a00:1", "2002:a00:1::", "2001:0:808:808:0:ffff:f5ff:fffe"):
            with self.subTest(ip=ip):
                self.refusal("/open", {"link": example_link(f"https://[{ip}]")})
        origin = "https://[64:ff9b::808:808]"
        opened = self.request_json("/open", {"link": example_link(origin)})["invitation"]
        self.assertEqual(opened["mailbox"], origin)

    def test_open_cleans_the_introduction_name(self):
        for raw, clean in (("  A\n\t \u202eB\u200b\u034f\u00a0C  ", "A B C"), ("\u200b\n", None)):
            with self.subTest(raw=raw):
                opened = self.request_json("/open", {"link": example_link(n=raw)})["invitation"]
                self.assertEqual(opened["from"], clean)

    def test_block_retries_a_busy_snapshot(self):
        ident = self.seed("active")
        with self.locked_database(release=0.2):
            row = self.request_json(f"/{ident}/block", {})["contact"]
        self.assertEqual(row["state"], "blocked")

    def test_a_wal_under_recovery_does_not_fail_the_listing(self):
        """v0.149.0: two readers opening the file together got SQLITE_BUSY_RECOVERY, an extended code, and a 500."""
        ident = self.seed("active")
        self.request_json()
        busy = sqlite3.OperationalError("database is locked")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_RECOVERY
        connect, refused = sqlite3.connect, []

        def open_database(database, *args, **kwargs):
            if "links.db?mode=ro" in str(database):
                refused.append(database)
                raise busy
            return connect(database, *args, **kwargs)

        with patch.object(contacts.sqlite3, "connect", side_effect=open_database):
            rows = self.request_json()["contacts"]
        self.assertTrue(refused)
        self.assertEqual([(row["id"], row["state"]) for row in rows], [(ident, "active")])

    def test_a_locked_database_is_never_read_as_ended(self):
        ident = self.seed("active")
        with self.locked_database():
            self.assertEqual(self.request_json(status=409)["error"]["code"], "refused")   # nothing read yet
        self.assertEqual(self.request_json()["contacts"][0]["state"], "active")
        with self.locked_database():
            self.assertEqual(self.request_json()["contacts"][0]["state"], "active")       # the last one read
            with patch.object(contacts, "_step") as step, patch.object(core, "log") as log:
                contacts._run_pass(interactive=False)
            step.assert_not_called()
            log.assert_not_called()
            before = contacts._data()["contacts"][ident]
            with patch.object(core, "log") as log:
                contacts._step(before, NOW)
            log.assert_not_called()
            self.assertEqual(contacts._data()["contacts"][ident], before)

    def test_edit_block_stop_and_file_modes_through_cli(self):
        ident = self.seed("active")
        edited = self.request_json(f"/{ident}/edit", {"name": "New example label"})
        self.assertEqual(edited["contact"]["name"], "New example label")
        self.assertEqual(edited["contact"]["topics"], [TOPIC])
        self.refusal(f"/{ident}/edit", {"instance": "missing"})
        self.assertEqual(self.request_json(f"/{ident}/block", {})["contact"]["state"], "blocked")
        self.refusal(f"/{ident}/block", {})
        self.assertEqual(self.request_json(f"/{ident}/unblock", {})["contact"]["state"], "active")
        self.refusal(f"/{ident}/unblock", {})
        self.refusal(f"/{ident}/confirm", {"same": False})
        self.assertTrue(self.request_json("/stop", {"stopped": True})["stopped"])
        self.assertFalse(self.request_json("/stop", {"stopped": False})["stopped"])
        self.write_doc("hidden-path.md", "Copy marker")
        self.request_json(f"/{ident}/topics", {"name": "On topic", "note": "Note marker",
                                              "documents": [{"path": "hidden-path.md"}]})
        self.request_json(f"/{ident}/topics", {"name": "Off topic", "on": False})

        with patch("sys.stdin", io.StringIO(KEY + "\n")), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(main(["contacts", "mailbox", "set", ORIGIN]), 0)
            self.assertEqual(main(["contacts", "stop"]), 0)
            self.assertEqual(main(["contacts"]), 0)
            self.assertEqual(main(["contacts", "resume"]), 0)
        self.assertIn(ident, out.getvalue())
        self.assertIn("'On topic'  (1 documents)", out.getvalue())
        for hidden in (KEY, "Off topic", "Note marker", "Copy marker", "hidden-path.md"):
            self.assertNotIn(hidden, out.getvalue())
        self.assertTrue(self.request_json()["can_invite"])
        folder = self.sup / "contacts"
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        with contacts._link()._db():
            for path in folder.iterdir():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path.name)
        self.assertEqual(main(["contacts", "mailbox", "off"]), 0)
        self.assertFalse(self.request_json()["can_invite"])

    def test_listing_with_another_process_holding_link_lock(self):
        ident = self.seed("pairing", pairing={"epoch": KEY})
        lock = str(self.sup / "contacts" / "links.db.lock")
        program = ("import fcntl, select, sys\n"
                   "with open(sys.argv[1]) as lock:\n"
                   " fcntl.flock(lock, fcntl.LOCK_EX)\n"
                   " print('locked', flush=True)\n"
                   " select.select([sys.stdin], [], [], 2)\n")
        with subprocess.Popen([sys.executable, "-IB", "-c", program, lock], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as child:
            try:
                self.assertEqual(child.stdout.readline(), b"locked\n")
                row = self.request_json()["contacts"][0]
                self.assertEqual((row["id"], row["state"], row["code"]), (ident, "compare", "922774"))
                self.screen_tick.assert_called_once_with(interactive=True)
                with patch.object(contacts, "PRESS_WAIT", 0.1):
                    self.refusal(f"/{ident}/confirm", {"same": True})
                self.assertIsNone(child.poll())
            finally:
                child.stdin.close()

    def write_doc(self, path, text):
        target = self.instances / "example" / "notes" / "docs" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def test_topic_documents_and_instance_change(self):
        ident = self.seed("active")
        base = f"/{ident}/topics"
        path = self.write_doc("plan.md", "shared plan")
        old_sha = docs.sha(path.read_bytes())
        topic = self.request_json(base, {"name": "Plans", "documents": [{"path": "notes/docs/plan.md"}]})
        topic = topic["contact"]["topics"][-1]
        self.assertEqual(topic["documents"][0]["state"], "current")
        route = f"{base}/{topic['id']}"
        view = route + "/document?path=plan.md"
        path.write_text("new plan")
        with patch.object(docs, "sha", wraps=docs.sha) as digest:
            for _ in range(2):
                self.assertEqual(self.request_json()["contacts"][0]["topics"][-1]["documents"][0]["state"], "changed")
            digest.assert_called_once()
        self.refusal(route + "/share", {"path": "plan.md", "sha": old_sha}, code="changed")
        self.request_json(route, {"documents": [{"path": "plan.md"}]})
        detail = self.request_json(view)
        self.assertEqual((detail["text"], detail["state"], detail["now"]), ("shared plan", "changed", "new plan"))
        self.request_json(route + "/share", {"path": "plan.md", "sha": docs.sha(path.read_bytes())})
        path.unlink()
        detail = self.request_json(view)
        self.assertEqual((detail["text"], detail["state"], detail["now"]), ("new plan", "missing", None))
        path.write_text("still present under deleted instance")
        (self.instances / "example" / "shaft").rmdir()
        self.assertEqual(self.request_json(view)["state"], "missing")
        (self.instances / "another" / "shaft").mkdir(parents=True)
        edited = self.request_json(f"/{ident}/edit", {"instance": "another"})["contact"]
        self.assertTrue(edited["topics"][0]["on"])
        self.assertFalse(edited["topics"][1]["on"])
        self.assertEqual(edited["topics"][1]["documents"], [])
        self.assertEqual(self.refusal(route + "/share", {"path": "plan.md", "sha": old_sha}),
                         "This document is no longer shared on the topic.")
        self.assertNotIn("new plan", (contacts._dir() / "operator.json").read_text())

    def test_share_cannot_restore_a_removed_path(self):
        ident = self.seed("active")
        path = self.write_doc("plan.md", "shared plan")
        route = f"/{ident}/topics/{TOPIC['id']}"
        self.request_json(route, {"documents": [{"path": "plan.md"}]})
        path.write_text("reviewed plan")
        self.request_json(route, {"documents": []})
        self.assertEqual(self.refusal(route + "/share", {"path": "plan.md", "sha": docs.sha(path.read_bytes())}),
                         "This document is no longer shared on the topic.")
        self.assertEqual(self.request_json()["contacts"][0]["topics"][0]["documents"], [])

    def test_shared_copy_limit_includes_disabled_topics_and_refreshes(self):
        ident = self.seed("active")
        base = f"/{ident}/topics"
        path = self.write_doc("large.md", "x" * 150_000)
        for name in ("One", "Two"):
            result = self.request_json(base, {"name": name, "on": False,
                                              "documents": [{"path": "large.md", "follow": True}]})
        tid = result["contact"]["topics"][-1]["id"]
        path.write_text("x" * 150_001)
        self.assertIn("300,000", self.refusal(base, {"name": "Three", "on": False,
                                                   "documents": [{"path": "large.md"}]}))
        self.assertIn("300,000", self.refusal(f"{base}/{tid}/share",
                                             {"path": "large.md", "sha": docs.sha(path.read_bytes())}))
        self.request_json("/stop", {"stopped": True})
        contacts._run_pass(interactive=False)
        copy = self.request_json(f"{base}/{tid}/document?path=large.md")
        self.assertEqual((copy["state"], len(copy["text"])), ("changed", 150_000))

    def test_topic_paths_and_limits(self):
        ident = self.seed("active")
        base = f"/{ident}/topics"
        path = self.write_doc("plain.md", "safe")
        (path.parent / "link.md").symlink_to(path)
        (path.parent / "folder").symlink_to(path.parent, target_is_directory=True)
        os.link(path, path.parent / "hard.md")
        for unsafe in ("../plain.md", str(path), "dir/../plain.md", "a\n/b.md", "link.md", "folder/plain.md", "hard.md"):
            self.refusal(base, {"name": "Unsafe", "documents": [{"path": unsafe}]})
        self.write_doc("large.md", "a" * (docs.MAX_BYTES + 1))
        self.assertIn("256 KB", self.refusal(base, {"name": "Large", "documents": [{"path": "large.md"}]}))
        self.write_doc("long.md", "a" * 100_001)
        body = {"name": "Long", "note": "123", "documents": [{"path": "long.md"}]}
        self.assertIn("by 16", self.refusal(base, body))  # includes the existing topic's note
        self.request_json(base, {**body, "on": False})
        self.refusal(base, {"name": "Long"})
        self.refusal(base, {"name": "Many", "documents": [{"path": str(i)} for i in range(11)]})
        for i in range(10):
            self.request_json(base, {"name": f"Topic {i}"})
        self.refusal(base, {"name": "Thirteenth"})

    def test_serialised_contact_states(self):
        fixtures = (
            ("pairing", "invited", {"secret": KEY, "commitment": KEY, "expires": NOW + 86400}, None, False),
            ("pairing", "accepted", {}, None, False),
            ("pairing", "invited", {"epoch": KEY}, None, False),
            ("pairing", "accepted", {"epoch": KEY, "confirm": "example"}, None, False),
            ("active", "invited", {}, None, False),
            ("active", "accepted", {}, None, True),
            *(("stopped", "accepted", {}, reason, False) for reason in (
                "invitation expired", "invitation already redeemed", "peer declined", "invalid peer confirmation",
                "local state was restored. Pair again.", "peer removed", "relay channel unavailable",
            )),
        )
        for i, (state, side, pairing, reason, blocked) in enumerate(fixtures, 1):
            self.seed(state, side=side, pairing=pairing, reason=reason, blocked=blocked, ident=f"{i:016x}")
        for name in ("current", "changed", "missing"):
            self.write_doc(f"{name}.md", f"Example {name} copy")
        with patch.object(contacts.time, "time", return_value=NOW), \
                patch("supervisor.contacts_topics.secrets.token_hex", return_value="89abcdef"):
            self.request_json("/0000000000000001/topics", {"name": "Example documents", "documents": [
                {"path": "current.md", "follow": True}, {"path": "changed.md"}, {"path": "missing.md"},
            ]})
        self.write_doc("changed.md", "Example new version")
        (self.instances / "example" / "notes/docs/missing.md").unlink()
        contacts.mailbox_set(ORIGIN, KEY)
        old_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "Europe/Rome"
            time.tzset()
            with patch.object(contacts.time, "time", return_value=NOW):
                payload = self.request_json()
        finally:
            if old_tz is None:
                os.environ.pop("TZ")
            else:
                os.environ["TZ"] = old_tz
            time.tzset()
        self.assertEqual([row["state"] for row in payload["contacts"]],
                         ["invited", "joining", "compare", "waiting", "active", "blocked"] + ["ended"] * 7)
        self.assertEqual([row["reason"] for row in payload["contacts"][6:]],
                         ["expired", "used", "declined", "changed", "restored", "removed", "lost"])
        self.assertEqual([doc["state"] for doc in payload["contacts"][0]["topics"][1]["documents"]],
                         ["current", "changed", "missing"])
        write_or_check_fixtures(self, {"contacts": payload})

    def test_scheduler_drain_waits_for_contacts(self):
        request = {"at": NOW, "deadline": NOW + 60}
        with patch.object(autonomy, "_request_lock", side_effect=nullcontext), \
                patch.object(autonomy, "restart_request", return_value=request), \
                patch.object(autonomy, "_write_json"), patch.object(autonomy, "log"), \
                patch.object(autonomy, "_drain_path", return_value=self.root / "drain.json"), \
                patch.object(watch, "busy", return_value=False), patch.object(contacts, "busy", return_value=True), \
                patch.object(autonomy.time, "time", return_value=NOW):
            drain, state = autonomy.drain_tick({}, None)
            self.assertEqual((state, drain["waiting"]), ("draining", ["Contacts"]))

    def test_scheduler_cadence_activity_and_error_backoff(self):
        ident = self.seed("active")
        now = NOW
        with patch.object(contacts.time, "time", side_effect=lambda: now), \
                patch.object(ContactsLink, "sync", return_value={"received": 1, "more": False}) as sync:
            contacts._run_pass(interactive=False)
            self.assertEqual(sync.call_count, 1)
            contacts._run_pass(interactive=True)
            now += 59
            contacts._run_pass(interactive=False)
            self.assertEqual(sync.call_count, 1)
            now += 1
            sync.return_value = {"received": 0, "more": False}
            contacts._run_pass(interactive=False)
            self.assertEqual(sync.call_count, 2)
            now += 3540
            contacts._run_pass(interactive=False)
            self.assertEqual(sync.call_count, 3)
            now += 599
            contacts._run_pass(interactive=False)
            self.assertEqual(sync.call_count, 3)
            now += 1
            sync.side_effect = contacts_link.ContactsError("private failure text")
            for delay in (60, 120, 240, 480, 960, 1920, 3600, 3600):
                contacts._run_pass(interactive=False)
                row = contacts._data()["contacts"][ident]
                self.assertEqual(row["next_poll"], now + delay)
                now += delay

    def test_screen_poll_at_most_once_per_three_seconds(self):
        self.seed("pairing", pairing={"epoch": KEY})
        now = NOW
        with patch.object(contacts.time, "time", side_effect=lambda: now), \
                patch.object(ContactsLink, "pairing_step") as step:
            contacts._run_pass(interactive=True)
            self.assertEqual(step.call_count, 1)
            now += 2
            contacts._run_pass(interactive=True)
            self.assertEqual(step.call_count, 1)
            now += 1
            contacts._run_pass(interactive=True)
            self.assertEqual(step.call_count, 2)


class MailboxCase(ContactAppCase):
    def setUp(self):
        super().setUp()
        self.now = NOW
        self.enterContext(patch.object(contacts_setup, "python", return_value=contacts_python()))
        self.enterContext(patch.object(contacts.time, "time", side_effect=lambda: self.now))
        self.peer = ContactsLink(self.root / "peer.db")
        self.admin = self.peer._crypto("keys", kind="ed25519")
        self.mailbox = Mailbox(self.peer._crypto, self.admin["public"])
        self.mailbox.origin = ORIGIN
        self.down = False

        def dispatch(method, path, body, headers):
            if self.down:
                raise OSError("private failure text")
            raw = body or b""
            self.mailbox.seen.append((method, path, headers, raw))
            result = self.mailbox.dispatch(method, path, headers, raw)
            hooks = self.mailbox.hooks[method, path]
            if hooks:
                result = hooks.popleft()(*result)
            if result is None:
                raise OSError("response dropped")
            status, value = result
            return status, value

        class Client:
            def __init__(client, host, port, *, timeout):
                self.assertEqual(host, "mailbox.example")

            def request(self, method, path, body, headers):
                self.status, self.value = dispatch(method, path, body, headers)

            def getresponse(self):
                return self

            def read(self, size):
                return dump(self.value)[:size]

            def close(self):
                pass

        self.enterContext(patch.object(contacts_link.http.client, "HTTPSConnection", Client))

    def local_invite(self):
        contacts.mailbox_set(ORIGIN, self.admin["private"])
        return self.request_json("/invite", {**FIELDS, "from": "Example introduction"})["contact"]

    def peer_invite(self):
        return self.peer.create_invite(ORIGIN, self.admin["private"], request_id="example")

    def poll(self):
        self.now += 3
        contacts._run_pass(interactive=True)

    def state(self):
        return self.request_json()["contacts"][0]

    def compare(self, *, accepted=False):
        if accepted:
            link = self.peer_invite()
            contact = self.request_json("/accept", {**FIELDS, "link": link})["contact"]
            channel = contacts_link.parse_invite(link)["c"]
            self.assertEqual((contact["side"], contact["state"]), ("accepted", "joining"))
            self.peer.pairing_step(channel)
            self.poll()
        else:
            contact = self.local_invite()
            self.assertEqual((contact["side"], contact["state"]), ("invited", "invited"))
            opened = self.request_json("/open", {"link": contact["invite"]})["invitation"]
            self.assertEqual(opened, {"from": "Example introduction", "mailbox": ORIGIN})
            channel = self.peer.accept_invite(contact["invite"])
            self.poll()
            self.peer.pairing_step(channel)
        row = self.state()
        self.assertEqual(row["state"], "compare")
        self.assertEqual(row["code"], self.peer.code(channel))
        self.assertIsNone(row["invite"])
        return row, channel

    def seed_link(self, *, active=True):
        link = self.peer_invite()
        channel = contacts_link.parse_invite(link)["c"]
        remote = self.mailbox.channels[channel]
        remote["keys"]["b"] = self.admin["public"]
        remote["hello"]["a"] = "example hello"
        pairing = {"transport": self.admin, "peer": {"transport": remote["keys"]["a"], "sign": self.admin["public"],
                                                    "kem": self.peer._crypto("keys", kind="x25519")["public"]},
                   "epoch": KEY, "signing": self.admin}
        if active:
            remote["confirm"].update(a="peer signature", b="own signature")
            pairing.update(confirm="own signature", peer_confirm="peer signature")
        ident = self.seed("active" if active else "pairing", side="accepted", pairing=pairing, channel=channel)
        return ident, channel


class PairingRoutes(MailboxCase):
    def test_accept_and_compare(self):
        self.compare(accepted=True)

    def test_confirm_waits_for_a_running_mailbox_check(self):
        """A press while the background check held the link was refused as busy."""
        ident, _ = self.seed_link(active=False)
        fd = os.open(self.sup / "contacts" / "links.db.lock", os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        timer = threading.Timer(0.5, os.close, (fd,))
        timer.start()
        self.addCleanup(timer.join)
        self.assertEqual(self.request_json(f"/{ident}/confirm", {"same": True})["contact"]["state"], "waiting")

    def test_confirm_waits_for_peer(self):
        ident, channel = self.seed_link(active=False)
        row = self.state()
        self.assertEqual(row["state"], "compare")
        suffix = f"/{row['id']}/confirm"
        self.refusal(suffix, {"same": "yes"})
        waiting = self.request_json(suffix, {"same": True})["contact"]
        self.assertEqual((waiting["state"], waiting["code"]), ("waiting", row["code"]))
        self.mailbox.channels[channel]["confirm"]["a"] = self.peer._crypto(
            "sign_confirm", side="a", epoch=KEY, key=self.admin["private"])
        self.poll()
        current = self.state()
        self.assertEqual((current["id"], current["state"], current["code"]), (ident, "active", None))

    def test_invite_and_compare(self):
        row, _ = self.compare()
        self.assertEqual(row["expires_at"], app_api.stamp(NOW + 85800))

    def test_invite_leaves_ten_minutes_for_clock_skew(self):
        self.mailbox.clock_offset = -1
        row = self.local_invite()
        self.assertEqual(row["expires_at"], app_api.stamp(NOW + 85800))

    def test_compare_polls_past_local_expiry_until_mailbox_expires(self):
        row, channel = self.compare()
        deadline = self.mailbox.channels[channel]["expires"]
        self.mailbox.clock_offset = -30
        self.now = deadline
        self.mailbox.seen.clear()
        self.poll()
        self.assertEqual((self.state()["state"], self.state()["code"]), ("compare", row["code"]))
        self.assertEqual([(method, path) for method, path, *_ in self.mailbox.seen],
                         [("GET", f"/v1/channels/{channel}")])
        self.now = deadline + 30
        self.poll()
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("ended", "expired"))

    def test_waiting_expires_after_one_hour_without_mailbox(self):
        row, channel = self.compare()
        self.request_json(f"/{row['id']}/confirm", {"same": True})
        deadline = self.mailbox.channels[channel]["expires"]
        self.down = True
        self.now = deadline + 3599
        self.assertEqual(self.state()["state"], "waiting")
        self.poll()
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("ended", "expired"))

    def test_confirm_retries_a_busy_snapshot(self):
        ident, _ = self.seed_link(active=False)
        with self.locked_database(release=0.2):
            row = self.request_json(f"/{ident}/confirm", {"same": True})["contact"]
        self.assertEqual(row["state"], "waiting")

    def test_hello_and_confirm_retry_state_conflicts(self):
        invited = self.local_invite()
        channel = self.peer.accept_invite(invited["invite"])
        path = f"/v1/channels/{channel}"

        def not_ready(kind):
            def refuse(_status, _body):
                self.mailbox.channels[channel][kind]["a"] = None
                return 409, {"error": "state"}
            return refuse

        self.mailbox.hook("PUT", path + "/hello", not_ready("hello"))
        self.poll()
        self.assertEqual(self.state()["state"], "compare")
        self.poll()
        self.peer.pairing_step(channel)
        self.mailbox.hook("PUT", path + "/confirm", not_ready("confirm"))
        waiting = self.request_json(f"/{invited['id']}/confirm", {"same": True})["contact"]
        self.assertEqual(waiting["state"], "waiting")
        self.poll()
        self.peer.confirm(channel, True)
        self.poll()
        self.assertEqual(self.state()["state"], "active")
        for suffix in ("/hello", "/confirm"):
            first, retry = [raw for method, seen, headers, raw in self.mailbox.seen
                            if (method, seen) == ("PUT", path + suffix) and headers["X-Shaft-Side"] == "a"]
            self.assertEqual(first, retry)

    def test_confirm_byte_conflict_ends_as_changed(self):
        row, channel = self.compare()
        self.mailbox.channels[channel]["confirm"]["a"] = b64(bytes(64))
        # A stale status read omits the already stored confirmation.
        self.mailbox.hook("GET", f"/v1/channels/{channel}", lambda status, body: (status, {**body, "confirm_a": None}))
        ended = self.request_json(f"/{row['id']}/confirm", {"same": True})["contact"]
        self.assertEqual((ended["state"], ended["reason"]), ("ended", "changed"))

    def test_relay_sequence_conflict_ends_as_restored(self):
        ident, channel = self.seed_link()
        link = contacts._link()
        self.assertEqual(link.queue_text(channel, "new message"), 1)
        remote = self.mailbox.channels[channel]
        remote["slots"]["a"][1] = (b"different stored bytes", self.now)
        remote["last_put"]["b"] = 1
        contacts._step(contacts._data()["contacts"][ident], self.now)
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("ended", "restored"))

    def test_received_signed_sequence_conflict_ends_as_restored(self):
        row, channel = self.compare()
        self.request_json(f"/{row['id']}/confirm", {"same": True})
        self.peer.confirm(channel, True)
        self.poll()
        link = contacts._link()
        self.peer.queue_text(channel, "first message")
        self.peer.sync(channel)
        self.assertEqual(link.sync(channel)["received"], 1)
        with self.peer._db() as db:
            pairing = load(self.peer._row(db, channel)["pairing"])
        duplicate = self.peer._crypto("seal_message", side="b", epoch=pairing["epoch"], seq=1,
                                      plaintext={"t": "text", "body": "different", "at": "2026-12-10T09:00:00Z"},
                                      kem=pairing["peer"]["kem"], sign=pairing["signing"]["private"])
        self.mailbox.transform_messages(channel, lambda _items: [dump(duplicate).decode()])
        contacts._step(contacts._data()["contacts"][row["id"]], self.now)
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("ended", "restored"))
        self.assertEqual([msg["body"] for msg in link.status(channel)["messages"]], ["first message"])

    def test_decline_locally_and_log_only_ids_and_states(self):
        ident, channel = self.seed_link(active=False)
        row = self.state()
        reply = self.request_json(f"/{ident}/confirm", {"same": False})["contact"]
        self.assertEqual((reply["state"], reply["reason"], reply["code"]), ("ended", "declined", None))
        with self.assertRaises(contacts_link.RelayError) as error:
            self.peer.pairing_step(channel)
        self.assertEqual((error.exception.status, error.exception.reason), (410, "declined"))
        text = (self.sup / "supervisor.log").read_text()
        self.assertIn(row["id"] + " ended", text)
        for value in (self.admin["private"], row["code"], row["name"], "Example introduction", "shaft://", "/i#"):
            self.assertNotIn(value, text)

    def test_peer_decline(self):
        row, channel = self.compare(accepted=True)
        self.peer.confirm(channel, False)
        self.poll()
        reply = self.state()
        self.assertEqual((reply["id"], reply["state"], reply["reason"]), (row["id"], "ended", "declined"))

    def test_expired_invite(self):
        link = self.peer_invite()
        self.now += 86401
        self.assertIn("expired", self.refusal("/accept", {**FIELDS, "link": link}))
        self.assertEqual(self.state()["reason"], "expired")

    def test_reinvite_expired_invitation_keeps_name_instance_topics(self):
        invited = self.local_invite()
        ident = invited["id"]
        tid = invited["topics"][0]["id"]
        document = self.instances / "example" / "notes" / "docs" / "plan.md"
        document.parent.mkdir(parents=True)
        document.write_text("shared plan")
        self.request_json(f"/{ident}/topics/{tid}", {"on": False, "documents": [{"path": "plan.md"}]})
        self.assertEqual((invited["level"], invited["never"]), ("free", ""))   # design 2: the instance answers
        self.request_json(f"/{ident}/edit", {"level": "approve", "never": "family matters"})
        self.assertIn("free or approve", self.refusal(f"/{ident}/edit", {"level": "topics"}))   # the old reader level
        document.unlink()
        self.now += 86401
        ended = self.state()
        self.assertEqual((ended["state"], ended["reason"]), ("ended", "expired"))

        row = self.request_json(f"/{ident}/reinvite", {})["contact"]
        self.assertNotEqual(row["id"], ident)
        self.assertEqual((row["state"], row["level"], row["never"]), ("invited", "approve", "family matters"))
        self.assertEqual((row["name"], row["instance"]), (ended["name"], ended["instance"]))
        self.assertEqual(row["topics"], ended["topics"])
        self.assertEqual(self.request_json("/open", {"link": row["invite"]})["invitation"]["from"],
                         "Example introduction")
        detail = self.request_json(f"/{row['id']}/topics/{tid}/document?path=plan.md")
        self.assertEqual((detail["text"], detail["state"]), ("shared plan", "missing"))
        self.assertEqual(self.request_json()["contacts"], [row])

    def test_reinvite_refuses_active_contact(self):
        ident, _ = self.seed_link()
        contacts.mailbox_set(ORIGIN, self.admin["private"])
        before = self.request_json()
        self.assertEqual(before["contacts"][0]["state"], "active")
        self.mailbox.seen.clear()
        self.assertEqual(self.refusal(f"/{ident}/reinvite", {}), "Only an ended contact can be invited again.")
        self.assertEqual(self.request_json(), before)
        self.assertEqual(self.mailbox.seen, [])

    def test_reinvite_mailbox_failure_keeps_ended_contact(self):
        ident = self.local_invite()["id"]
        self.now += 86401
        ended = self.state()
        self.assertEqual((ended["state"], ended["reason"]), ("ended", "expired"))
        self.down = True
        self.refusal(f"/{ident}/reinvite", {"from": "New introduction"}, status=502, code="mailbox")
        self.assertEqual(self.request_json()["contacts"], [ended])

    def test_reinvite_finished_in_background_keeps_topics_and_retires_the_ended_contact(self):
        # Bug (review, 2026-12-14): a replacement left half made by a mailbox failure was finished by the background
        # pass with no topics, the ended contact stayed, and Invite Again then made a second invitation.
        ident = self.local_invite()["id"]
        self.now += 86401
        ended = self.state()
        self.down = True
        self.refusal(f"/{ident}/reinvite", {}, status=502, code="mailbox")
        self.refusal(f"/{ident}/reinvite", {}, status=502, code="mailbox")
        self.assertEqual(sum(1 for row in contacts._data()["contacts"].values() if row.get("replaces") == ident), 1)
        self.down = False
        self.now += 3600
        contacts._run_pass(interactive=False)                  # the background pass, as the scheduler runs it
        listed = self.request_json()["contacts"]
        self.assertEqual(len(listed), 1)
        row = listed[0]
        self.assertNotEqual(row["id"], ident)
        self.assertEqual((row["state"], row["name"]), ("invited", ended["name"]))
        self.assertTrue(row["invite"])
        self.assertEqual(row["topics"], ended["topics"])

    def test_invite_already_used_by_someone_else(self):
        link = self.peer_invite()
        other = ContactsLink(self.root / "other.db")
        other.accept_invite(link)
        self.assertIn("already used", self.refusal("/accept", {**FIELDS, "link": link}))
        self.assertEqual(self.state()["reason"], "used")

    def test_changed_transport(self):
        ident, channel = self.seed_link()

        def substitute(status, batch):
            batch["channel"]["transport_a"] = KEY
            return status, batch

        self.mailbox.hook("GET", f"/v1/channels/{channel}/messages", substitute)
        contacts._run_pass(interactive=False)
        self.assertEqual((self.state()["id"], self.state()["reason"]), (ident, "changed"))

    def test_active_idle_sync_one_get_and_database_restore(self):
        ident, channel = self.seed_link()
        self.mailbox.seen.clear()
        before_path = self.root / "backup.db"
        database = self.sup / "contacts" / "links.db"
        with closing(sqlite3.connect(database)) as live, closing(sqlite3.connect(before_path)) as backup:
            live.backup(backup)
            contacts._link().sync(channel)
            self.assertEqual([(method, path) for method, path, *_ in self.mailbox.seen],
                             [("GET", f"/v1/channels/{channel}/messages")])
            with live:
                live.execute("UPDATE channels SET last_put = ? WHERE channel = ?", (seq_bytes(1), channel))
            self.mailbox.channels[channel]["last_put"]["b"] = 1
            backup.backup(live)
        contacts._step(contacts._data()["contacts"][ident], self.now)
        self.assertEqual(self.state()["reason"], "restored")

    def test_peer_removed_channel(self):
        ident, channel = self.seed_link()
        self.peer.remove(channel)
        contacts._run_pass(interactive=False)
        self.assertEqual(self.state()["reason"], "removed")
        self.assertEqual(main(["contacts", "remove", ident]), 0)

    def test_lost_channel(self):
        _, channel = self.seed_link()
        del self.mailbox.channels[channel]
        contacts._run_pass(interactive=False)
        self.assertEqual(self.state()["reason"], "lost")

    def test_failed_remove_is_hidden_and_retried(self):
        ident, channel = self.seed_link()
        self.down = True
        reply = self.request_json(f"/{ident}/remove", {})
        self.assertEqual(reply["contacts"], [])
        self.assertEqual(reply["contact"]["reason"], "removed")
        self.assertIn(ident, contacts._data()["contacts"])
        self.assertEqual(self.request_json()["contacts"], [])
        self.down = False
        self.now += 60
        contacts._run_pass(interactive=False)
        self.assertNotIn(ident, contacts._data()["contacts"])
        self.assertIn("deleted", self.mailbox.channels[channel])

    def test_mailbox_error_and_holding_invite(self):
        contacts.mailbox_set(ORIGIN, self.admin["private"])
        self.request_json("/stop", {"stopped": True})
        self.assertIn("Resume", self.refusal("/invite", FIELDS))
        self.request_json("/stop", {"stopped": False})
        self.down = True
        self.refusal("/invite", FIELDS, status=502, code="mailbox")
        self.assertNotIn("private failure text", (self.sup / "supervisor.log").read_text())

    def running_tick(self, action):
        ident, channel = self.seed_link()
        with contacts._link()._db() as db, db:
            db.execute("INSERT INTO outgoing VALUES (?, ?, ?)", (ident, seq_bytes(1), b"{}"))
        self.now += 60
        self.mailbox.seen.clear()
        entered, release = threading.Event(), threading.Event()

        def hold(status, body):
            entered.set()
            release.wait(2)
            return status, body

        self.mailbox.hook("GET", f"/v1/channels/{channel}/messages", hold)
        try:
            self.assertTrue(self.start_tick())
            self.assertTrue(entered.wait(2))
            self.assertTrue(contacts.busy())
            self.assertFalse(self.start_tick())
            action(ident)
        finally:
            release.set()
            thread = next((t for t in threading.enumerate() if t.name == "contacts"), None)
            if thread:
                thread.join(2)
        self.assertFalse(contacts.busy())
        self.assertEqual([verb for verb, *_ in self.mailbox.seen], ["GET"])
        self.assertEqual(contacts._link().status(channel)["pending"], 1)

    def test_running_tick_honours_stop(self):
        self.running_tick(lambda _: self.request_json("/stop", {"stopped": True}))

    def test_running_tick_honours_block(self):
        self.running_tick(lambda ident: self.request_json(f"/{ident}/block", {}))

    def test_running_tick_honours_instance_deletion(self):
        self.running_tick(lambda _: (self.instances / "example" / "shaft").rmdir())


class PublicMailbox(unittest.TestCase):
    def test_dns_lookup_is_pinned_and_tls_uses_the_mailbox_name(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        link = ContactsLink(Path.cwd() / "unused.db")
        with patch.object(socket, "getaddrinfo", side_effect=[public, private]) as dns, \
                patch.object(socket, "socket") as socket_factory, \
                patch.object(contacts_link.http.client.ssl, "_create_default_https_context") as context:
            tls = context.return_value
            tls.wrap_socket.return_value.makefile.return_value = io.BytesIO(
                b"HTTP/1.1 200 OK\r\nContent-Length: 14\r\n\r\n{\"ready\":true}")
            self.assertEqual(link._request(ORIGIN, "GET", "/v1/channels/example"), {"ready": True})
        dns.assert_called_once_with("mailbox.example", 443, type=socket.SOCK_STREAM)
        socket_factory.return_value.connect.assert_called_once_with(("8.8.8.8", 443))
        tls.wrap_socket.assert_called_once_with(socket_factory.return_value, server_hostname="mailbox.example")

    def test_private_or_mixed_dns_answers_are_refused_before_connecting(self):
        for addresses in (["127.0.0.1"], ["10.0.0.1"], ["8.8.8.8", "192.168.0.1"]):
            with self.subTest(addresses=addresses):
                answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses]
                with patch.object(socket, "getaddrinfo", return_value=answers), patch.object(socket, "socket") as factory:
                    with self.assertRaises(contacts_link.UnsafeOrigin):
                        contacts_link._connect_public(("mailbox.example", 443), 1, None)
                factory.assert_not_called()

    def test_https_redirect_is_refused_without_a_second_request(self):
        link = ContactsLink(Path.cwd() / "unused.db")
        with patch.object(contacts_link.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 302
            response.getheader.return_value = "https://127.0.0.1/"
            with self.assertRaises(contacts_link.RelayError) as error:
                link._request(ORIGIN, "GET", "/v1/channels/example/messages")
            self.assertEqual(error.exception.status, 302)
            https.assert_called_once_with("mailbox.example", None, timeout=10)
            https.return_value.request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
