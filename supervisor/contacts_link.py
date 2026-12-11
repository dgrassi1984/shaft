"""Local Contacts state and mailbox client. Callers supply the database path."""
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
import fcntl
from ipaddress import IPv6Address, ip_address
from itertools import islice
import http.client
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
import subprocess
import time
import unicodedata
from urllib.parse import urlsplit

from . import contacts_setup, egress
from .contacts_wire import BODY_LIMIT, RECEIPT_LIMIT, RECEIPT_RANGES, b64, dump, load, seq_bytes, sequence, unb64

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    handle TEXT PRIMARY KEY, channel TEXT UNIQUE, origin TEXT NOT NULL, side TEXT NOT NULL,
    state TEXT NOT NULL, reason TEXT, pairing BLOB NOT NULL,
    last_put BLOB NOT NULL DEFAULT X'0000000000000000',
    last_ack BLOB NOT NULL DEFAULT X'0000000000000000',
    peer_last_put BLOB NOT NULL DEFAULT X'0000000000000000'
);
CREATE TABLE IF NOT EXISTS outgoing (
    handle TEXT NOT NULL, seq BLOB NOT NULL, envelope BLOB NOT NULL,
    PRIMARY KEY (handle, seq)
);
CREATE TABLE IF NOT EXISTS queued_text (
    handle TEXT NOT NULL, id TEXT NOT NULL, seq BLOB NOT NULL, taken REAL,
    PRIMARY KEY (handle, id), UNIQUE (handle, seq)
);
CREATE TABLE IF NOT EXISTS received (
    handle TEXT NOT NULL, seq BLOB NOT NULL, envelope BLOB NOT NULL,
    id TEXT NOT NULL, body TEXT, at TEXT, ack_pending INTEGER NOT NULL,
    PRIMARY KEY (handle, seq)
);
CREATE INDEX IF NOT EXISTS received_id ON received(handle, id);
"""
WORKER = Path(__file__).with_name("contacts_crypto.py").resolve()
RESPONSE_LIMIT = 1024 * 1024


class ContactsError(RuntimeError):
    pass


class InvalidCrypto(ContactsError):
    pass


class RelayError(ContactsError):
    reason = None

    def __init__(self, status):
        self.status = status
        super().__init__(f"Contacts relay returned HTTP {status}")


class Busy(ContactsError):
    pass


class NotPairing(ContactsError):
    pass


class UnsafeOrigin(ValueError):
    pass


def _origin(value, allow_http):
    if not isinstance(value, str) or not re.fullmatch(r"https?://[A-Za-z0-9.\[\]:-]+", value):
        raise ValueError("invalid relay origin")
    url = urlsplit(value)
    if not url.hostname or url.port == 0:
        raise ValueError("invalid relay origin")
    if url.scheme != "https" and not (allow_http and url.hostname == "127.0.0.1"):
        raise ValueError("Contacts requires HTTPS")
    if url.scheme == "https":
        try:
            literal = ip_address(url.hostname)
        except ValueError:
            pass
        else:
            if not egress.is_public_ip(literal):
                raise UnsafeOrigin("Contacts mailboxes must use public addresses.")
    return url


def _origin_text(url):
    host = url.hostname
    if ":" in host:
        host = f"[{IPv6Address(host)}]"
    default_port = 443 if url.scheme == "https" else 80
    port = f":{url.port}" if url.port is not None and url.port != default_port else ""
    return f"{url.scheme}://{host}{port}"


def parse_invite(link, *, allow_http=False):
    if not isinstance(link, str) or len(link) > 4096:
        raise ValueError("invalid Contacts invitation")
    page, _, fragment = link.partition("#")
    invite = load(unb64(fragment))
    fields = {"v", "r", "c", "t", "k"}
    if (not isinstance(invite, dict) or set(invite) - {"n"} != fields
            or type(invite["v"]) is not int or invite["v"] != 1):
        raise ValueError("invalid Contacts invitation")
    if "n" in invite:
        name = invite["n"]
        if (not isinstance(name, str) or len(name) > 60
                or any(0xD800 <= ord(char) <= 0xDFFF for char in name)):
            raise ValueError("invalid Contacts invitation name")
        invite["n"] = " ".join(_text(name).split()) or None
    origin = invite["r"]
    if origin != _origin_text(_origin(origin, allow_http)) or page not in (f"{origin}/i", "shaft://invite"):
        raise ValueError("invalid Contacts invitation origin")
    for key, size in (("c", 24), ("t", 32), ("k", 32)):
        unb64(invite[key], size)
    return invite


def invite_url(origin, channel, pairing, name=None):
    value = {"v": 1, "r": origin, "c": channel, "t": pairing["secret"], "k": pairing["commitment"]}
    if name:
        value["n"] = name
    return f"{origin}/i#{b64(dump(value))}"


def _connect_public(endpoint, timeout, source_address):
    host, port = endpoint
    try:
        addresses = egress.public_address(host, port)
    except egress.Refused as exc:
        if isinstance(exc.__cause__, socket.gaierror) or str(exc).startswith("cannot resolve"):
            raise OSError("Contacts mailbox DNS lookup failed") from None
        raise UnsafeOrigin("Contacts mailboxes must use public addresses.") from None
    for address in addresses:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        client = socket.socket(family, socket.SOCK_STREAM)
        try:
            client.settimeout(timeout)
            if source_address:
                client.bind(source_address)
            client.connect((address, port))
            return client
        except OSError:
            client.close()
    raise OSError("Contacts mailbox connection failed")


def _text(value):
    if not isinstance(value, str) or len(value) > 4000:
        raise ValueError("expected text of at most 4000 characters")
    return "".join(char for char in value
                   if char in "\n\t" or (
                       unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                       and not any(first <= ord(char) <= last for first, last in (
                           (0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5),
                           (0x180B, 0x180F), (0x2065, 0x2065), (0x3164, 0x3164),
                           (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8),
                           (0xE0000, 0xE0FFF),
                       ))
                   ))


def _plaintext(value):
    if not isinstance(value, dict) or set(value) != {"t", "body", "at"} or value["t"] != "text":
        raise ValueError("invalid Contacts plaintext")
    at = value["at"]
    if not isinstance(at, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)", at):
        raise ValueError("invalid Contacts timestamp")
    datetime.fromisoformat(at)
    return _text(value["body"]), at


def _number(blob):
    return int.from_bytes(blob, "big")


def _uncovered(ranges, highest):
    first = 1
    for start, end in ranges:
        if first < start:
            yield (first, start - 1)
        first = end + 1
    if first <= highest:
        yield (first, highest)


def _merge_ranges(*groups):
    merged = []
    for start, end in sorted(tuple(span) for group in groups for span in group):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


class ContactsLink:
    _guard = None
    _queue_commit = staticmethod(nullcontext)
    _lock_wait = None       # seconds to wait for another process's work; None: as long as it takes

    def __init__(self, database, *, crypto_python=None, allow_http=False, timeout=10):
        self.database = Path(database)
        self.crypto_python = Path(crypto_python or contacts_setup.python()).absolute()
        self.allow_http = allow_http
        self.timeout = timeout

    @staticmethod
    @contextmanager
    def _private_file(path):
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ContactsError("Contacts database and lock require regular files")
            os.fchmod(fd, 0o600)
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def _db(self):
        # SQLite locks the database itself. Hold a separate lock across transactions and HTTP calls.
        lock = self.database.with_name(self.database.name + ".lock")
        with self._private_file(lock) as fd:
            deadline = None if self._lock_wait is None else time.monotonic() + self._lock_wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | (0 if deadline is None else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Busy("Contacts is busy. Try again shortly.") from None
                    time.sleep(0.05)
            if self._guard:
                self._guard()
            with self._private_file(self.database):
                pass
            with closing(sqlite3.connect(self.database, timeout=self.timeout)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=FULL")
                db.executescript(SCHEMA)
                yield db

    def _crypto(self, op, **fields):
        try:
            result = subprocess.run(
                [str(self.crypto_python), "-IB", str(WORKER)],
                input=dump({"op": op, **fields}), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={}, timeout=self.timeout, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise ContactsError("Contacts crypto process failed. Check the .venv-contacts interpreter.") from None
        answer = load(result.stdout)
        if "ok" in answer:
            return answer["ok"]
        if answer.get("error") == "invalid":
            raise InvalidCrypto("Contacts cryptographic verification or input failed")
        if answer.get("error") == "missing_dependency":
            raise ContactsError("Contacts crypto interpreter needs cryptography==51.0.1")
        raise ContactsError("Contacts crypto process failed")

    def _request(self, origin, method, path, body=b"", *, side=None, key=None):
        url = _origin(origin, self.allow_http)
        if len(body) > BODY_LIMIT:
            raise ContactsError("Contacts request exceeds the relay body limit")
        connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        stamp = str(int(time.time()))
        for attempt in range(2):
            headers = {"Accept": "application/json"}
            if body:
                headers["Content-Type"] = "application/json"
            if side is not None:
                signature = self._crypto("sign_request", key=key, origin=origin, method=method, path=path,
                                         time=stamp, body=b64(body))
                headers.update({"X-Shaft-Time": stamp, "X-Shaft-Side": side, "X-Shaft-Sig": signature})
            with closing(connection(url.hostname, url.port, timeout=self.timeout)) as client:
                if url.scheme == "https":
                    client._create_connection = _connect_public
                if self._guard:
                    self._guard()
                try:
                    client.request(method, path, body=body or None, headers=headers)
                    response = client.getresponse()
                    if not (200 <= response.status < 300 or response.status in (401, 409, 410)):
                        raise RelayError(response.status)
                    raw = response.read(RESPONSE_LIMIT + 1)
                except (OSError, http.client.HTTPException):
                    raise ContactsError("Contacts relay connection failed") from None
            if len(raw) > RESPONSE_LIMIT:
                raise ContactsError("Contacts relay response exceeds the size limit")
            if 200 <= response.status < 300 and not raw:
                return {}
            try:
                value = load(raw)
            except (ValueError, RecursionError):
                if response.status in (401, 409, 410):
                    raise RelayError(response.status) from None
                raise ContactsError("Contacts relay returned invalid JSON") from None
            if response.status in (409, 410):
                exc = RelayError(response.status)
                reason = value.get("error") if isinstance(value, dict) else None
                if isinstance(reason, str):
                    exc.reason = reason
                raise exc
            if not isinstance(value, dict):
                raise ContactsError("Contacts relay returned invalid JSON")
            if response.status != 401:
                return value
            if side is None or attempt or value.get("error") != "clock" or type(value.get("now")) is not int:
                raise RelayError(401)
            stamp = str(value["now"])

    def _channel_request(self, row, pairing, method, suffix="", body=b""):
        return self._request(row["origin"], method, f'/v1/channels/{row["channel"]}{suffix}', body,
                             side=row["side"], key=pairing["transport"]["private"])

    def _new_pairing(self, secret, commitment=None):
        transport = self._crypto("keys", kind="ed25519")
        signing = self._crypto("keys", kind="ed25519")
        kem = self._crypto("keys", kind="x25519")
        hello = {"sign": signing["public"], "kem": kem["public"], "transport": transport["public"],
                 "nonce": b64(secrets.token_bytes(32))}
        return {"secret": secret, "transport": transport, "signing": signing, "kem": kem, "hello": hello,
                "commitment": commitment or self._crypto("commitment", hello=hello)}

    @staticmethod
    def _row(db, channel):
        row = db.execute("SELECT * FROM channels WHERE channel = ?", (channel,)).fetchone()
        if row is None:
            raise ContactsError("unknown Contacts channel")
        return row

    @staticmethod
    def _save(db, row, pairing):
        db.execute("UPDATE channels SET pairing = ? WHERE handle = ?", (dump(pairing), row["handle"]))

    def create_invite(self, origin, admin_key, *, request_id, lifetime=86400):
        """Return the invitation URL. Persist a caller-chosen request_id to resume creation after a crash."""
        origin = _origin_text(_origin(origin, self.allow_http))
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
            raise ValueError("invalid Contacts request_id")
        if type(lifetime) is not int or not 1 <= lifetime <= 86400:
            raise ValueError("invalid Contacts invite lifetime")
        unb64(admin_key, 32)
        with self._db() as db:
            row = db.execute("SELECT * FROM channels WHERE handle = ?", (request_id,)).fetchone()
            if row is None:
                pairing = self._new_pairing(b64(secrets.token_bytes(32)))
                # The mailbox applies its 24-hour limit using its own clock.
                pairing["expires"] = int(time.time()) + min(lifetime, 86400 - 600)
                with db:
                    db.execute("INSERT INTO channels(handle, origin, side, state, pairing) VALUES (?, ?, 'a', 'creating', ?)",
                               (request_id, origin, dump(pairing)))
                channel = None
            else:
                if row["side"] != "a" or row["origin"] != origin or row["state"] not in ("creating", "pairing"):
                    raise ContactsError("Contacts request_id is already in use")
                pairing = load(row["pairing"])
                channel = row["channel"]
            if channel is None:
                derived = self._crypto("invite", secret=pairing["secret"])
                body = dump({"request_id": request_id, "transport": pairing["transport"]["public"],
                             "redeem_hash": derived["redeem_hash"], "expires": pairing["expires"]})
                channel = self._request(origin, "POST", "/v1/channels", body, side="admin", key=admin_key).get("channel")
                unb64(channel, 24)
                with db:
                    db.execute("UPDATE channels SET channel = ?, state = 'pairing' WHERE handle = ?", (channel, request_id))
            return invite_url(origin, channel, pairing)

    def accept_invite(self, link):
        """Redeem an invitation. The same link resumes a pending redemption."""
        invite = parse_invite(link, allow_http=self.allow_http)
        origin, channel, secret, commitment = (invite[key] for key in ("r", "c", "t", "k"))
        with self._db() as db:
            row = db.execute("SELECT * FROM channels WHERE channel = ?", (channel,)).fetchone()
            if row is None:
                pairing = self._new_pairing(secret, commitment)
                derived = self._crypto("invite", secret=secret)
                hello = self._crypto("seal_hello", pair=derived["pair"], channel=channel, side="b", hello=pairing["hello"])
                pairing["redeem"] = {"auth": derived["auth"], "transport": pairing["transport"]["public"], "hello": hello}
                with db:
                    db.execute("INSERT INTO channels(handle, channel, origin, side, state, pairing) VALUES (?, ?, ?, 'b', 'redeeming', ?)",
                               ("redeem:" + channel, channel, origin, dump(pairing)))
                row = self._row(db, channel)
            else:
                pairing = load(row["pairing"])
                if (row["origin"], row["side"], pairing["secret"], pairing["commitment"]) != (origin, "b", secret, commitment):
                    raise ContactsError("Contacts channel already exists with different invitation data")
            if row["state"] == "redeeming":
                self._redeem(db, row, pairing)
            elif row["reason"] == "invitation already redeemed":
                raise RelayError(409)
            elif row["reason"] == "invitation expired":
                raise RelayError(410)
            return channel

    def _redeem(self, db, row, pairing):
        try:
            response = self._request(row["origin"], "POST", f'/v1/channels/{row["channel"]}/redeem',
                                     dump(pairing["redeem"]))
        except RelayError as exc:
            if exc.status in (401, 404, 409, 410):
                reason = "invitation already redeemed" if exc.status == 409 else self._gone_reason(exc)
                self._stop(db, row, reason)
            raise
        transport = response.get("transport_a")
        unb64(transport, 32)
        pairing["peer_transport"] = transport
        del pairing["redeem"]
        with db:
            self._save(db, row, pairing)
            db.execute("UPDATE channels SET state = 'pairing' WHERE handle = ?", (row["handle"],))

    @staticmethod
    def _stop(db, row, reason, state="stopped"):
        with db:
            db.execute("UPDATE channels SET state = ?, reason = ? WHERE handle = ?", (state, reason, row["handle"]))

    def _retire(self, db, row, pairing, reason):
        self._stop(db, row, reason, "retiring")
        try:
            body = dump({"reason": "declined"}) if reason == "operator declined" else b""
            self._channel_request(row, pairing, "DELETE", body=body)
        except RelayError as exc:
            if exc.status not in (404, 410) and not (exc.status == 401 and reason == "operator removed pending redemption"):
                raise
        self._stop(db, row, reason)

    def remove(self, channel):
        """Retire and erase local link data. Repeating after an interrupted removal is safe."""
        with self._db() as db:
            row = db.execute("SELECT * FROM channels WHERE handle = ? OR channel = ?", (channel, channel)).fetchone()
            if row is None:
                return
            if row["channel"] is not None and (row["state"] != "stopped" or row["reason"] in (
                    "local state was restored. Pair again.", "relay message sequence conflict. Pair again.",
                    "received message sequence conflict. Pair again.")):
                fallback = "operator removed pending redemption" if row["state"] == "redeeming" else "operator removed"
                self._retire(db, row, load(row["pairing"]), row["reason"] or fallback)
            with db:
                db.execute("DELETE FROM outgoing WHERE handle = ?", (row["handle"],))
                db.execute("DELETE FROM queued_text WHERE handle = ?", (row["handle"],))
                db.execute("DELETE FROM received WHERE handle = ?", (row["handle"],))
                db.execute("DELETE FROM channels WHERE handle = ?", (row["handle"],))

    @staticmethod
    def _gone_reason(exc):
        if exc.status == 410:
            return {"expired": "invitation expired", "declined": "peer declined",
                    "gone": "peer removed"}.get(exc.reason, "relay channel unavailable")
        return "relay channel unavailable"

    def _fetch(self, db, row, pairing, suffix=""):
        try:
            remote = self._channel_request(row, pairing, "GET", suffix)
        except RelayError as exc:
            if exc.status in (404, 410):
                self._stop(db, row, self._gone_reason(exc))
            raise
        if self._guard:
            self._guard()
        return remote

    def _check_remote(self, db, row, pairing, remote):
        try:
            put = sequence(remote["last_put"][row["side"]], minimum=0)
            ack = sequence(remote["last_ack"][row["side"]], minimum=0)
        except (KeyError, TypeError, ValueError):
            raise ContactsError("invalid Contacts relay counters") from None
        if put > _number(row["last_put"]) or ack > _number(row["last_ack"]):
            self._stop(db, row, "local state was restored. Pair again.")
            raise ContactsError("Contacts local state was restored. Pair again.")
        own = row["side"]
        if remote.get("confirm_" + own) is not None and "confirm" not in pairing:
            self._stop(db, row, "local state was restored. Pair again.")
            raise ContactsError("Contacts local state was restored. Pair again.")

    def _pair(self, db, row, pairing):
        if row["state"] == "retiring":
            self._retire(db, row, pairing, row["reason"])
            return
        if row["state"] == "stopped":
            return
        if row["state"] == "redeeming":
            self._redeem(db, row, pairing)
            row = self._row(db, row["channel"])
        if row["state"] == "active":
            return
        remote = self._fetch(db, row, pairing)
        self._check_remote(db, row, pairing, remote)
        side = row["side"]
        peer = "b" if side == "a" else "a"
        if remote.get("transport_" + side) != pairing["transport"]["public"]:
            self._retire(db, row, pairing, "relay transport or confirmation changed")
            return
        if "epoch" not in pairing:
            sealed = remote.get("hello_" + peer)
            if sealed is None:
                return
            try:
                derived = self._crypto("invite", secret=pairing["secret"])
                hello = self._crypto("open_hello", pair=derived["pair"], channel=row["channel"], side=peer, sealed=sealed)
                if side == "b" and self._crypto("commitment", hello=hello) != pairing["commitment"]:
                    raise InvalidCrypto("wrong commitment")
                if (remote.get("transport_" + peer) != hello["transport"]
                        or (side == "b" and pairing["peer_transport"] != hello["transport"])):
                    raise InvalidCrypto("relay transport differs from peer hello")
                hellos = {side: pairing["hello"], peer: hello}
                pairing["epoch"] = self._crypto("transcript", origin=row["origin"], channel=row["channel"],
                                                commitment=pairing["commitment"], **hellos)
                pairing["peer"] = hello
                if side == "a":
                    pairing["post_hello"] = self._crypto("seal_hello", pair=derived["pair"], channel=row["channel"],
                                                         side=side, hello=pairing["hello"])
            except InvalidCrypto:
                self._retire(db, row, pairing, "invalid pairing hello or commitment")
                return
            pairing.pop("peer_transport", None)
            with db:
                self._save(db, row, pairing)
        elif remote.get("transport_" + peer) != pairing["peer"].get("transport"):
            self._retire(db, row, pairing, "relay transport differs from peer hello")
            return
        peer_confirm = remote.get("confirm_" + peer)
        if peer_confirm is not None:
            try:
                self._crypto("verify_confirm", side=peer, epoch=pairing["epoch"], key=pairing["peer"]["sign"],
                             signature=peer_confirm)
            except InvalidCrypto:
                self._retire(db, row, pairing, "invalid peer confirmation")
                return
            pairing["peer_confirmed"] = True
            pairing["peer_confirm"] = peer_confirm
        try:
            if "post_hello" in pairing:
                self._channel_request(row, pairing, "PUT", "/hello", dump({"hello": pairing["post_hello"]}))
                del pairing["post_hello"]
            if "confirm" in pairing and not pairing.get("confirm_sent"):
                self._channel_request(row, pairing, "PUT", "/confirm", dump({"confirm": pairing["confirm"]}))
                pairing["confirm_sent"] = True
        except RelayError as exc:
            if exc.status in (404, 410):
                self._stop(db, row, self._gone_reason(exc))
            elif exc.status == 409 and exc.reason == "conflict":
                self._retire(db, row, pairing, "relay rejected pairing data")
            elif exc.status == 409 and exc.reason == "state":
                return
            raise
        with db:
            self._save(db, row, pairing)
            if pairing.get("confirm_sent") and pairing.get("peer_confirmed"):
                db.execute("UPDATE channels SET state = 'active' WHERE handle = ?", (row["handle"],))

    def pairing_step(self, channel):
        with self._db() as db:
            row = self._row(db, channel)
            self._pair(db, row, load(row["pairing"]))
            return self._row(db, channel)["state"]

    def code(self, channel):
        with self._db() as db:
            row = self._row(db, channel)
            epoch = load(row["pairing"]).get("epoch")
            if epoch and row["state"] in ("pairing", "active"):
                return self._crypto("code", epoch=epoch)
            return None

    def confirm(self, channel, yes):
        if type(yes) is not bool:
            raise ValueError("Contacts confirmation requires yes or no")
        with self._db() as db:
            row = self._row(db, channel)
            pairing = load(row["pairing"])
            if row["state"] == "stopped":
                return "stopped"
            if row["state"] == "active":
                if yes:
                    return "active"
                raise NotPairing("This contact is already active.")
            if not yes or row["state"] == "retiring":
                self._retire(db, row, pairing, row["reason"] or "operator declined")
                return "stopped"
            if "epoch" not in pairing:
                raise NotPairing("Contacts comparison code is not ready.")
            if "confirm" not in pairing:
                pairing["confirm"] = self._crypto("sign_confirm", side=row["side"], epoch=pairing["epoch"],
                                                   key=pairing["signing"]["private"])
                with db:
                    self._save(db, row, pairing)
            self._pair(db, row, pairing)
            return self._row(db, channel)["state"]

    @staticmethod
    def _active(row):
        if row["state"] != "active":
            raise ContactsError("Contacts channel is not active")

    def queue_text(self, channel, text):
        return self._queue_text(channel, text)

    def _queue_text(self, channel, text, *, ident=None):
        plaintext = {"t": "text", "body": _text(text), "at": datetime.now(timezone.utc).isoformat()}
        with self._db() as db:
            row = self._row(db, channel)
            if ident is not None:
                saved = db.execute("SELECT seq FROM queued_text WHERE handle = ? AND id = ?",
                                   (row["handle"], ident)).fetchone()
                if saved:
                    return _number(saved["seq"])
            self._active(row)
            pairing = load(row["pairing"])
            seq = sequence(_number(row["last_put"]) + 1)
            envelope = dump(self._crypto("seal_message", side=row["side"], epoch=pairing["epoch"], seq=seq,
                                         plaintext=plaintext, kem=pairing["peer"]["kem"], sign=pairing["signing"]["private"]))
            if len(envelope) > BODY_LIMIT:
                raise ContactsError("Contacts envelope exceeds the relay body limit")
            with self._queue_commit(ident), db:
                db.execute("INSERT INTO outgoing VALUES (?, ?, ?)", (row["handle"], seq_bytes(seq), envelope))
                if ident is not None:
                    db.execute("INSERT INTO queued_text (handle, id, seq) VALUES (?, ?, ?)", (row["handle"], ident, seq_bytes(seq)))
                db.execute("UPDATE channels SET last_put = ? WHERE handle = ?", (seq_bytes(seq), row["handle"]))
            return seq

    def _send_pending(self, db, row, pairing):
        for pending in db.execute("SELECT seq, envelope FROM outgoing WHERE handle = ? ORDER BY seq", (row["handle"],)).fetchall():
            try:
                self._channel_request(row, pairing, "PUT", f'/messages/{_number(pending["seq"])}', pending["envelope"])
            except RelayError as exc:
                if exc.status == 409:
                    self._stop(db, row, "relay message sequence conflict. Pair again.")
                elif exc.status in (404, 410):
                    self._stop(db, row, self._gone_reason(exc))
                if exc.status == 429:
                    return
                raise
            with db:
                db.execute("UPDATE queued_text SET taken=? WHERE handle=? AND seq=?",
                           (time.time(), row["handle"], pending["seq"]))
                db.execute("DELETE FROM outgoing WHERE handle = ? AND seq = ?", (row["handle"], pending["seq"]))

    def _send_queued(self, channel):
        with self._db() as db:
            row = self._row(db, channel)
            self._active(row)
            self._send_pending(db, row, load(row["pairing"]))

    def _store_batch(self, db, row, pairing, messages):
        peer = "b" if row["side"] == "a" else "a"
        received = rejected = 0
        with db:
            for raw in messages:
                try:
                    raw = raw.encode("utf-8")
                    if len(raw) > BODY_LIMIT:
                        raise ValueError("oversized envelope")
                    envelope = load(raw)
                    if not isinstance(envelope, dict):
                        raise ValueError("invalid envelope")
                    seq = seq_bytes(sequence(envelope.get("seq")))
                    ident = envelope.get("id")
                    value = self._crypto("open_message", side=peer, epoch=pairing["epoch"], envelope=envelope,
                                         sign=pairing["peer"]["sign"], kem=pairing["kem"]["private"])
                except (AttributeError, ValueError, RecursionError, InvalidCrypto):
                    rejected += 1
                    continue
                try:
                    body, at = _plaintext(value)
                except ValueError:
                    body = at = None
                old = db.execute("SELECT envelope FROM received WHERE handle = ? AND seq = ?", (row["handle"], seq)).fetchone()
                if old:
                    if old["envelope"] != raw:
                        raise _SequenceConflict
                    db.execute("UPDATE received SET ack_pending = 1 WHERE handle = ? AND seq = ?", (row["handle"], seq))
                    continue
                duplicate = db.execute("SELECT 1 FROM received WHERE handle = ? AND id = ?", (row["handle"], ident)).fetchone()
                db.execute("INSERT INTO received VALUES (?, ?, ?, ?, ?, ?, 1)",
                           (row["handle"], seq, raw, ident, None if duplicate else body, None if duplicate else at))
                received += int(not duplicate and body is not None)
        return received, rejected

    def _acknowledge(self, db, row, pairing):
        handle = row["handle"]
        pending = db.execute("SELECT seq FROM received WHERE handle = ? AND ack_pending = 1 ORDER BY seq",
                             (handle,)).fetchall()
        if not pending:
            return
        highest = _number(db.execute("SELECT max(seq) FROM received WHERE handle = ?", (handle,)).fetchone()[0])
        text = dump({"max": highest, "missing": list(islice(self._gaps(db, handle), RECEIPT_RANGES))}).decode("utf-8")
        sig = self._crypto("sign_receipt", side=row["side"], epoch=pairing["epoch"],
                           key=pairing["signing"]["private"], text=text)
        for start in range(0, len(pending), 20):
            sequences = [record["seq"] for record in pending[start:start + 20]]
            # The local high-water mark must survive an ACK whose response is lost.
            with db:
                db.execute("UPDATE channels SET last_ack = max(last_ack, ?) WHERE handle = ?", (sequences[-1], handle))
            self._channel_request(row, pairing, "POST", "/ack",
                                  dump({"seqs": list(map(_number, sequences)), "receipt": {"text": text, "sig": sig}}))
            with db:
                db.executemany("UPDATE received SET ack_pending = 0 WHERE handle = ? AND seq = ?",
                               [(handle, seq) for seq in sequences])

    def _record_receipt(self, db, row, pairing, peer, receipt):
        if not isinstance(receipt, dict) or set(receipt) != {"text", "sig"} or not isinstance(receipt["text"], str):
            return
        text = receipt["text"]
        try:
            raw = text.encode("utf-8")
            if len(raw) > RECEIPT_LIMIT:
                return
            value = load(raw)
            if not isinstance(value, dict) or set(value) != {"max", "missing"}:
                return
            highest = sequence(value["max"])
            missing = value["missing"]
            if not isinstance(missing, list) or len(missing) > RECEIPT_RANGES:
                return
            previous = -1
            for span in missing:
                if not isinstance(span, list) or len(span) != 2:
                    return
                start, end = span
                if not previous + 1 < sequence(start) <= sequence(end) < highest:
                    return
                previous = end
            current = pairing.get("receipt", {"max": 0, "confirmed": [], "missing": []})
            if highest < current["max"]:
                return
            self._crypto("verify_receipt", side=peer, epoch=pairing["epoch"], key=pairing["peer"]["sign"],
                         text=text, signature=receipt["sig"])
        except (ValueError, TypeError, RecursionError, InvalidCrypto):
            return
        if highest > _number(row["last_put"]):
            self._stop(db, row, "local state was restored. Pair again.")
            raise ContactsError("Contacts local state was restored. Pair again.")

        # A full set of ranges may omit later gaps. Only its prefix and max prove delivery.
        covered = missing[-1][1] if len(missing) == RECEIPT_RANGES else highest
        confirmed = _merge_ranges(current["confirmed"], _uncovered(missing, covered), [(highest, highest)])
        # A same-max receipt can fill gaps. A replay cannot undo proven delivery.
        absent = _merge_ranges(current["missing"], missing)
        present_or_unknown = _merge_ranges(confirmed, _uncovered(absent, highest))
        missing = list(_uncovered(present_or_unknown, highest))
        proof = {"max": highest, "confirmed": [list(span) for span in confirmed], "missing": [list(span) for span in missing]}
        if proof != current:
            pairing["receipt"] = proof
            with db:
                self._save(db, row, pairing)

    def sync(self, channel):
        """Poll the channel, send queued messages, then commit and acknowledge the batch."""
        with self._db() as db:
            row = self._row(db, channel)
            self._active(row)
            pairing = load(row["pairing"])
            batch = self._fetch(db, row, pairing, "/messages")
            remote = batch.get("channel")
            if not isinstance(remote, dict):
                raise ContactsError("invalid Contacts relay channel")
            self._check_remote(db, row, pairing, remote)
            peer = "b" if row["side"] == "a" else "a"
            peer_confirm = remote.get("confirm_" + peer)
            known_confirm = pairing.get("peer_confirm")
            if known_confirm is None:
                # Active rows saved before the peer signature was retained still verify it under the fixed key.
                try:
                    self._crypto("verify_confirm", side=peer, epoch=pairing["epoch"], key=pairing["peer"]["sign"],
                                 signature=peer_confirm)
                except InvalidCrypto:
                    pass
                else:
                    known_confirm = peer_confirm
            if (remote.get("transport_" + peer) != pairing["peer"]["transport"]
                    or remote.get("transport_" + row["side"]) != pairing["transport"]["public"]
                    or remote.get("confirm_" + row["side"]) != pairing["confirm"]
                    or known_confirm is None or known_confirm != peer_confirm):
                self._retire(db, row, pairing, "relay transport or confirmation changed")
                raise ContactsError("Contacts peer keys or confirmation changed. Pair again.")
            self._record_receipt(db, row, pairing, peer, remote.get("receipt_" + peer))
            try:
                highest = max(sequence(remote["last_put"][peer], minimum=0), _number(row["peer_last_put"]))
            except (KeyError, TypeError, ValueError):
                raise ContactsError("invalid Contacts relay counters") from None
            self._send_pending(db, row, pairing)
            if self._guard:
                self._guard()
            messages, more = batch.get("messages"), batch.get("more")
            if not isinstance(messages, list) or len(messages) > 20 or type(more) is not bool:
                raise ContactsError("invalid Contacts relay message batch")
            try:
                received, rejected = self._store_batch(db, row, pairing, messages)
            except _SequenceConflict:
                self._stop(db, row, "received message sequence conflict. Pair again.")
                raise ContactsError("Contacts received message sequence conflict. Pair again.") from None
            if more:
                highest = _number(row["peer_last_put"])
            elif highest != _number(row["peer_last_put"]):
                with db:
                    db.execute("UPDATE channels SET peer_last_put = ? WHERE handle = ?", (seq_bytes(highest), row["handle"]))
            self._acknowledge(db, row, pairing)
            return {"received": received, "rejected": rejected, "more": more,
                    "gaps": list(self._gaps(db, row["handle"], highest))}

    @staticmethod
    def _gaps(db, handle, highest=0):
        sequences = (_number(record["seq"]) for record in
                     db.execute("SELECT seq FROM received WHERE handle = ? ORDER BY seq", (handle,)))
        return _uncovered(((seq, seq) for seq in sequences), highest)

    @staticmethod
    def _send_ranges(db, row):
        handle = row["handle"]
        pending, first = db.execute("SELECT count(*), min(seq) FROM outgoing WHERE handle = ?", (handle,)).fetchone()
        receipt = load(row["pairing"]).get("receipt", {"max": 0, "confirmed": [], "missing": []})
        highest = max(receipt["max"], _number(first) - 1 if first else _number(row["last_put"]))
        sent = {key: [tuple(span) for span in receipt[key]] for key in ("confirmed", "missing")}
        sent["unconfirmed"] = list(_uncovered(_merge_ranges(sent["confirmed"], sent["missing"]), highest))
        return pending, sent

    def status(self, channel):
        with self._db() as db:
            row = self._row(db, channel)
            handle = row["handle"]
            pending, sent = self._send_ranges(db, row)
            messages = [{"seq": _number(message["seq"]), "id": message["id"], "body": message["body"], "at": message["at"]}
                        for message in db.execute("SELECT seq, id, body, at FROM received WHERE handle = ? AND body IS NOT NULL ORDER BY seq",
                                                  (handle,))]
            return {"state": row["state"], "reason": row["reason"], "pending": pending,
                    "messages": messages, "gaps": list(self._gaps(db, handle, _number(row["peer_last_put"]))), "sent": sent}


class _SequenceConflict(Exception):
    pass
