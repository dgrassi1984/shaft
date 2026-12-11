"""In-memory Contacts mailbox for protocol tests."""
from collections import defaultdict, deque
from contextlib import contextmanager
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit

from supervisor.contacts_link import InvalidCrypto
from supervisor.contacts_wire import BODY_LIMIT, RECEIPT_LIMIT, b64, dump, load, sequence, unb64


class Mailbox:
    def __init__(self, crypto, admin_key):
        self.crypto = crypto
        self.admin_key = admin_key
        self.id_secret = secrets.token_bytes(32)
        self.channels = {}
        self.creates = {}
        self.hooks = defaultdict(deque)
        self.seen = []
        self.clock_offset = 0

    def now(self):
        return int(time.time()) + self.clock_offset

    def hook(self, method, path, callback):
        """Mutate or replace the next response after processing the request."""
        self.hooks[(method, path)].append(callback)

    def drop(self, method, path):
        self.hook(method, path, lambda _status, _body: None)

    def delay(self, method, path, seconds):
        def pause(status, body):
            time.sleep(seconds)
            return status, body
        self.hook(method, path, pause)

    def transform_messages(self, channel, transform):
        def change(status, body):
            body["messages"] = transform(body["messages"])
            return status, body
        self.hook("GET", f"/v1/channels/{channel}/messages", change)

    @staticmethod
    def error(status, code):
        return status, {"error": code}

    def _channel_id(self, nonce):
        return b64(nonce + hmac.digest(self.id_secret, nonce, "sha256")[:8])

    def _verify(self, method, path, raw, headers, keys):
        side = headers.get("X-Shaft-Side")
        try:
            stamp = headers["X-Shaft-Time"]
            signature = headers["X-Shaft-Sig"]
            if str(int(stamp)) != stamp:
                return self.error(401, "signature")
            self.crypto("verify_request", key=keys[side], signature=signature, origin=self.origin,
                        method=method, path=path, time=stamp, body=b64(raw))
        except (InvalidCrypto, KeyError, TypeError, ValueError):
            return self.error(401, "signature")
        if abs(int(stamp) - self.now()) > 300:
            return 401, {"error": "clock", "now": self.now()}
        return None

    def _create(self, method, path, raw, headers, value):
        invalid = self._verify(method, path, raw, headers, {"admin": self.admin_key})
        if invalid:
            return invalid
        request_id = value["request_id"]
        if request_id in self.creates:
            return 201, {"channel": self.creates[request_id]}
        now = self.now()
        if type(value["expires"]) is not int or not now < value["expires"] <= now + 86400:
            return self.error(400, "expires")
        unb64(value["transport"], 32)
        unb64(value["redeem_hash"], 32)
        for channel in self.channels.values():
            self._expire(channel)
        if sum("deleted" not in channel for channel in self.channels.values()) >= 100:
            return self.error(429, "full")
        ident = self._channel_id(secrets.token_bytes(16))
        self.creates[request_id] = ident
        self.channels[ident] = {
            "keys": {"a": value["transport"]}, "redeem_hash": value["redeem_hash"], "expires": value["expires"],
            "last_put": {"a": 0, "b": 0}, "last_ack": {"a": 0, "b": 0},
            "hello": {"a": None, "b": None}, "confirm": {"a": None, "b": None},
            "receipt": {"a": None, "b": None},
            "slots": {"a": {}, "b": {}}, "signed_at": now, "requests": deque(),
        }
        return 201, {"channel": ident}

    def _expire(self, channel):
        now = self.now()
        if "deleted" in channel:
            return
        active = all(channel["confirm"].values())
        if (not active and now >= channel["expires"]) or (active and now - channel["signed_at"] >= 180 * 86400):
            self._delete(channel, "lost" if active else "expired")
            return
        for slot in channel["slots"].values():
            for seq, (_raw, stamp) in list(slot.items()):
                if now - stamp >= 14 * 86400:
                    del slot[seq]

    def _delete(self, channel, reason="gone"):
        channel.clear()
        channel["deleted"] = self.now()
        channel["reason"] = reason

    @staticmethod
    def _status(channel):
        return {
            "state": "active" if all(channel["confirm"].values()) else "pairing",
            **{f"transport_{s}": channel["keys"].get(s) for s in ("a", "b")},
            **{f"{kind}_{s}": channel[kind][s] for kind in ("hello", "confirm", "receipt") for s in ("a", "b")},
            "last_put": channel["last_put"], "last_ack": channel["last_ack"],
        }

    def _redeem(self, channel, raw, value):
        auth_hash = b64(hashlib.sha256(unb64(value["auth"], 32)).digest())
        if not hmac.compare_digest(auth_hash, channel["redeem_hash"]):
            return self.error(401, "auth")
        if "redeemed" in channel:
            if channel["redeemed"] == raw:
                return 200, {"transport_a": channel["keys"]["a"]}
            return self.error(409, "redeemed")
        unb64(value["transport"], 32)
        if value["transport"] == channel["keys"]["a"]:
            return self.error(409, "conflict")
        unb64(value["hello"])
        channel["keys"]["b"] = value["transport"]
        channel["hello"]["b"] = value["hello"]
        channel["redeemed"] = raw
        return 200, {"transport_a": channel["keys"]["a"]}

    def dispatch(self, method, path, headers, raw):
        if len(raw) > BODY_LIMIT:
            return self.error(413, "body")
        value = load(raw) if raw else {}
        if not isinstance(value, dict):
            return self.error(400, "json")
        if (method, path) == ("POST", "/v1/channels"):
            return self._create(method, path, raw, headers, value)
        parts = urlsplit(path).path.split("/")
        if parts[:3] != ["", "v1", "channels"] or len(parts) < 4:
            return self.error(404, "channel")
        ident = parts[3]
        try:
            expected = self._channel_id(unb64(ident, 24)[:16])
        except ValueError:
            return self.error(404, "channel")
        if not hmac.compare_digest(ident, expected) or ident not in self.channels:
            return self.error(404, "channel")
        channel = self.channels[ident]
        self._expire(channel)
        if "deleted" in channel:
            if self.now() - channel["deleted"] >= 30 * 86400:
                del self.channels[ident]
                return self.error(404, "channel")
            return self.error(410, channel["reason"])
        route = parts[4:]
        redeem = method == "POST" and route == ["redeem"]
        side = headers.get("X-Shaft-Side")
        if not redeem:
            keys = channel["keys"]
            if method == "DELETE" and not route:
                keys = {**keys, "admin": self.admin_key}
            invalid = self._verify(method, path, raw, headers, keys)
            if invalid:
                return invalid
        now = self.now()
        requests = channel["requests"]
        while requests and requests[0] <= now - 3600:
            requests.popleft()
        if len(requests) >= 600:
            return self.error(429, "rate")
        requests.append(now)
        if redeem:
            return self._redeem(channel, raw, value)
        channel["signed_at"] = now
        if method == "DELETE" and not route:
            self._delete(channel, value.get("reason", "gone"))
            return 200, {}
        active = all(channel["confirm"].values())
        if method == "GET" and not route:
            return 200, self._status(channel)
        if method == "PUT" and route in (["hello"], ["confirm"]):
            kind = route[0]
            if not channel["keys"].get("b") or (kind == "confirm" and channel["hello"]["a"] is None):
                return self.error(409, "state")
            unb64(value[kind], 64 if kind == "confirm" else None)
            old = channel[kind][side]
            if old is not None and old != value[kind]:
                return self.error(409, "conflict")
            channel[kind][side] = value[kind]
            return 200, {}
        if method == "GET" and route == ["messages"]:
            slot = channel["slots"][side]
            return 200, {"messages": [slot[seq][0].decode("utf-8") for seq in sorted(slot)[:20]],
                         "more": len(slot) > 20, "channel": self._status(channel)}
        if method == "POST" and route == ["ack"]:
            receipt = value["receipt"]
            if (not isinstance(receipt, dict) or set(receipt) != {"text", "sig"} or not isinstance(receipt["text"], str)
                    or len(receipt["text"].encode("utf-8")) > RECEIPT_LIMIT):
                return self.error(400, "body")
            unb64(receipt["sig"], 64)
            sequences = [sequence(seq) for seq in value["seqs"]]
            channel["receipt"][side] = receipt
            for seq in sequences:
                if channel["slots"][side].pop(seq, None) is not None:
                    channel["last_ack"][side] = max(seq, channel["last_ack"][side])
            return 200, {}
        if method == "PUT" and len(route) == 2 and route[0] == "messages":
            if not active:
                return self.error(409, "pairing")
            seq = sequence(int(route[1]))
            if str(seq) != route[1] or sequence(value["seq"]) != seq:
                return self.error(400, "sequence")
            peer = "b" if side == "a" else "a"
            slot = channel["slots"][peer]
            if seq in slot:
                return (200, {}) if slot[seq][0] == raw else self.error(409, "conflict")
            if seq <= channel["last_put"][side]:
                return 200, {"gone": True}
            if seq != channel["last_put"][side] + 1:
                return self.error(409, "order")
            if len(slot) >= 400:
                return self.error(429, "full")
            slot[seq] = (raw, now)
            channel["last_put"][side] = seq
            return 200, {}
        return self.error(404, "route")

    @contextmanager
    def running(self):
        mailbox = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def respond(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length > BODY_LIMIT:
                    self.send_response(413)
                    self.end_headers()
                    return
                raw = self.rfile.read(length)
                mailbox.seen.append((self.command, self.path, dict(self.headers), raw))
                if (self.command, self.path) == ("GET", "/i"):
                    body = b'<script>location.href="shaft://invite"+location.hash</script>'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                try:
                    result = mailbox.dispatch(self.command, self.path, self.headers, raw)
                except (KeyError, TypeError, ValueError):
                    result = mailbox.error(400, "json")
                hooks = mailbox.hooks[(self.command, self.path)]
                if hooks:
                    result = hooks.popleft()(*result)
                if result is None:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                status, value = result
                body = dump(value)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = do_PUT = do_DELETE = respond

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            self.origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                yield self
            finally:
                server.shutdown()
                thread.join()
