from contextlib import ExitStack, closing
from pathlib import Path
import hashlib
import os
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from supervisor import contacts_link, contacts_setup, pyenv
from supervisor.contacts_link import ContactsError, ContactsLink, InvalidCrypto, RelayError, _plaintext
from supervisor.contacts_wire import b64, dump, load, unb64
from supervisor.tests.contacts_worker import keep_worker
from supervisor.tests.contacts_relay import Mailbox


def contacts_python():
    """The interpreter with the encryption library: a fresh worktree's first run installs it (a few seconds, uv)."""
    if named := os.environ.get("SHAFT_CONTACTS_PYTHON"):
        return Path(named)
    if not contacts_setup.python().is_file():
        try:
            pyenv.uv_binary()
        except RuntimeError as e:
            # A Mac app install keeps uv in .runtime, which a gate's tree lacks: an update from a terminal has none.
            raise unittest.SkipTest(f"the encryption library needs uv: {e}") from None
        contacts_setup.setup()
    return contacts_setup.python()


def setUpModule():
    keep_worker(contacts_python(), unittest.addModuleCleanup)


class ContactsLocalTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=Path.cwd()))
        self.link = ContactsLink(Path(directory) / "local.db", crypto_python=contacts_python())

    def test_real_worker_process(self):
        with patch.object(contacts_link, "subprocess", subprocess):
            key = self.link._crypto("keys", kind="ed25519")
            self.assertEqual(sorted(key), ["private", "public"])
            with self.assertRaises(InvalidCrypto):
                self.link._crypto("keys", kind="none")

    def test_fixed_vectors(self):
        vectors = load(Path(__file__).with_name("contacts_vectors.json").read_bytes())
        transcript = vectors["transcript"].copy()
        # The written bytes are the contract: hashed here, apart from the code that builds them.
        preimage = bytes.fromhex(transcript.pop("input_hex"))
        self.assertEqual(b64(hashlib.sha256(preimage).digest()), transcript["epoch"])
        epoch = transcript.pop("epoch")
        code = transcript.pop("code")
        self.assertEqual(self.link._crypto("commitment", hello=transcript["a"]), transcript["commitment"])
        self.assertEqual(self.link._crypto("transcript", **transcript), epoch)
        self.assertEqual(self.link._crypto("code", epoch=epoch), code)
        request = vectors["request"].copy()
        request.pop("input_hex")
        seed = request.pop("seed")
        public_key = request.pop("public_key")
        signature = request.pop("signature")
        self.assertEqual(self.link._crypto("sign_request", key=seed, **request), signature)
        self.assertTrue(self.link._crypto("verify_request", key=public_key, signature=signature, **request))
        receipt = vectors["receipt"].copy()
        receipt.pop("input_hex")
        seed, public_key, signature = (receipt.pop(field) for field in ("seed", "public_key", "signature"))
        self.assertEqual(self.link._crypto("sign_receipt", key=seed, **receipt), signature)
        self.assertTrue(self.link._crypto("verify_receipt", key=public_key, signature=signature, **receipt))

    def test_hello_authentication_and_confirm_binding(self):
        channel = b64(bytes(24))
        derived = self.link._crypto("invite", secret=b64(bytes(32)))
        key = self.link._crypto("keys", kind="ed25519")
        kem = self.link._crypto("keys", kind="x25519")
        hello = {"sign": key["public"], "kem": kem["public"], "transport": b64(bytes([1]) * 32),
                 "nonce": b64(bytes(32))}
        fields = {"pair": derived["pair"], "channel": channel}
        sealed = self.link._crypto("seal_hello", hello=hello, side="a", **fields)
        self.assertEqual(self.link._crypto("open_hello", sealed=sealed, side="a", **fields), hello)
        with self.assertRaises(InvalidCrypto):
            self.link._crypto("open_hello", sealed=sealed, side="b", **fields)
        epoch = b64(bytes(32))
        signature = self.link._crypto("sign_confirm", side="a", epoch=epoch, key=key["private"])
        self.assertTrue(self.link._crypto("verify_confirm", side="a", epoch=epoch, key=key["public"], signature=signature))
        with self.assertRaises(InvalidCrypto):
            self.link._crypto("verify_confirm", side="b", epoch=epoch, key=key["public"], signature=signature)

    def test_sqlite_mode_and_sanitized_plaintext(self):
        with self.link._db() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(self.link.database.stat().st_mode & 0o777, 0o600)
        at = "2026-01-01T00:00:00Z"
        self.assertEqual(_plaintext({"t": "text", "body": "ab\u202e\x00\u200b\n\t🦊", "at": at}), ("ab\n\t🦊", at))
        with self.assertRaises(ValueError):
            _plaintext({"t": "text", "body": "x" * 4001, "at": at})
        with self.assertRaises(ValueError):
            load(b'{"body":"a","body":"b"}')
        with self.assertRaises(ValueError):
            load(b'{"v":NaN}')


