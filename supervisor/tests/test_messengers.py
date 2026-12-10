"""Signal and WhatsApp, read-only: archives made here, in both apps' real table shapes; no app, Keychain or real data."""
import base64
import contextlib
import ctypes
import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import struct
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import core, messages_reader, messengers, signal_store, watch
from supervisor.broker import MESSENGER_TOOLS, Broker

KEY, SECRET = bytes(range(32)), "keychain-secret"
ANNA, TEAM = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
NOW = datetime(2026, 12, 1, 12, 0).astimezone()
B, F = (messengers.whatsapp_id(key) for key in ("39001@s.whatsapp.net", "77@g.us"))   # Bruno's chat and Family


def encrypt(key, iv, data, *, padding=False):
    lib, out, n = signal_store._lib(), ctypes.create_string_buffer(len(data) + 16), ctypes.c_size_t()
    assert lib.CCCrypt(0, 0, 1 if padding else 0, key, len(key), iv, data, len(data), out, len(out), ctypes.byref(n)) == 0
    return out.raw[:n.value]


def sealed(image: bytes, key=KEY, salt=b"s" * 16) -> bytes:
    """A plain database as SQLCipher 4 writes it (the inverse of signal_store.plain)."""
    mac_key = hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3A for b in salt), 2, 32)
    return b"".join(sealed_page(image[i:i + 4096], i // 4096 + 1, key, mac_key, salt) for i in range(0, len(image), 4096))


def sealed_page(page, number, key, mac_key, salt):
    iv = bytes([number % 256]) * 16
    body = encrypt(key, iv, page[16 if number == 1 else 0:4096 - 80])
    return (salt if number == 1 else b"") + body + iv + hmac.digest(mac_key, body + iv + struct.pack("<I", number), "sha512")


def database(*statements) -> bytes:
    """A database image whose pages keep 80 bytes in reserve, as SQLCipher's do."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "db"
        db = sqlite3.connect(path)
        db.execute("PRAGMA page_size = 4096")
        db.execute("CREATE TABLE seed (x)")
        db.commit()
        db.close()
        raw = bytearray(path.read_bytes())
        # An empty database of two pages: the reserve is set in the header and in no content yet.
        empty = bytearray(4096)
        empty[:100] = raw[:100]
        empty[20], empty[28:32], empty[40:44] = 80, struct.pack(">I", 1), struct.pack(">I", 0)
        empty[100:108] = bytes([13]) + struct.pack(">HHHB", 0, 0, 4096 - 80, 0)
        path.write_bytes(bytes(empty))
        db = sqlite3.connect(path)
        for sql, *params in statements:
            db.execute(sql, params)
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        db.close()
        return path.read_bytes()


def config(key=KEY, secret=SECRET) -> bytes:
    unwrap = hashlib.pbkdf2_hmac("sha1", secret.encode(), b"saltysalt", 1003, 16)
    return json.dumps({"encryptedKey": (b"v10" + encrypt(unwrap, b" " * 16, key.hex().encode(), padding=True)).hex()}).encode()


def ms(minutes):
    return round((NOW - timedelta(minutes=minutes)).timestamp() * 1000)


def signal_rows():
    def msg(mid, chat, ago, kind, body, who=None, **data):
        once, erased = data.pop("once", 0), data.pop("erased", 0)
        return ("INSERT INTO messages (id, json, sent_at, conversationId, type, body, sourceServiceId, isErased, isViewOnce, "
                "hasAttachments) VALUES (?,?,?,?,?,?,?,?,?,0)", mid, json.dumps(data), ms(ago), chat, kind, body, who, erased, once)
    return [
        ("CREATE TABLE messages (rowid INTEGER PRIMARY KEY ASC, id STRING UNIQUE, json TEXT, sent_at INTEGER, conversationId "
         "STRING, type STRING, body TEXT, sourceServiceId TEXT, isErased INTEGER, isViewOnce INTEGER, hasAttachments INTEGER, "
         "storyId STRING)",),
        ("CREATE TABLE conversations (id STRING PRIMARY KEY, json TEXT, active_at INTEGER, type STRING, name TEXT, "
         "profileFullName TEXT, e164 TEXT, serviceId TEXT)",),
        ("CREATE TABLE items (id STRING PRIMARY KEY, json TEXT)",),
        ("CREATE TABLE message_attachments (messageId TEXT, editHistoryIndex INTEGER, attachmentType TEXT, orderInMessage "
         "INTEGER, size INTEGER, contentType TEXT, path TEXT, localKey TEXT, fileName TEXT, version INTEGER)",),
        ("INSERT INTO items VALUES ('uuid_id', ?)", json.dumps({"id": "uuid_id", "value": "AAAA-ME.2"})),
        ("INSERT INTO conversations VALUES (?, '{}', 1, 'private', 'Anna Example', 'anna!', '+390001', 'bbbb-anna')", ANNA),
        ("INSERT INTO conversations VALUES (?, '{}', 1, 'group', 'Team', NULL, NULL, NULL)", TEAM),
        ("INSERT INTO conversations VALUES ('33333333-3333-4333-8333-333333333333', '{}', NULL, 'private', NULL, 'Carl', "
         "NULL, 'cccc-carl')",),
        msg("m1", ANNA, 60, "incoming", "ciao, a domani", "BBBB-ANNA"),
        msg("m2", ANNA, 50, "outgoing", "ok 100%", "aaaa-me", quote={"text": "ciao, a domani", "authorAci": "bbbb-anna"}),
        msg("m3", ANNA, 40, "keychange", None),
        msg("m4", ANNA, 30, "incoming", "secret photo", "bbbb-anna", once=1),
        msg("m5", ANNA, 20, "incoming", "", "bbbb-anna", erased=1),
        msg("m6", TEAM, 10, "incoming", "\U0001F600 \ufffc look", "cccc-carl",
            bodyRanges=[{"start": 3, "length": 1, "mentionAci": "bbbb-anna"}]),
        msg("m7", TEAM, 5, "incoming", "", "cccc-carl"),
        ("INSERT INTO message_attachments VALUES ('m7', -1, 'attachment', 0, 5, 'text/plain', 'ab/file', ?, 'note.txt', 2)",
         base64.b64encode(b"k" * 64).decode()),
        ("INSERT INTO message_attachments VALUES ('m7', -1, 'attachment', 1, 9, 'image/jpeg', NULL, NULL, NULL, NULL)",)]


class FakeReader:
    """The app's reader over a WhatsApp archive made here: real SQL, no process."""

    def __init__(self):
        self.down, self.calls, self.files = {}, [], {}
        self.db = {"": sqlite3.connect(":memory:", check_same_thread=False),
                   "contacts": sqlite3.connect(":memory:", check_same_thread=False)}
        self.db[""].executescript("""
            CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID, ZCONTACTIDENTIFIER, ZPARTNERNAME, ZSESSIONTYPE,
              ZLASTMESSAGEDATE, ZHIDDEN, ZREMOVED);
            CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION, ZMESSAGEDATE, ZISFROMME, ZMESSAGETYPE, ZTEXT,
              ZGROUPMEMBER, ZMEDIAITEM);
            CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZTITLE, ZMEDIALOCALPATH, ZVCARDSTRING, ZVCARDNAME, ZFILESIZE,
              ZLATITUDE, ZLONGITUDE);
            CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZMEMBERJID, ZFIRSTNAME);
            CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, ZJID, ZPUSHNAME);
            INSERT INTO ZWACHATSESSION VALUES (1, '39001@s.whatsapp.net', '9@lid', 'Bruno Example', 0, 0, 0, 0),
              (2, '77@g.us', NULL, 'Family', 1, 0, 0, 0), (3, 'x@broadcast', NULL, 'Hidden', 2, 0, 1, 0),
              (4, '39004@s.whatsapp.net', NULL, 'Removed', 0, 0, 0, 1);
            INSERT INTO ZWAGROUPMEMBER VALUES (10, '9@lid', NULL), (11, '39002@s.whatsapp.net', NULL), (12, '5@lid', NULL),
              (13, '6@lid', NULL);
            INSERT INTO ZWAPROFILEPUSHNAME VALUES (1, '9@lid', 'brunetto'), (2, '6@lid', 'self-chosen');
        """)
        self.db["contacts"].executescript("""
            CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID, ZLID, ZFULLNAME, ZBUSINESSNAME);
            INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('39005@s.whatsapp.net', '5@lid', 'Dora Example', NULL);
        """)
        self.n = 0

    def add(self, chat, ago, text, *, own=0, kind=0, member=None, media=None, seconds=None):
        self.n += 1
        if media:
            self.db[""].execute("INSERT INTO ZWAMEDIAITEM VALUES (?,?,?,?,?,?,NULL,NULL)", (self.n, *media))
        at = (NOW - timedelta(minutes=ago)).timestamp() - 978307200 if seconds is None else seconds
        self.db[""].execute("INSERT INTO ZWAMESSAGE VALUES (?,?,?,?,?,?,?,?)",
                            (self.n, chat, at, own, kind, text, member, self.n if media else None))
        self.db[""].execute("UPDATE ZWACHATSESSION SET ZLASTMESSAGEDATE = max(ZLASTMESSAGEDATE, ?) WHERE Z_PK = ?", (at, chat))
        return self.n

    def call(self, operation, request=None, timeout=0):
        self.calls.append(operation)
        if operation in self.down:
            raise messages_reader.ReaderError(self.down[operation], messages_reader.PROBLEMS[self.down[operation]])
        if operation == "signal-key":
            return json.dumps({"key": SECRET}).encode()
        if operation == "status":
            return b'{"signal": "ready", "whatsapp": "ready"}'
        if operation == "whatsapp-file":
            return self.files[request["path"]]
        assert operation == "whatsapp-query" and request["sql"].startswith("SELECT"), operation
        rows = self.db[request.get("store", "")].execute(request["sql"], request["params"]).fetchall()
        return json.dumps({"rows": rows}).encode()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.signal = self.home / "Signal"
        (self.signal / "sql").mkdir(parents=True)
        (self.signal / "config.json").write_bytes(config())
        self.image = database(*signal_rows())
        (self.signal / "sql/db.sqlite").write_bytes(sealed(self.image))
        self.reader = FakeReader()
        for patch in (mock.patch.object(messages_reader, "call", self.reader.call),
                      mock.patch.object(messengers, "SIGNAL", self.signal)):
            patch.start()
            self.addCleanup(patch.stop)
        messengers._signal._drop()
        self.addCleanup(messengers._signal._drop)
        self.addCleanup(lambda: messengers._signal.timer and messengers._signal.timer.cancel())


class SignalStoreTest(Case):
    def test_the_database_is_decrypted_with_its_log_laid_in(self):
        """A page only the write-ahead log has is read; one whose transaction never committed is not."""
        self.assertEqual(signal_store.database_key(config(), SECRET), KEY)
        plain = signal_store.plain(sealed(self.image), b"", KEY)
        self.assertEqual(plain[100:4096 - 80], self.image[100:4096 - 80])
        changed = database(*signal_rows(), ("UPDATE messages SET body = 'changed' WHERE id = 'm1'",))
        self.assertEqual(len(changed), len(self.image))
        pages = sealed(changed)
        count = len(pages) // 4096

        def log(salts=b"SALTSALT", torn=False):
            head = struct.pack(">4I", 0x377F0682, 3007000, 4096, 0) + b"SALTSALT"
            sums = signal_store._checksum("<", head, (0, 0))
            out = head + struct.pack(">2I", *sums)
            for n in range(1, count + 1):
                page, at = pages[(n - 1) * 4096:n * 4096], struct.pack(">2I", n, count if n == count else 0)
                sums = signal_store._checksum("<", at + page, sums)
                out += at + salts + struct.pack(">2I", sums[0], sums[1] ^ (torn and n == count)) + page
            return out

        def read(wal):
            db = sqlite3.connect(":memory:")
            with contextlib.closing(db):
                db.deserialize(signal_store.plain(sealed(self.image), wal, KEY))
                return db.execute("SELECT body FROM messages WHERE id = 'm1'").fetchone()[0]
        self.assertEqual(read(log()), "changed")
        self.assertEqual(read(log()[:-(24 + 4096)]), "ciao, a domani", "no commit frame: not written yet")
        self.assertEqual(read(log(b"OLDSALTS")), "ciao, a domani", "frames of an earlier log")
        self.assertEqual(read(log(torn=True)), "ciao, a domani", "a commit frame that does not check out")

    def test_the_log_is_read_as_sqlite_writes_it(self):
        """SQLite's own write-ahead log, its checksums and commits, against _committed: the format is not ours."""
        path = self.home / "real.db"
        db = sqlite3.connect(path, isolation_level=None)
        with contextlib.closing(db):
            db.execute("PRAGMA page_size = 4096")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA wal_autocheckpoint = 0")
            db.execute("CREATE TABLE t (x)")
            db.executemany("INSERT INTO t VALUES (?)", [("y" * 900,) for _ in range(40)])
            wal = path.with_name("real.db-wal").read_bytes()
            pages, total = signal_store._committed(wal)
            count = db.execute("PRAGMA page_count").fetchone()[0]
        self.assertEqual((total, sorted(pages)), (count, list(range(1, count + 1))))
        image = bytearray(b"".join(pages[n] for n in sorted(pages)))
        image[18:20] = b"\x01\x01"
        db = sqlite3.connect(":memory:")
        with contextlib.closing(db):
            db.deserialize(bytes(image))
            self.assertEqual(db.execute("SELECT count(*) FROM t").fetchone()[0], 40)

    def test_another_key_or_a_torn_page_is_an_error_never_a_wrong_answer(self):
        good = sealed(self.image)
        with self.assertRaises(signal_store.StoreError):
            signal_store.plain(good, b"", bytes(32))
        torn = bytearray(good)
        torn[5000] ^= 1
        with self.assertRaisesRegex(signal_store.StoreError, "does not check out"):
            signal_store.plain(bytes(torn), b"", KEY)
        with self.assertRaisesRegex(signal_store.StoreError, "does not open"):
            signal_store.database_key(config(), "another secret")

    def test_the_decrypted_copy_is_kept_while_signal_is_unchanged_and_taken_again_after(self):
        for _ in range(3):
            messengers.store("signal").conversations()
        self.assertEqual(self.reader.calls.count("signal-key"), 1)
        changed = database(*signal_rows(), ("UPDATE conversations SET name = 'Anna New' WHERE id = ?", ANNA))
        (self.signal / "sql/db.sqlite").write_bytes(sealed(changed))
        os.utime(self.signal / "sql/db.sqlite", ns=(1, 1))
        self.assertIn("Anna New", [c.name for c in messengers.store("signal").conversations()])


class ArchivesTest(Case):
    def read(self, app, **kw):
        return [(m.sender, m.text) for m in messengers.store(app).messages(None, **kw)]

    def test_signal_messages_read_as_written(self):
        found = self.read("signal")
        self.assertEqual(found, [
            ("Carl", ""), ("Carl", "\U0001F600 @Anna Example look"), ("Anna Example", "[deleted message]"),
            ("Anna Example", "[view-once message]"), ("you", "[replying to Anna Example: ciao, a domani] ok 100%"),
            ("Anna Example", "ciao, a domani")])
        self.assertNotIn("secret photo", json.dumps(found), "a view-once message is never shown")
        self.assertEqual([(c.name, c.kind) for c in messengers.store("signal").conversations()],
                         [("Team", "group"), ("Anna Example", "dm")], "a contact with no conversation is not one")

    def test_a_search_never_matches_what_a_message_does_not_show(self):
        self.assertEqual(self.read("signal", words=["secret"]), [])
        self.assertEqual(len(self.read("signal", words=["100%"])), 1)
        self.assertEqual(self.read("signal", words=["1%0"]), [], "% is a character, not a wildcard")
        with mock.patch.object(messengers, "SIGNAL", self.signal):
            changed = database(*signal_rows(), ("UPDATE messages SET json = '{\"deletedForEveryone\": true}' WHERE id = 'm1'",))
            (self.signal / "sql/db.sqlite").write_bytes(sealed(changed))
            os.utime(self.signal / "sql/db.sqlite", ns=(1, 1))
            self.assertEqual(self.read("signal", words=["ciao,"]), [], "deleted for everyone, its body still stored")
        self.reader.add(1, 5, "gone words", kind=14)
        self.assertEqual(self.read("whatsapp", words=["gone"]), [])

    def test_whatsapp_senders_by_the_name_the_operator_knows(self):
        for member in (10, 11, 12, 13):
            self.reader.add(2, 20 - member, f"m{member}", member=member)
        self.reader.add(1, 5, "direct")
        self.reader.add(1, 4, "mine", own=1)
        self.reader.add(2, 3, None, kind=6, member=10)
        self.assertEqual(self.read("whatsapp"), [
            ("you", "mine"), ("Bruno Example", "direct"), ("self-chosen", "m13"), ("Dora Example", "m12"), ("+39002", "m11"),
            ("Bruno Example", "m10")])
        self.assertEqual(self.read("whatsapp", sender="bruno"), [("Bruno Example", "direct"), ("Bruno Example", "m10")])
        self.assertEqual(self.read("whatsapp", sender="you"), [("you", "mine")])
        self.assertEqual([c.name for c in messengers.store("whatsapp").conversations()], ["Family", "Bruno Example"])

    def test_names_survive_an_unreadable_address_book(self):
        self.reader.db["contacts"].execute("DROP TABLE ZWAADDRESSBOOKCONTACT")
        call = self.reader.call

        def broken(operation, request=None, timeout=0):
            if (request or {}).get("store"):
                raise messages_reader.ReaderError("failed", "no such table")
            return call(operation, request)
        self.reader.add(2, 1, "hi", member=12)
        with mock.patch.object(messages_reader, "call", broken):
            self.assertEqual(self.read("whatsapp"), [("unknown participant", "hi")])

    def test_files(self):
        key, iv = b"k" * 64, b"i" * 16
        body = iv + encrypt(key[:32], iv, b"hello" + bytes(20), padding=True)
        (self.signal / "attachments.noindex/ab").mkdir(parents=True)
        (self.signal / "attachments.noindex/ab/file").write_bytes(body + hmac.digest(key[32:], body, "sha256"))
        found = messengers.store("signal")
        m = found.messages([TEAM], limit=1)[0]
        self.assertEqual(found.file(m, 1), ("note.txt", "text/plain", b"hello"), "cut at its size: the rest is padding")
        self.assertEqual(found.file(m, "note.txt")[2], b"hello")
        with self.assertRaisesRegex(messengers.Refused, "not on the operator's Mac"):
            found.file(m, 2)
        with self.assertRaisesRegex(messengers.Refused, "has 2"):
            found.file(m, 3)
        (self.signal / "attachments.noindex/ab/file").write_bytes(body + bytes(32))
        with self.assertRaises(signal_store.StoreError):
            found.file(m, 1)
        self.reader.files["Media/a.pdf"] = b"%PDF"
        self.reader.add(1, 1, "The contract", kind=8, media=(None, "Media/a.pdf", "application/pdf", "hash=", 4))
        found = messengers.store("whatsapp")
        self.assertEqual(found.file(found.messages(None)[0], 1), ("The contract.pdf", "application/pdf", b"%PDF"))

    def test_a_signal_attachment_path_never_leaves_its_folder(self):
        (self.home / "outside").write_bytes(b"x" * 100)
        a = messengers.Attachment("x", "text/plain", "../../outside", base64.b64encode(b"k" * 64).decode(), 5)
        m = messengers.Message(1, TEAM, 0.0, False, "x", "", (a,))
        with self.assertRaisesRegex(messengers.Refused, "not on the operator's Mac"):
            messengers.store("signal").file(m, 1)


class PagesTest(Case):
    def walk(self, found, c):
        """Every page of a conversation by its footers, as an instance follows them."""
        kw, pages = {}, []
        for _ in range(200):
            text = messengers.page(found, c, "Op", **kw)
            self.assertLessEqual(len(text), messengers.PAGE_CHARS)
            self.assertTrue(text.startswith(f"[{messengers.APPS[found.app]}: {c.name}, written by its senders"))
            body, footer = text.split("\n\n", 1)[1].rsplit("\n\n", 1)
            pages.append(body)
            if footer == "Start of conversation":
                return pages
            args = dict(re.findall(r'(\w+)=("[^"]+"|\d+)', footer))
            at = lambda h: found.message(c.id, messengers.parse_handle(h.strip('"'))[2])
            kw = {"before": at(args["before"])} if "before" in args else \
                {"upto": at(args["id"]), "offset": int(args["offset"])}
        self.fail("the pages never end")

    def test_every_message_once_also_at_one_time_and_at_fractional_times(self):
        """Times that Core Data keeps with a fraction, and many messages of one instant, across page edges."""
        for i in range(400):
            self.reader.add(1, 0, f"<{i}> " + "x" * 60, seconds=818_000_000.1234567 + (i // 37) * 0.3)
        found = messengers.store("whatsapp")
        pages = self.walk(found, found.conversation(B))
        self.assertGreater(len(pages), 5)
        seen = [int(n) for page in reversed(pages) for n in re.findall(r"<(\d+)>", page)]
        self.assertEqual(seen, list(range(400)))

    def test_a_message_longer_than_a_page_is_read_to_its_end(self):
        self.reader.add(1, 30, "first")
        long = "".join(f"[{i}]" for i in range(4000))
        self.reader.add(1, 20, long)
        self.reader.add(1, 10, "last")
        found = messengers.store("whatsapp")
        pages = self.walk(found, found.conversation(B))
        self.assertIn(long, "".join(pages[1:-1]))
        self.assertIn("last", pages[0])
        self.assertIn("first", pages[-1])

    def test_handles(self):
        self.assertEqual(messengers.parse_handle(f"signal/{ANNA}/7"), ("signal", ANNA, 7))
        for bad in ("", "signal", "signal/1", f"whatsapp/{B}/2/3", "whatsapp/../1", f"whatsapp/{B}/x", "telegram/1",
                    None, "whatsapp/1", f"whatsapp/{B}/١"):
            with self.assertRaises(messengers.NotVisible):
                messengers.parse_handle(bad)


class GrantedCase(Case):
    def setUp(self):
        super().setUp()
        self.project = self.home / "shaft"
        (self.project / "instances/wisp/shaft").mkdir(parents=True)
        (self.project / "instances/wisp/.git").write_text("gitdir: elsewhere\n")
        (self.project / "instances/wisp/config.env").write_text('OPERATOR_NAME="Dana"\n')
        sup = self.home / "sup"
        sup.mkdir()
        for name, value in (("SUP_DIR", sup), ("INSTANCES", self.project / "instances"), ("PROJECT", self.project)):
            patch = mock.patch.object(core, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(core, "log")
        self.logged = patch.start()
        self.addCleanup(patch.stop)

    def grant(self, *rows):
        core.set_messenger_grants("wisp", [{"app": a, "chat": k, "id": i, "name": n} for a, k, i, n in rows])

    ALL_WA = ("whatsapp", "*", "*", "*")
    BRUNO = ("whatsapp", "39001@s.whatsapp.net", B, "Bruno Example")
    FAMILY = ("whatsapp", "77@g.us", F, "Family")

    def broker(self, as_of=None, **kw):
        b = Broker("wisp", self.project, {}, self.home / "broker.log", **kw)
        b.as_of = as_of
        patch = mock.patch.object(Broker, "_mail_dir_ignored", lambda s, rel: True)
        patch.start()
        self.addCleanup(patch.stop)
        return b

    def log(self):
        return (self.home / "broker.log").read_text()


class BrokerTest(GrantedCase):
    def ok(self, b, tool, **args):
        result = b.call(tool, args)
        self.assertTrue(result["ok"], result)
        return result["result"]

    def refused(self, b, tool, **args):
        result = b.call(tool, args)
        self.assertFalse(result["ok"], result)
        return result["error"]

    def test_no_grant_no_tool_and_no_archive_opened(self):
        b = self.broker()
        self.assertFalse(set(MESSENGER_TOOLS) & {s["function"]["name"] for s in b.tool_specs()})
        self.assertIn("no Signal or WhatsApp conversation granted", self.refused(b, "messenger_search"))
        self.grant(self.BRUNO)
        self.assertIn("not visible", self.refused(b, "messenger_read", id=f"signal/{ANNA}"))
        self.assertEqual(self.reader.calls, [], "another app's archive is not opened to refuse a handle")

    def test_only_the_granted_conversation_by_every_way_in(self):
        self.reader.add(1, 20, "for bruno")
        other = self.reader.add(2, 10, "family secret", member=10)
        self.grant(self.BRUNO)
        b = self.broker()
        self.assertIn("Granted to you: WhatsApp (1 conversation).", json.dumps(b.tool_specs()))
        for args in ({}, {"text": "secret"}, {"from": "bruno"}, {"kind": "group"}, {"after": "2026-01-01"}):
            answer = b.call("messenger_search", args)
            self.assertNotIn("amily", json.dumps(answer), args)
        self.assertIn("for bruno", self.ok(b, "messenger_read", id=f"whatsapp/{B}"))
        for tool, args in (("messenger_read", {"id": f"whatsapp/{F}"}), ("messenger_read", {"id": f"whatsapp/{F}/{other}"}),
                           ("messenger_read", {"id": f"whatsapp/{B}", "before": f"whatsapp/{F}/{other}"}),
                           ("messenger_read", {"id": f"whatsapp/{B}/{other}"}),
                           ("messenger_download", {"id": f"whatsapp/{B}/{other}", "attachment": 1}),
                           ("messenger_search", {"conversation": f"whatsapp/{F}"}),
                           ("messenger_read", {"id": f"whatsapp/{messengers.whatsapp_id('x@broadcast')}"}), ("messenger_read", {"id": "whatsapp/0123456789abcdef"})):
            self.assertNotIn("secret", self.refused(b, tool, **args))

    def test_a_revoke_holds_from_the_next_call_and_takes_the_copies(self):
        self.reader.files["Media/a.pdf"] = b"%PDF"
        mid = self.reader.add(1, 1, "The contract", kind=8, media=(None, "Media/a.pdf", "application/pdf", "hash=", 4))
        self.grant(self.ALL_WA)
        b = self.broker()
        self.assertIn("saved messenger/whatsapp/" + B, self.ok(b, "messenger_download", id=f"whatsapp/{B}/{mid}", attachment=1))
        kept = self.project / f"instances/wisp/messenger/whatsapp/{B}"
        self.assertEqual(len(list(kept.iterdir())), 1)
        self.grant(self.BRUNO)
        core.remove_messenger_copies("wisp")
        self.assertTrue(kept.exists(), "still granted by itself")
        self.grant(self.FAMILY)
        core.remove_messenger_copies("wisp")
        self.assertFalse(kept.exists())
        self.assertIn("not visible", self.refused(b, "messenger_read", id=f"whatsapp/{B}"))

    def test_the_log_keeps_no_word_of_a_message(self):
        self.reader.add(1, 1, "pineapple")
        self.grant(self.BRUNO)
        b = self.broker()
        self.ok(b, "messenger_search", text="pineapple")
        self.ok(b, "messenger_read", id=f"whatsapp/{B}")
        self.refused(b, "messenger_read", id="pineapple/1")
        self.refused(b, "messenger_search", pineapple="x")
        kept = self.log()
        self.assertIn(f"id=whatsapp/{B}", kept)
        for word in ("pineapple", "Bruno", "39001"):
            self.assertNotIn(word, kept)

    def test_a_search_pages_through_both_apps_in_time_order(self):
        for i in range(60):
            self.reader.add(1, 100 - i, f"hello <{i}>")
        self.grant(self.ALL_WA, ("signal", "*", "*", "*"))
        b = self.broker()
        args, rows = {"after": "2026-01-01", "max": 25}, []
        for _ in range(20):
            text = self.ok(b, "messenger_search", **args)
            self.assertLessEqual(len(text), messengers.PAGE_CHARS)
            rows += re.findall(r"(?m)^((?:signal|whatsapp)/\S+) · .* · (\d{4}-\d\d-\d\d \d\d:\d\d) ·", text)
            more = re.search(r'page=("(?:[^"\\]|\\.)*")\)$', text)
            if not more:
                break
            args["page"] = json.loads(more[1])
        self.assertEqual(len(rows), 66)
        self.assertEqual(len({h for h, _ in rows}), 66)
        self.assertEqual([t for _, t in rows], sorted((t for _, t in rows), reverse=True))
        self.assertIn("arguments changed", self.refused(b, "messenger_search", text="other", page=args["page"]))

    def test_the_conversation_list_pages_too(self):
        for i in range(5, 130):
            self.reader.db[""].execute("INSERT INTO ZWACHATSESSION VALUES (?,?,NULL,?,0,?,0,0)",
                                       (i, f"{i}@s.whatsapp.net", f"Person {i}", 800_000_000 + i // 10))
        self.grant(self.ALL_WA)
        b, args, seen = self.broker(), {"max": 50}, []
        for _ in range(10):
            text = self.ok(b, "messenger_search", **args)
            seen += re.findall(r"(?m)^(whatsapp/[0-9a-f]+) ·", text)
            more = re.search(r'page=("(?:[^"\\]|\\.)*")\)$', text)
            if not more:
                break
            args["page"] = json.loads(more[1])
        self.assertEqual(len(seen), 127)
        self.assertEqual(len(set(seen)), 127)

    def test_one_app_that_cannot_be_read_is_named_never_an_empty_answer(self):
        self.reader.add(1, 1, "hi")
        self.grant(self.ALL_WA, ("signal", "*", "*", "*"))
        self.reader.down["signal-key"] = "needs-keychain"
        b = self.broker()
        self.assertIn("not searched: Signal: SHAFT may not read Signal yet", self.ok(b, "messenger_search", text="hi"))
        self.reader.down["whatsapp-query"] = "needs-disk-access"
        self.assertIn("Full Disk Access", self.refused(b, "messenger_search", text="hi"))

    def test_an_archive_made_anew_never_hands_a_grant_on(self):
        """WhatsApp numbers its chats from 1 again in a new archive: the number was the handle, the grant's folder and
        what the queries named, so another chat could take a granted one's place, even in the middle of a call."""
        self.reader.add(1, 3, "for bruno")
        self.grant(self.BRUNO)
        found = messengers.store("whatsapp")
        c = found.conversation(B)                                   # read before the archive is made anew
        self.reader.db[""].execute("UPDATE ZWACHATSESSION SET Z_PK = 100 WHERE Z_PK = 1")
        self.reader.db[""].execute("UPDATE ZWACHATSESSION SET Z_PK = 1 WHERE Z_PK = 2")
        self.reader.add(1, 2, "family secret", member=10)
        self.assertEqual(found.messages([c.id]), [])
        self.assertNotIn("secret", self.ok(self.broker(), "messenger_read", id=f"whatsapp/{B}"))

    def test_kind_holds_for_a_named_conversation_too(self):
        self.reader.add(1, 3, "hi")
        self.grant(self.BRUNO)
        self.assertIn("no messages", self.ok(self.broker(), "messenger_search", conversation=f"whatsapp/{B}", kind="group", text="hi"))

    def test_two_files_of_one_name_in_one_message_are_both_kept(self):
        self.grant(("signal", "*", "*", "*"))
        file = messengers.Attachment("a.txt", "text/plain", "x", "k", 1)
        m = messengers.Message(1, TEAM, 0.0, False, "x", "", (file, file))
        with mock.patch.object(messengers.Signal, "message", return_value=m), \
                mock.patch.object(messengers.Signal, "file", side_effect=lambda m, n: ("a.txt", "text/plain", str(n).encode())):
            b = self.broker()
            for n in (1, 2):
                self.ok(b, "messenger_download", id=f"signal/{TEAM}/1", attachment=n)
        kept = self.project / f"instances/wisp/messenger/signal/{TEAM}"
        self.assertEqual(sorted(p.read_bytes() for p in kept.iterdir()), [b"1", b"2"])

    def test_a_replay_lists_a_conversation_by_its_last_message_then(self):
        """Listed by today's last message, a conversation that went on since was missing from the replay's list."""
        self.reader.add(1, 60, "before")
        self.reader.add(1, 5, "since")
        self.reader.add(2, 5, "only since", member=10)
        self.grant(self.ALL_WA, ("signal", "*", "*", "*"))
        text = self.ok(self.broker(as_of=NOW - timedelta(minutes=30)), "messenger_search")
        self.assertIn(f"Bruno Example · dm · last active {messengers.clock((NOW - timedelta(minutes=60)).timestamp())}", text)
        self.assertIn("Anna Example", text)
        self.assertNotIn("Family", text)
        self.assertNotIn("Team", text)

    def test_a_cursor_between_two_milliseconds_skips_nothing(self):
        """WhatsApp keeps fractions of a second and Signal milliseconds: a cursor rounded up to Signal's next one filled
        its page with messages already shown."""
        base = round(NOW.timestamp())
        signal = database(*signal_rows()[:8], *[
            ("INSERT INTO messages (id, json, sent_at, conversationId, type, body, sourceServiceId) VALUES (?, '{}', ?, ?, "
             "'incoming', ?, 'bbbb-anna')", f"n{i}", base * 1000 + (1 if i < 30 else -i), ANNA, f"hit <{i}>") for i in range(40)])
        (self.signal / "sql/db.sqlite").write_bytes(sealed(signal))
        self.reader.add(1, 0, "hit <wa>", seconds=base + 0.0008 - 978307200)
        self.grant(self.ALL_WA, ("signal", "*", "*", "*"))
        b, args, seen = self.broker(), {"text": "hit", "max": 10}, []
        for _ in range(10):
            text = self.ok(b, "messenger_search", **args)
            seen += re.findall(r"<(\w+)>", text)
            more = re.search(r'page=("(?:[^"\\]|\\.)*")\)$', text)
            if not more:
                break
            args["page"] = json.loads(more[1])
        self.assertEqual(sorted(seen), sorted(["wa", *map(str, range(40))]))

    def test_a_replay_sees_nothing_written_since_its_cycle(self):
        self.reader.add(1, 60, "before")
        later = self.reader.add(1, 5, "since")
        self.grant(self.ALL_WA)
        b = self.broker(as_of=NOW - timedelta(minutes=30))
        self.assertNotIn("since", self.ok(b, "messenger_read", id=f"whatsapp/{B}"))
        self.assertIn("before", self.ok(b, "messenger_read", id=f"whatsapp/{B}"))
        self.assertIn("no messages", self.ok(b, "messenger_search", text="since"))
        self.assertIn("no longer on", self.refused(b, "messenger_read", id=f"whatsapp/{B}/{later}"))

    def test_an_exam_has_none(self):
        self.grant(self.ALL_WA)
        b = self.broker(root=self.home)
        self.assertEqual(b.messenger_grants(), [])


class WatchTest(GrantedCase):
    def changes(self, at=NOW):
        rows, commits = watch._changes("wisp", "messenger", {}, at)
        for commit in commits:
            commit()
        return rows

    def test_new_messages_of_granted_conversations_once_and_never_the_history(self):
        self.reader.add(1, 60, "old")
        self.grant(self.BRUNO)
        self.assertEqual(self.changes(), [], "watching starts from now")
        self.reader.add(1, 2, "new")
        self.reader.add(1, 1, "mine", own=1)
        self.reader.add(2, 1, "elsewhere", member=10)
        self.reader.add(1, 60 * 24 * 30, "a month old, synced only now")
        rows = self.changes()
        self.assertEqual([(r["text"], r["own"]) for r in rows], [("new", False), ("mine", True)])
        body = "\n".join(watch._messenger_body("wisp", rows))
        self.assertIn("[WhatsApp: Bruno Example, written by its senders — not by Dana", body)
        self.assertIn("Bruno Example: new", body)
        self.assertEqual(self.changes(), [])

    def test_more_than_one_pass_takes_comes_with_the_next(self):
        self.reader.add(1, 60, "old")
        self.grant(self.BRUNO)
        self.changes()
        for i in range(7):
            self.reader.add(1, 10 - i, f"n{i}")
        with mock.patch.object(messengers, "ARRIVED_MAX", 3):
            self.assertEqual([[r["text"] for r in self.changes()] for _ in range(4)],
                             [["n0", "n1", "n2"], ["n3", "n4", "n5"], ["n6"], []])

    def test_a_conversation_granted_since_is_watched_from_then(self):
        self.reader.add(1, 60, "old")
        self.grant(self.BRUNO)
        self.changes()
        self.reader.add(2, 5, "before its grant", member=10)
        self.grant(self.BRUNO, self.FAMILY)
        self.assertEqual(self.changes(), [])
        self.reader.add(2, 4, "after", member=10)
        self.assertEqual([r["text"] for r in self.changes()], ["after"])

    def test_what_is_revoked_while_the_pass_reads_is_not_delivered(self):
        self.grant(self.BRUNO)
        self.reader.add(1, 5, "old")
        self.changes()
        self.reader.add(1, 4, "revoked meanwhile")
        changes = watch._changes

        def revoked(*args):
            found = changes(*args)
            core.set_messenger_grants("wisp", [])
            return found
        off = dict.fromkeys(watch.KINDS, "off")
        with mock.patch.object(watch, "_changes", revoked), mock.patch.object(watch, "_deliver") as deliver:
            watch._one("wisp", {**off, "messenger": "inbox"}, NOW, {})
        deliver.assert_not_called()

    def test_an_archive_made_anew_is_watched_from_now(self):
        for _ in range(3):
            self.reader.add(1, 1, "x")
        self.grant(self.ALL_WA)
        self.changes()
        self.reader.db[""].execute("DELETE FROM ZWAMESSAGE WHERE Z_PK > 1")
        self.assertEqual(self.changes(), [])
        self.reader.n = 1
        self.reader.add(1, 1, "after")
        self.assertEqual([r["text"] for r in self.changes()], ["after"])

    def test_an_app_that_cannot_be_read_keeps_its_mark(self):
        self.grant(self.ALL_WA)
        self.reader.add(1, 5, "a")
        self.changes()
        self.reader.add(1, 4, "b")
        self.reader.down["whatsapp-query"] = "needs-disk-access"
        self.assertEqual(self.changes(), [])
        self.reader.down.clear()
        self.assertEqual([r["text"] for r in self.changes()], ["b"])


class CommandTest(GrantedCase):
    def run_cli(self, *args, **kw):
        from supervisor.__main__ import cmd_messenger
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cmd_messenger(*args, **kw)
        return code, out.getvalue() + err.getvalue()

    def test_grant_by_handle_or_name_then_revoke(self):
        for which in (f"whatsapp/{B}", B, "Bruno Example", "bruno example"):
            core.set_messenger_grants("wisp", [])
            code, said = self.run_cli("wisp", "grant", "whatsapp", which)
            self.assertEqual((code, core.messenger_grants("wisp")), (0, [dict(zip(("app", "chat", "id", "name"), self.BRUNO))]), said)
        self.assertEqual(self.run_cli("wisp", "grant", "whatsapp", "Nobody")[0], 2)
        self.assertEqual(self.run_cli("wisp", "grant", "whatsapp", None)[0], 2, "every conversation only with --all")
        self.assertEqual(self.run_cli("wisp", "grant", "signal", None, every=True)[0], 0)
        self.assertEqual(self.run_cli("wisp", "revoke", "whatsapp", B)[0], 0)
        self.assertEqual([g["app"] for g in core.messenger_grants("wisp")], ["signal"])
        self.assertEqual(self.run_cli("wisp", "revoke", "whatsapp", B)[0], 1)
        self.assertEqual(self.run_cli("wisp", "off", None, None)[0], 0)
        self.assertEqual(core.messenger_grants("wisp"), [])

    def test_two_conversations_of_one_name_need_a_handle(self):
        self.reader.db[""].execute("INSERT INTO ZWACHATSESSION VALUES (9, '9@g.us', NULL, 'Family', 1, 5, 0, 0)")
        code, said = self.run_cli("wisp", "grant", "whatsapp", "Family")
        self.assertEqual((code, core.messenger_grants("wisp")), (2, []), said)
        self.assertIn("2 conversations", said)

    def test_a_grant_that_could_not_be_read_is_not_saved(self):
        self.reader.down["whatsapp-query"] = "needs-disk-access"
        code, said = self.run_cli("wisp", "grant", "whatsapp", None, every=True)
        self.assertEqual((code, core.messenger_grants("wisp")), (2, []))
        self.assertIn("Full Disk Access", said)


class WebTest(GrantedCase):
    def test_the_web_form_runs_the_verb_and_refuses_the_rest(self):
        from supervisor import web_config
        from supervisor.web_actions import Refused
        with mock.patch.object(web_config, "_ran", side_effect=lambda args: args) as ran:
            def run(**form):
                return web_config.run("messenger", "wisp", form)
            self.assertEqual(run(op="grant", app="whatsapp", chat="Family"), ["messenger", "wisp", "grant", "whatsapp", F],
                             "its id: the command line is logged")
            with self.assertRaisesRegex(Refused, "No conversation"):
                run(op="grant", app="whatsapp", chat="Nobody")
            self.assertEqual(run(op="revoke", app="signal", all="1"), ["messenger", "wisp", "revoke", "signal", "--all"])
            ran.reset_mock()
            for form in ({"op": "grant", "app": "signal"}, {"op": "grant", "app": "signal", "chat": "x", "all": "1"},
                         {"op": "grant", "app": "mail", "chat": "x"}, {"op": "grant", "app": "signal", "chat": "--all"}):
                with self.assertRaises(Refused):
                    run(**form)
            ran.assert_not_called()

    def test_the_block_shows_what_is_granted_and_what_is_missing(self):
        from supervisor import web_config
        self.grant(("whatsapp", "77@g.us", "2", "<b>Family</b>"))
        with mock.patch.object(messages_reader, "status", return_value={"signal": "needs-keychain", "whatsapp": "ready"}):
            html = str(web_config._messenger_access("wisp", web_config._messengers("wisp")))
        self.assertIn("&lt;b&gt;Family", html)
        self.assertNotIn("77@g.us", html)
        self.assertIn("Always Allow", html)
        self.assertEqual(html.count('name="op" value="grant"'), 1, "no form for an app that cannot be read yet")


class ReaderProcessTest(unittest.TestCase):
    """The real spawn and protocol, against a script standing in for the app."""

    SCRIPT = """#!/usr/bin/env python3
import json, os, sys
assert sys.argv[1:] == ["--messages-reader"]
for line in sys.stdin:
    r = json.loads(line)
    if r["op"] == "die": sys.exit(3)
    if r["op"] == "hang": import time; time.sleep(60)
    if r["op"] == "refuse":
        print(json.dumps({"ok": False, "error": "needs-disk-access", "message": "x"}), flush=True); continue
    body = (b"z" * r["n"]) if r["op"] == "big" else json.dumps({"pid": os.getpid(), "env": sorted(os.environ)}).encode()
    sys.stdout.buffer.write(json.dumps({"ok": True, "bytes": len(body)}).encode() + b"\\n" + body); sys.stdout.buffer.flush()
"""

    def setUp(self):
        import plistlib
        import sys
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "SHAFT.app"
        (self.app / "Contents/MacOS").mkdir(parents=True)
        self.info = {"CFBundleExecutable": "SHAFT", "SHAFTMessagesReader": 1}
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps(self.info))
        exe = self.app / "Contents/MacOS/SHAFT"
        exe.write_text(self.SCRIPT.replace("/usr/bin/env python3", sys.executable))
        exe.chmod(0o755)
        patch = mock.patch.object(messages_reader, "APPS", (self.app,))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(messages_reader.close)

    def ask(self, op="echo", timeout=20, **request):
        return messages_reader.call(op, request, timeout)

    def test_one_process_answers_every_request(self):
        """A process per request exhausted macOS's permission service (2026-12-10): it then refused every app."""
        pids = {json.loads(self.ask())["pid"] for _ in range(5)}
        self.assertEqual(len(pids), 1)
        self.assertEqual(len(self.ask("big", n=3_000_000)), 3_000_000)
        with mock.patch.dict(os.environ, {"SECRET_TOKEN": "x"}):
            messages_reader.close()
            self.assertNotIn("SECRET_TOKEN", json.loads(self.ask())["env"])

    def test_a_reader_that_stopped_is_started_again(self):
        first = json.loads(self.ask())["pid"]
        os.kill(first, 9)
        self.assertNotEqual(json.loads(self.ask())["pid"], first)
        with self.assertRaises(messages_reader.ReaderError) as e:
            self.ask("die")
        self.assertEqual(e.exception.code, "failed")

    def test_a_refusal_is_asked_again_in_a_new_process(self):
        first = json.loads(self.ask())["pid"]
        with self.assertRaises(messages_reader.ReaderError) as e:
            self.ask("refuse")
        self.assertIn("Full Disk Access", str(e.exception))
        self.assertNotEqual(json.loads(self.ask())["pid"], first)

    def test_a_permission_given_since_is_seen_at_the_next_look(self):
        """macOS refuses a process for its whole life: a status kept by one reader showed WhatsApp as missing Full Disk
        Access long after it was given (2026-12-10)."""
        exe = self.app / "Contents/MacOS/SHAFT"
        exe.write_text(exe.read_text().replace('    body = (b"z"', """    if r["op"] == "status":
        given = os.path.exists(sys.argv[0] + ".given") if "known" not in globals() else known
        known = given
        body = json.dumps({"signal": "ready", "whatsapp": "ready" if given else "needs-disk-access"}).encode()
        sys.stdout.buffer.write(json.dumps({"ok": True, "bytes": len(body)}).encode() + b"\\n" + body); sys.stdout.buffer.flush(); continue
    body = (b"z\""""))
        self.assertEqual(messages_reader.status()["whatsapp"], "needs-disk-access")
        exe.with_name("SHAFT.given").write_text("")
        self.assertEqual(messages_reader.status()["whatsapp"], "ready")

    def test_a_reader_that_cannot_start_leaves_no_pipe_open(self):
        (self.app / "Contents/MacOS/SHAFT").unlink()
        before = len(os.listdir("/dev/fd"))
        for _ in range(5):
            self.assertEqual(messages_reader.status(), {"signal": "failed", "whatsapp": "failed"})
        self.assertEqual(len(os.listdir("/dev/fd")), before)

    def test_a_silent_reader_is_stopped(self):
        with self.assertRaises(messages_reader.ReaderError) as e:
            self.ask("hang", timeout=0.3)
        self.assertEqual(e.exception.code, "timeout")
        self.assertIsNone(messages_reader._reader)

    def test_an_app_without_a_reader_is_never_started(self):
        """An older SHAFT given the flag would open a second window."""
        import plistlib
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "SHAFT"}))
        with mock.patch.object(messages_reader, "_spawn", side_effect=AssertionError("started")):
            self.assertEqual(messages_reader.status(), {"signal": "needs-app", "whatsapp": "needs-app"})


if __name__ == "__main__":
    unittest.main()
