"""A minimal MQTT 3.1.1 client over TLS, for supervisor/cloud.py. Stdlib only.

It does one thing: connect to a server that was approved, listen on one exact topic, publish there and wait for an
answer until a deadline. No background thread, no reconnect of its own, no discovery and nothing listening: when a call
ends, its socket is closed. A library (paho-mqtt) would bring its own thread, reconnects and name lookups, which are
what must not happen here (docs/safety.md, "Cloud devices").

Every connection resolves the name afresh, refuses it unless every address is public, connects to one of those very
addresses and checks the certificate for the name. The tailnet is refused too, whatever the instance was granted."""
from __future__ import annotations

import os
import socket
import ssl
import struct
import time
from typing import Callable

CONNECT_TIMEOUT_S = 10
PACKET_MAX = 1_000_000
KEEPALIVE_S = 60         # longer than any call: no ping is needed
PROTOCOL = 4             # 3.1.1
CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, DISCONNECT = 1, 2, 3, 4, 8, 9, 14
REASONS = {1: "it does not speak MQTT 3.1.1", 2: "it refused the client id", 3: "it is not available",
           4: "it refused the user name or password", 5: "it did not authorise the session"}


class Lost(OSError):
    """The connection failed or ended before an answer: the cloud is not available now."""


class Refused(Exception):
    """The server answered no. `code` is CONNACK's, 128 for a refused subscription."""

    def __init__(self, code: int):
        self.code = code
        super().__init__(REASONS.get(code, "it refused the topic" if code == 128 else f"it refused with code {code}"))


class NotAllowed(PermissionError):
    """The destination may not be used: a non-public address or a certificate that is not the server's."""


def public_addresses(host: str, port: int) -> list[str]:
    """The addresses host:port resolves to now, or NotAllowed unless every one is public (never the LAN, localhost,
    link-local or the tailnet). Unlike broker.resolve_public, no grant opens an exception."""
    from .egress import Refused as Private, public_address
    try:
        return public_address(host, port)
    except Private as e:
        if isinstance(e.__cause__, socket.gaierror):
            raise Lost(f"cannot resolve {host}") from None
        raise NotAllowed(f"{host}:{port} is not a public address: refused") from None


def context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()           # the certificate and the name are both checked
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def dial(host: str, port: int, deadline: float, record: Callable[..., None]) -> ssl.SSLSocket:
    """A TLS connection to a server, checked and logged (`record(host, port, address=…, refused=…)`)."""
    try:
        addresses = public_addresses(host, port)
    except (NotAllowed, Lost) as e:
        record(host, port, refused=str(e))
        raise
    why = "no address"
    for address in addresses:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        raw = None
        try:
            raw = socket.create_connection((address, port), timeout=min(left, CONNECT_TIMEOUT_S))
            raw.settimeout(max(0.1, min(deadline - time.monotonic(), CONNECT_TIMEOUT_S)))
            tls = context().wrap_socket(raw, server_hostname=host)
        except ssl.SSLCertVerificationError:
            raw.close()
            record(host, port, address=address, refused="its certificate is not valid for that name")
            raise NotAllowed(f"the certificate of {host}:{port} is not valid for that name: nothing was sent") from None
        except OSError as e:
            if raw is not None:
                raw.close()
            why = type(e).__name__
            continue
        record(host, port, address=address)
        return tls
    record(host, port, refused=f"connection failed: {why}")
    raise Lost(f"cannot connect to {host}:{port} ({why})")


def _text(value: str | bytes) -> bytes:
    raw = value.encode() if isinstance(value, str) else value
    if len(raw) > 65535:
        raise ValueError("an MQTT text is at most 65535 bytes")
    return struct.pack(">H", len(raw)) + raw


def packet(kind: int, flags: int, body: bytes) -> bytes:
    size, out = len(body), bytearray([kind << 4 | flags])
    while True:
        size, digit = divmod(size, 128)
        out.append(digit | (128 if size else 0))
        if not size:
            return bytes(out) + body


class Session:
    """One connection, for one call. `topic` is the only one it listens on and hands over."""

    def __init__(self, sock, deadline: float):
        self.sock, self.deadline, self.buffer, self.topic = sock, deadline, b"", ""

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.sock.settimeout(1)
            self.sock.sendall(packet(DISCONNECT, 0, b""))
        except (OSError, ValueError):
            pass
        self.sock.close()

    def _left(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    def _send(self, raw: bytes) -> None:
        self.sock.settimeout(self._left())
        self.sock.sendall(raw)

    def _take(self, n: int) -> bytes:
        while len(self.buffer) < n:
            self.sock.settimeout(self._left())
            got = self.sock.recv(65536)
            if not got:
                raise Lost("the server closed the connection")
            self.buffer += got
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def _next(self) -> tuple[int, int, bytes]:
        head, size, shift = self._take(1)[0], 0, 0
        while True:
            digit = self._take(1)[0]
            size |= (digit & 127) << shift
            if not digit & 128:
                break
            shift += 7
            if shift > 21:
                raise Lost("the server does not speak MQTT")
        if size > PACKET_MAX:
            raise Lost("the server sent too large a message")
        return head >> 4, head & 15, self._take(size)

    def _expect(self, kind: int) -> bytes:
        while True:
            got, flags, body = self._next()
            if got == kind and not flags:
                return body
            if got != PUBLISH or kind == CONNACK:                   # a retained message may come before the SUBACK
                raise Lost("the server does not speak MQTT")

    def open(self, username: str, password: str, client_id: str = "") -> None:
        client_id = client_id or "shaft" + os.urandom(8).hex()
        body = _text("MQTT") + bytes([PROTOCOL, 0b11000010]) + struct.pack(">H", KEEPALIVE_S)   # clean, no will
        self._send(packet(CONNECT, 0, body + _text(client_id) + _text(username) + _text(password)))
        answer = self._expect(CONNACK)
        if len(answer) != 2:
            raise Lost("the server does not speak MQTT")
        if answer[1]:
            raise Refused(answer[1])

    def listen(self, topic: str) -> None:
        self.topic = topic
        self._send(packet(SUBSCRIBE, 2, struct.pack(">H", 1) + _text(topic) + b"\0"))
        answer = self._expect(SUBACK)
        if len(answer) != 3 or answer[:2] != b"\0\1":
            raise Lost("the server does not speak MQTT")
        if answer[2] > 2:
            raise Refused(128)

    def publish(self, topic: str, payload: bytes) -> None:
        self._send(packet(PUBLISH, 0, _text(topic) + payload))

    def receive(self) -> bytes:
        """The next message on this session's own topic. Anything on another topic is dropped unread."""
        while True:
            kind, flags, body = self._next()
            if kind != PUBLISH:
                continue
            if len(body) < 2 or flags >> 1 & 3 == 3:
                raise Lost("the server does not speak MQTT")
            size = struct.unpack(">H", body[:2])[0]
            topic, rest = body[2:2 + size], body[2 + size:]
            if flags >> 1 & 3:                   # QoS above what was asked for: its packet id, acknowledged at 1
                number, rest = rest[:2], rest[2:]
                if flags >> 1 & 3 == 1:
                    self._send(packet(PUBACK, 0, number))
            if topic == self.topic.encode() and not flags & 1:   # a retained one answers an earlier request
                return rest