class ContactsTest(unittest.TestCase):
    def setUp(self):
        self.python = contacts_python()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.directory = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd())))
        self.a = self.server("a")
        self.b = self.server("b")
        self.admin = self.a._crypto("keys", kind="ed25519")
        self.relay = stack.enter_context(Mailbox(self.a._crypto, self.admin["public"]).running())

    def server(self, name):
        return ContactsLink(self.directory / f"{name}.db", crypto_python=self.python, allow_http=True)

    @staticmethod
    def channel(link):
        return load(unb64(link.split("#")[1]))["c"]

    def invite(self, **kwargs):
        return self.a.create_invite(self.relay.origin, self.admin["private"], request_id="invite", **kwargs)

    def paired(self):
        link = self.invite()
        self.c = self.b.accept_invite(link)
        self.a.pairing_step(self.c)
        self.b.pairing_step(self.c)

    def active(self):
        self.paired()
        self.a.confirm(self.c, True)
        self.b.confirm(self.c, True)
        self.a.pairing_step(self.c)

    def path(self, suffix=""):
        return f"/v1/channels/{self.c}{suffix}"

    def slot(self, side="b"):
        return self.relay.channels[self.c]["slots"][side]

    def bodies(self, server):
        return [message["body"] for message in server.status(self.c)["messages"]]

    def sent(self, method, suffix):
        return [raw for verb, path, _headers, raw in self.relay.seen if (verb, path) == (method, self.path(suffix))]

    def test_pairing_code_and_confirm_only_after_both(self):
        self.paired()
        self.assertRegex(self.a.code(self.c), r"^\d{6}$")
        self.assertEqual(self.a.code(self.c), self.b.code(self.c))
        self.assertEqual(self.a.confirm(self.c, True), "pairing")
        self.assertEqual(self.b.pairing_step(self.c), "pairing")
        self.assertEqual(self.b.confirm(self.c, True), "active")
        self.assertEqual(self.a.pairing_step(self.c), "active")
        self.assertEqual(self.a.database.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.a.database)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_transport_substitution_after_hello_b_burns_channel(self):
        substitute = self.a._crypto("keys", kind="ed25519")["public"]
        for field in ("hello_a", "transport_a", "transport_b"):
            with self.subTest(field=field):
                link = self.a.create_invite(self.relay.origin, self.admin["private"], request_id=field)
                self.c = self.channel(link)
                if field != "transport_b":
                    self.relay.hook("POST", self.path("/redeem"), lambda status, _body: (status, {
                        "transport_a": substitute,
                    }))
                self.b.accept_invite(link)
                server = self.a if field == "transport_b" else self.b
                if server is self.b:
                    self.a.pairing_step(self.c)
                value = substitute
                if field == "hello_a":
                    invite = load(unb64(link.split("#")[1]))
                    pair = self.a._crypto("invite", secret=invite["t"])["pair"]
                    fields = {"pair": pair, "side": "a", "channel": self.c}
                    sealed = self.relay.channels[self.c]["hello"]["a"]
                    hello = self.a._crypto("open_hello", sealed=sealed, **fields)
                    value = self.a._crypto("seal_hello", hello={**hello, "transport": substitute}, **fields)
                    # Make the mailbox match the substituted hello. Only the commitment can reject it.
                    self.relay.hook("GET", self.path(), lambda status, body: (status, {
                        **body, "hello_a": value, "transport_a": substitute,
                    }))
                else:
                    self.relay.hook("GET", self.path(), lambda status, body: (status, {**body, field: value}))
                self.assertEqual(server.pairing_step(self.c), "stopped")
                self.assertIsNone(server.code(self.c))
                self.assertIn("deleted", self.relay.channels[self.c])

    def test_wrong_commitment_burns_channel(self):
        link = self.invite()
        page, fragment = link.split("#")
        data = load(unb64(fragment))
        data["k"] = b64(bytes(32))
        self.c = self.b.accept_invite(page + "#" + b64(dump(data)))
        self.a.pairing_step(self.c)
        self.assertEqual(self.b.pairing_step(self.c), "stopped")
        self.assertIn("deleted", self.relay.channels[self.c])

    def test_second_redeem(self):
        link = self.invite()
        self.assertEqual(self.b.accept_invite(link), self.b.accept_invite(link))
        with self.assertRaises(RelayError) as error:
            self.server("second").accept_invite(link)
        self.assertEqual(error.exception.status, 409)

    def test_expired_link(self):
        link = self.invite(lifetime=20)
        self.relay.clock_offset = 21
        with self.assertRaises(RelayError) as error:
            self.b.accept_invite(link)
        self.assertEqual(error.exception.status, 410)

    def test_redeemed_channel_expires_before_both_confirm(self):
        self.c = self.b.accept_invite(self.invite(lifetime=20))
        self.a.pairing_step(self.c)
        self.a.confirm(self.c, True)
        self.relay.clock_offset = 21
        with self.assertRaises(RelayError) as error:
            self.b.pairing_step(self.c)
        self.assertEqual(error.exception.status, 410)
        self.assertEqual(self.b.status(self.c)["state"], "stopped")

    def test_decline_retries_delete_after_lost_response(self):
        self.paired()
        self.relay.drop("DELETE", self.path())
        with self.assertRaises(ContactsError):
            self.b.confirm(self.c, False)
        self.assertEqual(self.b.status(self.c)["state"], "retiring")
        self.assertEqual(self.b.pairing_step(self.c), "stopped")

    def test_pairing_retries_keep_exact_requests(self):
        self.relay.drop("POST", "/v1/channels")
        with self.assertRaises(ContactsError):
            self.invite()
        link = self.invite()
        self.c = self.channel(link)
        self.assertEqual(len(self.relay.channels), 1)
        self.relay.drop("POST", self.path("/redeem"))
        with self.assertRaises(ContactsError):
            self.b.accept_invite(link)
        self.assertEqual(self.server("b").accept_invite(link), self.c)
        self.relay.drop("PUT", self.path("/hello"))
        with self.assertRaises(ContactsError):
            self.a.pairing_step(self.c)
        self.server("a").pairing_step(self.c)
        self.b.pairing_step(self.c)
        self.relay.drop("PUT", self.path("/confirm"))
        with self.assertRaises(ContactsError):
            self.a.confirm(self.c, True)
        self.server("a").pairing_step(self.c)
        for method, suffix in (("POST", "/redeem"), ("PUT", "/hello"), ("PUT", "/confirm")):
            first, retry = self.sent(method, suffix)
            self.assertEqual(first, retry)
        self.assertEqual(self.a.code(self.c), self.b.code(self.c))

    def test_clock_retry_https_only_and_no_redirect(self):
        self.paired()
        self.relay.clock_offset = 360
        self.a.pairing_step(self.c)
        self.assertEqual(len(self.sent("GET", "")), 4)  # two pairing reads and one clock retry
        self.relay.hook("GET", self.path(), lambda *_: (302, {}))
        with self.assertRaises(RelayError) as error:
            self.a.pairing_step(self.c)
        self.assertEqual(error.exception.status, 302)
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            ContactsLink(self.directory / "https.db").create_invite(
                self.relay.origin, self.admin["private"], request_id="test"
            )

    def test_text_both_directions_offline_and_relay_privacy(self):
        self.active()
        self.a.queue_text(self.c, "Alice Example\u202e\x00\u200b\n\t🦊")
        self.a.sync(self.c)
        self.assertEqual(len(self.slot()), 1)
        b_restarted = self.server("b")
        b_restarted.sync(self.c)
        self.assertEqual(self.bodies(b_restarted), ["Alice Example\n\t🦊"])
        b_restarted.queue_text(self.c, "Bob Example")
        b_restarted.sync(self.c)
        self.a.sync(self.c)
        self.assertEqual(self.bodies(self.a), ["Bob Example"])
        with self.a._db() as db:
            pairing = load(self.a._row(db, self.c)["pairing"])
        wire = dump([(method, path, headers, raw.decode()) for method, path, headers, raw in self.relay.seen])
        for private in ("Alice Example", "Bob Example", pairing["secret"], pairing["kem"]["public"],
                        pairing["kem"]["private"], pairing["signing"]["public"], pairing["signing"]["private"],
                        pairing["transport"]["private"], self.admin["private"]):
            self.assertNotIn(private.encode(), wire)

    def test_crash_after_reserve_and_after_put(self):
        self.active()
        self.assertEqual(self.a.queue_text(self.c, "reserved"), 1)
        self.assertFalse(self.sent("PUT", "/messages/1"))
        self.relay.drop("PUT", self.path("/messages/1"))
        with self.assertRaises(ContactsError):
            self.server("a").sync(self.c)
        self.assertEqual(self.a.status(self.c)["pending"], 1)
        self.b.sync(self.c)  # ACK removes the relay copy before the sender retries.
        self.server("a").sync(self.c)
        self.assertEqual(self.a.status(self.c)["pending"], 0)
        first, retry = self.sent("PUT", "/messages/1")
        self.assertEqual(first, retry)
        self.assertEqual(self.bodies(self.b), ["reserved"])

    def test_crash_after_fetch_and_after_store(self):
        self.active()
        self.a.queue_text(self.c, "durable")
        self.a.sync(self.c)
        with patch.object(self.b, "_store_batch", side_effect=RuntimeError("crash after fetch")):
            with self.assertRaisesRegex(RuntimeError, "after fetch"):
                self.b.sync(self.c)
        self.assertEqual(self.bodies(self.b), [])
        self.assertFalse(self.sent("POST", "/ack"))
        with patch.object(self.b, "_acknowledge", side_effect=RuntimeError("crash after store")):
            with self.assertRaisesRegex(RuntimeError, "after store"):
                self.b.sync(self.c)
        self.assertEqual(self.bodies(self.b), ["durable"])
        self.assertFalse(self.sent("POST", "/ack"))
        self.relay.drop("POST", self.path("/ack"))
        with self.assertRaises(ContactsError):
            self.server("b").sync(self.c)
        self.assertFalse(self.slot())
        self.server("b").sync(self.c)
        self.assertEqual(self.bodies(self.b), ["durable"])
        first, retry = self.sent("POST", "/ack")
        self.assertEqual(first, retry)
        self.assertEqual(load(first)["seqs"], [1])
        self.assertEqual(load(first)["receipt"]["text"], '{"max":1,"missing":[]}')

    def test_replay_reorder_and_gaps(self):
        self.active()
        for body in ("first", "second", "third"):
            self.a.queue_text(self.c, body)
        self.a.sync(self.c)
        raw = self.slot()[3][0].decode()
        self.relay.transform_messages(self.c, lambda items: [items[2], items[1], items[2]])
        self.assertEqual(self.b.sync(self.c), {"received": 2, "rejected": 0, "more": False, "gaps": [(1, 1)]})
        self.relay.transform_messages(self.c, lambda items: [raw, *items])
        self.assertEqual(self.b.sync(self.c)["gaps"], [])
        self.assertEqual(self.bodies(self.b), ["first", "second", "third"])

    def test_receipt_tail_drop_forgery_and_replay(self):
        self.active()
        self.a.queue_text(self.c, "first")
        self.a.sync(self.c)
        self.b.sync(self.c)
        receipts = self.relay.channels[self.c]["receipt"]
        first = receipts["b"]
        for body in ("late", "third", "dropped tail"):
            self.a.queue_text(self.c, body)
        self.a.sync(self.c)
        late = self.slot().pop(2)
        self.slot().pop(4)
        self.b.sync(self.c)
        gap = receipts["b"]
        self.a.sync(self.c)
        expected = {"confirmed": [(1, 1), (3, 3)], "missing": [(2, 2)], "unconfirmed": [(4, 4)]}
        self.assertEqual(self.a.status(self.c)["sent"], expected)
        for bad in ({**gap, "text": '{"max":5,"missing":[]}'}, first):
            receipts["b"] = bad
            restarted = self.server("a")
            restarted.sync(self.c)
            self.assertEqual(restarted.status(self.c)["sent"], expected)

        self.slot()[2] = late
        self.b.sync(self.c)
        self.a.sync(self.c)
        receipts["b"] = gap
        self.a.sync(self.c)
        self.assertEqual(self.a.status(self.c)["sent"],
                         {"confirmed": [(1, 3)], "missing": [], "unconfirmed": [(4, 4)]})

    def test_altered_envelope_wrong_side_or_epoch(self):
        self.active()
        self.a.queue_text(self.c, "real")
        self.a.sync(self.c)
        with self.a._db() as db:
            pairing = load(self.a._row(db, self.c)["pairing"])
        wrong_epoch = self.a._crypto("seal_message", side="a", epoch=b64(bytes(32)), seq=2,
                                     plaintext={"t": "text", "body": "fake", "at": "2026-01-01T00:00:00Z"},
                                     kem=pairing["peer"]["kem"], sign=pairing["signing"]["private"])

        def tamper(items):
            original = load(items[0].encode())
            altered = b64(bytes([unb64(original["sealed"])[0] ^ 1]) + unb64(original["sealed"])[1:])
            return [dump(value).decode() for value in ({**original, "from": "b"}, {**original, "sealed": altered}, wrong_epoch)]

        self.relay.transform_messages(self.c, tamper)
        self.assertEqual(self.b.sync(self.c)["rejected"], 3)
        self.assertEqual(self.bodies(self.b), [])
        self.assertFalse(self.sent("POST", "/ack"))
        self.b.sync(self.c)
        self.assertEqual(self.bodies(self.b), ["real"])

    def test_signed_unreadable_batch_is_acknowledged(self):
        self.active()
        with self.a._db() as db:
            pairing = load(self.a._row(db, self.c)["pairing"])
        good = {"t": "text", "body": "readable", "at": "2026-01-01T00:00:00Z"}
        now = self.relay.now()
        for seq in range(1, 22):
            wrong_key = seq <= 10
            plaintext = {"t": "unknown"} if 11 <= seq <= 20 else good
            envelope = self.a._crypto("seal_message", side="a", epoch=pairing["epoch"], seq=seq,
                                      plaintext=plaintext, kem=pairing["kem"]["public"] if wrong_key else pairing["peer"]["kem"],
                                      sign=pairing["signing"]["private"])
            self.slot()[seq] = (dump(envelope), now)
        self.relay.channels[self.c]["last_put"]["a"] = 21
        self.assertEqual(self.b.sync(self.c), {"received": 0, "rejected": 0, "more": True, "gaps": []})
        ack = load(self.sent("POST", "/ack")[0])
        self.assertEqual(ack["seqs"], list(range(1, 21)))
        self.assertEqual(ack["receipt"]["text"], '{"max":20,"missing":[]}')
        self.assertEqual(list(self.slot()), [21])
        self.b.sync(self.c)
        self.assertEqual(self.bodies(self.b), ["readable"])

    def test_restored_older_database_stops_sender_and_receiver(self):
        self.active()
        for side in ("a", "b"):
            with closing(sqlite3.connect(self.directory / f"{side}.db")) as current, closing(
                sqlite3.connect(self.directory / f"old-{side}.db")
            ) as old:
                current.backup(old)
        self.a.queue_text(self.c, "new")
        self.a.sync(self.c)
        self.b.sync(self.c)
        # A mailbox that lies about last_put cannot hide a valid peer receipt.
        self.relay.channels[self.c]["last_put"]["a"] = 0
        for side in ("a", "b"):
            old = self.server(f"old-{side}")
            with self.assertRaisesRegex(ContactsError, "Pair again"):
                old.sync(self.c)
            self.assertEqual(old.status(self.c)["state"], "stopped")

    def test_same_sequence_with_other_bytes_stops_receiver(self):
        self.active()
        self.a.queue_text(self.c, "first")
        self.a.sync(self.c)
        raw = self.slot()[1][0].decode()
        self.b.sync(self.c)
        unsigned = {**load(raw.encode()), "sig": b64(bytes(64))}
        self.relay.transform_messages(self.c, lambda _items: [dump(unsigned).decode()])
        self.assertEqual(self.b.sync(self.c)["rejected"], 1)
        self.assertEqual(len(self.sent("POST", "/ack")), 1)
        self.relay.transform_messages(self.c, lambda _items: [raw + " "])
        with self.assertRaisesRegex(ContactsError, "Pair again"):
            self.b.sync(self.c)
        self.assertEqual(self.b.status(self.c)["state"], "stopped")
        self.assertEqual(self.bodies(self.b), ["first"])
