"""Cloud devices against canned HTTPS and a loopback-only TLS MQTT broker."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import json
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from supervisor import __main__ as cli
from supervisor import broker, cloud, cloud_format, core, egress, logins, mqtt, telegram
from supervisor.broker import Broker, ReplayBroker

KEY, DEVICE = "roverbot", "rover-1"
USER, PASSWORD = "operator@example.com", "invented sign-in password"
TOKEN, LOCAL_KEY = "invented-session-token", "invented-device-key"
HOST, PORT = "mqtt.example.com", 8883
LOOPBACK, PUBLIC = "127.0.0.1", "8.8.8.8"
SALT = "fixture-salt-74!"
TOKENS = dict(token=TOKEN, u="account-part", s="session-part", h="signing-part",
              k="routing-part", address=f"{HOST}:{PORT}")
HOME = "example-home"
FIXED = dict(now=1700000000, id=12345, seq=67890, random=13579, nonce="sample-nonce")
STAMP = [5, 6, 3, 7, 1, 2, 0, 4]
STATE = {"charge": 73}


def key_recipe(stamp):
    return [{"name": "stamp", "text": "{{" + stamp + "}}", "do": ["hex8", {"pick": STAMP}]},
            {"name": "key", "text": "{{stamp}}{{local_key}}" + SALT, "do": ["md5"]}]


RECIPE = dict(
    hosts=["service.example.com", "api.example.com"],
    login={"url": "https://service.example.com/api/v1/login",
           "query": {"username": "{{username}}", "password": "{{password}}", "needtwostepauth": "false"},
           "headers": {"header_clientid": "abc"}},
    tokens={"token": "data.token", "u": "data.account.u", "s": "data.account.s",
            "h": "data.account.h", "k": "data.account.k", "address": "data.account.r.m"},
    mqtt={
        "steps": [
            {"url": "https://service.example.com/api/v1/home",
             "headers": {"Authorization": "{{token}}"}, "keep": {"home": "data.homeId"}},
            {"url": "https://api.example.com/v1/homes/{{home}}",
             "derive": [{"name": "path", "text": "/v1/homes/{{home}}", "do": ["md5", "hex"]},
                        {"name": "mac", "text": "{{u}}:{{s}}:{{nonce}}:{{now}}:{{path}}::",
                         "do": [{"hmac_sha256": "{{h}}"}, "base64"]}],
             "headers": {"Authorization": 'Hawk id="{{u}}",s="{{s}}",ts="{{now}}",nonce="{{nonce}}",mac="{{mac}}"'},
             "devices": {"at": ["result.devices", "result.receivedDevices"], "id": "id",
                         "name": "name", "keep": {"local_key": "localKey"}}}],
        "derive": [
            {"name": "user", "text": "{{u}}:{{k}}", "do": ["md5", "hex", {"cut": [2, 10]}]},
            {"name": "pass", "text": "{{s}}:{{k}}", "do": ["md5", "hex", {"cut": [16, 32]}]},
            {"name": "endpoint", "text": "{{k}}", "do": ["md5", {"cut": [8, 14]}, "base64"]}],
        "servers": [f"{HOST}:{PORT}"], "server": "{{address}}",
        "connect": {"username": "{{user}}", "password": "{{pass}}"},
        "publish": "rover/in/{{u}}/{{user}}/{{device}}", "subscribe": "rover/out/{{u}}/{{user}}/{{device}}",
        "message": {
            "derive": key_recipe("now") + [{"name": "secret", "text": "{{nonce}}", "do": ["md5", "hex"]}],
            "json": {"dps": {"101": {"$json": {"id": "{{id}}", "method": {"$value": "method"},
                                              "params": {"$value": "params"},
                                              "security": {"endpoint": "{{endpoint}}", "nonce": "{{secret}}"}}}},
                     "t": "{{now}}"},
            "cipher": {"name": "aes-128-ecb", "key": "{{key}}"},
            "frame": [{"text": "1.0"}, {"u32": "{{seq}}"}, {"u32": "{{random}}"}, {"u32": "{{now}}"},
                      {"u16": 101}, {"size": "u16"}, {"body": True}, {"crc32": "u32"}]},
        "answer": {
            "frame": [{"skip": 11}, {"u32": "at"}, {"u16": "protocol"}, {"size": "u16"},
                      {"body": True}, {"crc32": "u32"}],
            "derive": key_recipe("at"), "cipher": {"name": "aes-128-ecb", "key": "{{key}}"},
            "match": {"dps.102.id": "{{id}}"}, "result": "dps.102.result", "error": "dps.102.error"},
        "actions": {
            "status": {"kind": "read", "about": "State", "send": {"method": "get_status", "params": []}},
            "clean_rooms": {"kind": "command", "about": "Clean rooms",
                            "send": {"method": "clean_rooms", "params": ["{{rooms}}"]},
                            "args": {"rooms": {"min": 1, "max": 40, "list": 10}}}},
    })


def md5(text):
    return hashlib.md5(text.encode())


MQTT_USER = md5(f"{TOKENS['u']}:{TOKENS['k']}").hexdigest()[2:10]
MQTT_PASSWORD = md5(f"{TOKENS['s']}:{TOKENS['k']}").hexdigest()[16:32]
PUBLISH = f"rover/in/{TOKENS['u']}/{MQTT_USER}/{DEVICE}"
SUBSCRIBE = f"rover/out/{TOKENS['u']}/{MQTT_USER}/{DEVICE}"


def wire_json(value):
    return json.dumps(value, separators=(",", ":")).encode()


def cipher(data, stamp, encrypt):
    picked = "".join(f"{stamp:08x}"[i] for i in STAMP)
    return cloud_format.aes("aes-128-ecb", md5(picked + LOCAL_KEY + SALT).digest(), None, data, encrypt)


def frame(body, protocol=101):
    raw = struct.pack(">3sIIIHH", b"1.0", FIXED["seq"], FIXED["random"], FIXED["now"], protocol, len(body)) + body
    return raw + struct.pack(">I", binascii.crc32(raw))


def request_body(method, params):
    security = {"endpoint": base64.b64encode(md5(TOKENS["k"]).digest()[8:14]).decode(),
                "nonce": md5(FIXED["nonce"]).hexdigest()}
    request = dict(id=FIXED["id"], method=method, params=params, security=security)
    return {"dps": {"101": wire_json(request).decode()}, "t": FIXED["now"]}


def answer_frame(result, ident=FIXED["id"]):
    data = {"dps": {"102": wire_json(dict(id=ident, result=result)).decode()}}
    return frame(cipher(wire_json(data), FIXED["now"], True), protocol=102)


def mqtt_text(value):
    raw = value.encode()
    return struct.pack(">H", len(raw)) + raw


def packet(header, body):
    size = len(body)
    length = bytearray()
    while size >= 128:
        length.append((size & 127) | 128)
        size >>= 7
    return bytes([header, *length, size]) + body


def receive(sock):
    def take(size):
        raw = bytearray()
        while len(raw) < size:
            part = sock.recv(size - len(raw))
            if not part:
                raise EOFError("MQTT peer closed before the packet was complete")
            raw.extend(part)
        return bytes(raw)

    header = take(1)[0]
    size = 0
    for shift in range(0, 28, 7):
        digit = take(1)[0]
        size |= (digit & 127) << shift
        if digit < 128:
            return header, take(size)
    raise ValueError("invalid MQTT remaining length")


_active_test = None


def audit_connect(event, args):
    test = _active_test
    if test is not None and event == "socket.connect":
        address = args[1]
        test.connections.append(address)
        if test.loopback is None or address != test.loopback:
            raise AssertionError(f"unexpected socket.connect to {address!r}")


sys.addaudithook(audit_connect)


class Response(io.BytesIO):
    headers = {}

    def __init__(self, value, status=200):
        super().__init__(wire_json(value))
        self.status = status


class HTTPS:
    def __init__(self, test):
        self.test = test
        self.requests = []
        self.address = TOKENS["address"]
        self.on_sign_in = None
        self.step_status = 200
        self.local_fields = {}

    def open(self, req, *, timeout):
        test = self.test
        url = urlsplit(req.full_url)
        test.assertEqual(url.scheme, "https")
        test.assertEqual(url.port, None)
        route = (url.hostname, url.path)
        test.assertIn(route, test.routes)
        self.requests.append(route)
        # Exercise the actual pinned opener's resolver and egress callback without an HTTP socket.
        with mock.patch.object(broker, "socket", mock.Mock(wraps=socket)) as fake_socket:
            fake_socket.create_connection.return_value = object()
            broker._connect_public((url.hostname, 443), timeout)
            fake_socket.create_connection.assert_called_once_with((PUBLIC, 443), timeout, None)
        if route == test.routes[0]:
            test.assertEqual(parse_qs(url.query), {"username": [USER], "password": [PASSWORD],
                                                  "needtwostepauth": ["false"]})
            if self.on_sign_in:
                self.on_sign_in()
            return Response({"data": {"token": TOKEN, "account": {
                **{k: TOKENS[k] for k in ("u", "s", "h", "k")}, "r": {"m": self.address}}}})
        if route == test.routes[1]:
            test.assertEqual(req.get_header("Authorization"), TOKEN)
            return Response({"data": {"homeId": HOME, **self.local_fields}}, self.step_status)
        test.assertEqual(req.get_header("Authorization"), home_auth())
        row = dict(id=DEVICE, name="Rover", localKey=LOCAL_KEY, **self.local_fields)
        return Response({"result": {"devices": [row], **self.local_fields}})


def home_auth():
    path = md5(f"/v1/homes/{HOME}").hexdigest()
    u, s, nonce, now = TOKENS["u"], TOKENS["s"], FIXED["nonce"], FIXED["now"]
    signed = f"{u}:{s}:{nonce}:{now}:{path}::".encode()
    mac = base64.b64encode(hmac.digest(TOKENS["h"].encode(), signed, "sha256")).decode()
    return f'Hawk id="{u}",s="{s}",ts="{now}",nonce="{nonce}",mac="{mac}"'


class CloudTest(unittest.TestCase):
    routes = [("service.example.com", "/api/v1/login"), ("service.example.com", "/api/v1/home"),
              ("api.example.com", f"/v1/homes/{HOME}")]
    tools = ("cloud_read", "cloud_command")

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="shaft-cloud-tls-")
        cls.addClassCleanup(tmp.cleanup)
        cls.certs = {}
        for host in (HOST, "other.example.com"):
            conf, cert, key = (Path(tmp.name) / f"{host}.{ext}" for ext in ("cnf", "pem", "key"))
            conf.write_text(f"[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n"
                            f"[dn]\nCN={host}\n[ext]\nsubjectAltName=DNS:{host}\n")
            subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                            "-config", str(conf), "-keyout", str(key), "-out", str(cert)],
                           check=True, capture_output=True, timeout=10)
            cls.certs[host] = cert, key

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shaft-cloud-")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.root = self.project / "instances" / "wisp"
        self.root.mkdir(parents=True)
        self.log = self.project / "broker.log"
        self.connections, self.dials, self.publications, self.connects = [], [], [], []
        self.loopback = None
        self.initial_threads = set(threading.enumerate())
        self.https = HTTPS(self)
        self.listener_thread = None
        self.original_create = socket.create_connection
        self.original_public = mqtt.public_addresses
        self.patch(core, "SUP_DIR", self.project / ".supervisor")
        self.patch(core, "SETTINGS_FILE", core.SUP_DIR / "settings.env")
        self.patch(core, "INSTANCES", self.root.parent)
        self.patch(core, "PROJECT", self.project)
        self.patch(telegram, "reachable", return_value="")
        self.patch(broker, "_opener_no_redirects", self.https)
        self.patch(cloud_format, "fresh", lambda: dict(FIXED))
        self.patch(cloud, "CALL_S", 3)
        self.dns = self.patch(socket, "getaddrinfo", side_effect=self.addresses)
        self.resolve = self.patch(mqtt, "public_addresses", return_value=[LOOPBACK])
        # mqtt.socket is the socket module. The HTTPS stub scopes its own fake dial to broker.socket.
        self.patch(mqtt.socket, "create_connection", self.connect)
        global _active_test
        _active_test = self
        self.addCleanup(self.stop_audit)
        self.b = Broker("wisp", self.project, {}, self.log)

    def stop_audit(self):
        global _active_test
        _active_test = None

    def patch(self, obj, name, *args, **kwargs):
        patch = mock.patch.object(obj, name, *args, **kwargs)
        self.addCleanup(patch.stop)
        return patch.start()

    def addresses(self, host, port, family=0, type=0, proto=0, flags=0):
        self.assertIn(host, (LOOPBACK, HOST, "service.example.com", "api.example.com"))
        return self.addrinfo(port, [LOOPBACK if host == LOOPBACK else PUBLIC])

    @staticmethod
    def addrinfo(port, addresses):
        return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port, 0, 0))
                if ":" in ip else (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))
                for ip in addresses]

    def connect(self, address, *args, **kwargs):
        self.dials.append(address)
        self.assertEqual(address, (LOOPBACK, PORT))
        self.assertIsNotNone(self.loopback)
        return self.original_create((address[0], self.loopback[1]), *args, **kwargs)

    @contextmanager
    def server(self, *modes, certificate=HOST, trust=True, method="get_status", params=(), result=STATE):
        cert, key = self.certs[certificate]
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        client = mqtt.context()
        if trust:
            client.load_verify_locations(cafile=str(cert))
        with socket.socket() as listener:
            try:
                listener.bind((LOOPBACK, 0))
                if modes:
                    listener.listen()
            except PermissionError as exc:
                self.skipTest(f"loopback MQTT socket unavailable: {exc}")
            self.loopback = listener.getsockname()
            listener.settimeout(0.1)
            stop = threading.Event()
            errors = []

            def serve():
                try:
                    for mode in modes:
                        while not stop.is_set():
                            try:
                                raw, _ = listener.accept()
                                break
                            except TimeoutError:
                                continue
                        else:
                            return
                        with raw:
                            if mode == "close":
                                continue
                            raw.settimeout(3)
                            try:
                                conn = tls.wrap_socket(raw, server_side=True)
                            except ssl.SSLError:
                                if mode == "bad-certificate":
                                    continue
                                raise
                            with conn:
                                self.exchange(conn, mode, method, list(params), result)
                except Exception as exc:
                    errors.append(exc)

            thread = threading.Thread(target=serve, name="fake-cloud-mqtt", daemon=True) if modes else None
            if thread:
                self.listener_thread = thread
                thread.start()
            try:
                with mock.patch.object(mqtt, "context", return_value=client):
                    yield
            finally:
                stop.set()
                if thread:
                    thread.join(4)
                    self.assertFalse(thread.is_alive(), "fake MQTT broker did not stop")
                self.assertEqual(errors, [])
                self.assert_threads()
                self.loopback = None

    def exchange(self, conn, mode, method, params, result):
        head, body = receive(conn)
        self.connects.append(head)
        prefix = mqtt_text("MQTT") + b"\x04\xc2\x00\x3c"
        self.assertEqual((head, body[:len(prefix)]), (0x10, prefix))
        offset = len(prefix)
        size = struct.unpack_from(">H", body, offset)[0]
        self.assertRegex(body[offset + 2:offset + 2 + size], rb"^shaft[0-9a-f]{16}$")
        self.assertEqual(body[offset + 2 + size:], mqtt_text(MQTT_USER) + mqtt_text(MQTT_PASSWORD))
        conn.sendall(packet(0x20, b"\0\5" if mode == "refuse" else b"\0\0"))
        if mode == "refuse":
            self.assertEqual(receive(conn), (0xe0, b""))
            return
        self.assertEqual(receive(conn), (0x82, b"\0\1" + mqtt_text(SUBSCRIBE) + b"\0"))
        conn.sendall(packet(0x90, b"\0\1\0"))
        head, body = receive(conn)
        self.assertEqual(head, 0x30)
        topic = mqtt_text(PUBLISH)
        self.assertEqual(body[:len(topic)], topic)
        payload = body[len(topic):]
        version, seq, rand, stamp, code, size = struct.unpack_from(">3sIIIHH", payload)
        self.assertEqual((version, seq, rand, stamp, code, size),
                         (b"1.0", FIXED["seq"], FIXED["random"], FIXED["now"], 101, len(payload) - 23))
        self.assertEqual(struct.unpack_from(">I", payload, len(payload) - 4)[0], binascii.crc32(payload[:-4]))
        decoded = json.loads(cipher(payload[19:-4], stamp, False))
        self.assertEqual(decoded, request_body(method, params))
        self.publications.append(decoded)
        if mode == "drop":
            return
        if mode == "noise":
            wrong = answer_frame({"wrong": True})
            for channel, raw in (("rover/unrelated", wrong), (SUBSCRIBE, answer_frame(None, FIXED["id"] + 1)),
                                 (SUBSCRIBE, wrong[:-1] + bytes([wrong[-1] ^ 1])),
                                 (SUBSCRIBE, frame(b"not a cipher block", protocol=102))):
                conn.sendall(packet(0x30, mqtt_text(channel) + raw))
        if mode != "silent":
            conn.sendall(packet(0x30, mqtt_text(SUBSCRIBE) + answer_frame(result)))
        self.assertEqual(receive(conn), (0xe0, b""))

    def assert_threads(self):
        self.assertEqual(set(threading.enumerate()) - self.initial_threads - {self.listener_thread}, set())

    def assert_connections(self, count):
        self.assertEqual(self.dials, [(LOOPBACK, PORT)] * count)
        self.assertEqual(self.connections, [self.loopback] * count)
        self.assert_threads()

    def quiet(self, count):
        self.assert_connections(count)
        time.sleep(1)
        self.assert_connections(count)

    def entry(self):
        return core.read_secrets(self.root)[KEY]

    def change(self, edit):
        core._change_secrets(self.root, lambda store: edit(store[KEY]))

    def fill(self):
        logins.fill(self.root, KEY, USER, PASSWORD, logins.shown(self.entry())["digest"])

    def grant(self, ids=(DEVICE,), commands=False):
        cloud.set_grant(self.root, KEY, list(ids), commands, logins.digest(self.entry()["recipe"]))

    def ready(self, commands=False, grant=True):
        self.ok("secret_login", name=KEY, **deepcopy(RECIPE))
        self.fill()
        if grant:
            # Previously discovered metadata can outlive a session. The operator still grants it explicitly.
            self.change(lambda entry: entry.update(devices=[dict(id=DEVICE, name="Rover")]))
            self.grant(commands=commands)

    def ok(self, tool, **args):
        reply = self.b.call(tool, args)
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def refused(self, tool, pattern, **args):
        self.assert_refusal(self.b.call(tool, args), pattern)

    def assert_refusal(self, reply, pattern):
        self.assertFalse(reply["ok"], reply)
        self.assertRegex(reply["error"], pattern)

    def action(self, reply_status="ok", *, command=False):
        tool, args = self.action_args(command)
        reply = json.loads(self.ok(tool, **args))
        self.assertEqual(reply["status"], reply_status, reply)
        self.assert_threads()
        return reply

    @staticmethod
    def action_args(command):
        if command:
            return "cloud_command", dict(login=KEY, action="clean_rooms", args={"rooms": [2, 4]})
        return "cloud_read", dict(login=KEY, action="status")

    def egress_rows(self):
        return egress.recent(egress.log_path("wisp"))

    def test_cold_start(self):
        self.ready()
        self.assertNotIn("session", self.entry())
        hidden = (PASSWORD, TOKEN, LOCAL_KEY, PUBLISH, SUBSCRIBE, MQTT_USER, MQTT_PASSWORD)
        # Echo secrets as well as a real result so the absence checks exercise masking.
        result = {**STATE, "echo": list(hidden)}
        with self.server("answer", result=result):
            reply = self.action()
            self.assertEqual(reply["result"]["charge"], STATE["charge"])
            self.assertEqual(self.https.requests, self.routes)
            self.resolve.assert_called_once_with(HOST, PORT)
            self.quiet(1)
        for surface, value in (("answer", json.dumps(reply)), ("broker log", self.log.read_text()),
                               ("secret_list", self.ok("secret_list"))):
            with self.subTest(surface=surface):
                for secret in (*hidden, "rover/in/", "rover/out/"):
                    self.assertNotIn(secret, value)

    def test_cached_local_addresses_are_ignored(self):
        self.ready()
        self.https.local_fields = {"localIp": "192.168.1.50", "ip": "192.168.1.51"}
        cloud.ready("wisp", self.root, KEY)
        self.change(lambda e: e["session"]["cloud"]["devices"][0].update(ip="192.168.1.52"))
        with self.server("answer"):
            self.assertEqual(self.action()["result"], STATE)
            self.quiet(1)
        self.assertEqual(self.https.requests, self.routes)

    def test_read_reconnects_once(self):
        self.ready()
        with self.server("drop", "answer"):
            self.assertEqual(self.action()["result"], STATE)
            self.assertEqual(self.resolve.call_args_list, [mock.call(HOST, PORT)] * 2)
            self.quiet(2)
        self.assertEqual(len(self.publications), 2)
        self.assertEqual(self.https.requests, self.routes)

    def test_read_unavailable_after_two_drops(self):
        self.ready()
        with self.server("drop", "drop"):
            self.action("unavailable")
            self.quiet(2)
        self.assertEqual(len(self.publications), 2)
        self.assertEqual(self.resolve.call_args_list, [mock.call(HOST, PORT)] * 2)

    def test_read_unavailable_when_connections_are_refused(self):
        self.ready()
        with self.server("close", "close"):
            self.action("unavailable")
            self.quiet(2)
        self.assertEqual(self.connects, [])
        self.assertEqual(self.resolve.call_args_list, [mock.call(HOST, PORT)] * 2)

    def test_command_is_never_republished(self):
        self.ready(commands=True)
        with self.server("drop", method="clean_rooms", params=([2, 4],)):
            result = self.action("unavailable", command=True)
            self.assertIn("may have been carried out", result["why"])
            self.quiet(1)
        self.assertEqual(len(self.publications), 1)
        self.resolve.assert_called_once_with(HOST, PORT)

    def test_no_answer_before_deadline(self):
        self.ready()
        self.patch(cloud, "CALL_S", 1)
        with self.server("silent"):
            reply = self.action("unavailable")
            self.assertIn("no answer in time", reply["why"])
            self.assert_connections(1)
        self.assertEqual(len(self.publications), 1)

    def test_service_cannot_name_an_unapproved_server(self):
        self.ready()
        self.https.address = "other.example.com:8883"
        self.refused("cloud_read", "not among the approved", login=KEY, action="status")
        self.assert_connections(0)
        self.resolve.assert_not_called()

    def check_bad_certificate(self, **cert):
        self.ready()
        with self.server("bad-certificate", "bad-certificate", **cert):
            reply = self.b.call("cloud_read", dict(login=KEY, action="status"))
            self.assertEqual(self.connections, [self.loopback] * len(self.dials))
            self.assertEqual(self.dials, [(LOOPBACK, PORT)] * len(self.dials))
        self.assertEqual(self.connects, [])
        self.assertEqual(self.publications, [])
        self.assert_refusal(reply, r"certificate.*not valid")
        self.assertEqual(len(self.dials), 1)

    def test_untrusted_certificate(self):
        self.check_bad_certificate(trust=False)

    def test_trusted_certificate_for_another_name(self):
        self.check_bad_certificate(certificate="other.example.com")

    def test_ungranted_device(self):
        self.ready()
        self.refused("cloud_read", "not one the operator allowed", login=KEY, action="status", device="rover-2")
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)
        self.resolve.assert_not_called()

    def test_device_withdrawn_during_sign_in(self):
        self.ready()
        self.https.on_sign_in = lambda: self.grant(ids=())
        self.refused("cloud_read", "no device allowed", login=KEY, action="status", device=DEVICE)
        self.assertEqual(self.https.requests, self.routes)
        self.assert_connections(0)
        self.resolve.assert_not_called()

    def test_read_only_grant_and_command_action(self):
        self.ready()
        self.refused("cloud_command", "read only", login=KEY, action="clean_rooms", args={"rooms": [2, 4]})
        self.refused("cloud_read", "is a command", login=KEY, action="clean_rooms", args={"rooms": [2, 4]})
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)
        self.resolve.assert_not_called()

    def test_command_allowed_by_operator(self):
        self.ready(commands=True)
        with self.server("answer", method="clean_rooms", params=([2, 4],)):
            self.assertEqual(self.action(command=True)["result"], STATE)
            self.assert_connections(1)
        self.assertEqual(len(self.publications), 1)

    def test_login_approval_does_not_restore_device_grants(self):
        self.ready(commands=True)
        changed = deepcopy(RECIPE)
        changed["mqtt"]["actions"]["clean_rooms"]["send"]["method"] = "clean_zones"
        self.ok("secret_login", name=KEY, **changed)
        self.assertIn("proposed", self.entry())
        self.fill()
        self.assertEqual(cloud.grant(self.entry()), {"devices": [], "commands": False})
        for tool in self.tools:
            self.refused(tool, "no cloud device allowed", login=KEY, action="clean_rooms", device=DEVICE)
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)

    def test_nonpublic_and_mixed_resolutions(self):
        self.ready()
        self.resolve.side_effect = self.original_public
        for ips in (["127.0.0.1"], ["192.168.1.5"], ["10.0.0.1"], ["169.254.1.1"], ["100.100.1.1"],
                    ["::1"], ["fe80::1"], ["fd7a:115c:a1e0::1"], [PUBLIC, "192.168.1.5"]):
            with self.subTest(addresses=ips):
                def addresses(host, port, *args, **kwargs):
                    if (host, port) == (HOST, PORT):
                        return self.addrinfo(port, ips)
                    return self.addresses(host, port, *args, **kwargs)

                n = len(self.egress_rows())
                self.dns.side_effect = addresses
                reply = self.b.call("cloud_read", dict(login=KEY, action="status"))
                self.assert_connections(0)
                rows = [r for r in self.egress_rows()[n:] if r.get("via") == "mqtt"]
                self.assertTrue(rows)
                for row in rows:
                    self.assertEqual((row["host"], row["port"]), (HOST, PORT))
                    self.assertIn(f"REFUSED {HOST}:{PORT}", egress.describe([row]))
                self.assert_refusal(reply, "not a public address")
                self.assertEqual(len(rows), 1)

    def test_reconnect_resolves_again_and_refuses_private_address(self):
        self.ready()
        answers = iter(([PUBLIC], ["192.168.1.5"]))

        def addresses(host, port, *args, **kwargs):
            if (host, port) == (HOST, PORT):
                return self.addrinfo(port, next(answers))
            return self.addresses(host, port, *args, **kwargs)

        self.dns.side_effect = addresses

        def route_public_to_fixture(host, port):
            self.assertEqual(self.original_public(host, port), [PUBLIC])
            return [LOOPBACK]

        self.resolve.side_effect = route_public_to_fixture
        with self.server("drop"):
            reply = self.b.call("cloud_read", dict(login=KEY, action="status"))
            self.quiet(1)
        self.assertEqual(self.resolve.call_args_list, [mock.call(HOST, PORT)] * 2)
        self.assertEqual(len(self.publications), 1)
        self.assertIn(f"REFUSED {HOST}:{PORT}", egress.describe(self.egress_rows()[-1:]))
        self.assert_refusal(reply, "not a public address")

    def test_ignores_unrelated_and_invalid_answers(self):
        self.ready()
        with self.server("noise"):
            self.assertEqual(self.action()["result"], STATE)
            self.assert_connections(1)
        self.assertEqual(len(self.publications), 1)

    def test_cloud_login_cannot_authenticate_http_request(self):
        self.ready(commands=True)
        self.refused("http_request", "for cloud devices", auth=KEY, url="https://service.example.com/state")
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)

    def test_instance_cannot_write_grant(self):
        self.ready(commands=True)
        before = self.entry()["grant"]
        self.ok("secret_login", name=KEY, **deepcopy(RECIPE))
        self.refused("secret_login", "bad arguments", name=KEY, grant={"devices": ["rover-2"]}, **deepcopy(RECIPE))
        self.refused("secret_set", "login", name=KEY, value="replacement", hosts=RECIPE["hosts"])
        self.assertEqual(self.entry()["grant"], before)
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)

    def test_bad_recipes(self):
        def hidden(rec, operations):
            msg = rec["mqtt"]["message"]
            msg["derive"].append({"name": "hidden", "text": "literal", "do": operations})
            msg["json"]["hidden"] = "{{hidden}}"

        cases = [
            ("wildcard", lambda r: r["mqtt"].update(subscribe="rover/#/{{device}}"), "exact topic"),
            ("missing device", lambda r: r["mqtt"].update(publish="rover/fixed"), "device"),
            ("numeric server", lambda r: r["mqtt"].update(servers=["192.168.1.50:8883"]), "full host name"),
            ("bare local server", lambda r: r["mqtt"].update(servers=["localhost:8883"]), "full host name"),
            ("mDNS server", lambda r: r["mqtt"].update(servers=["rover.local:8883"]), "local name"),
            ("plaintext MQTT", lambda r: r["mqtt"].update(servers=[f"mqtt://{HOST}:{PORT}"]), "TLS only"),
            ("hidden literal", lambda r: hidden(r, ["base64"]), "derived value needs a digest"),
            ("digest of literal", lambda r: hidden(r, ["md5", "hex"]), "derived value needs a digest"),
            ("unknown operation", lambda r: r["mqtt"]["derive"][0].update(do=["unknown"]), "unknown operation"),
            ("unbounded arg", lambda r: r["mqtt"]["actions"]["clean_rooms"]["args"].update(rooms={}), "min|max|one_of"),
            ("foreign step", lambda r: r["mqtt"]["steps"][0].update(url="https://other.example.com/home"),
             "not among hosts"),
            ("plaintext login", lambda r: r["login"].update(url="http://service.example.com/login"), "over https"),
        ]
        for label, change, reason in cases:
            with self.subTest(recipe=label):
                rec = deepcopy(RECIPE)
                change(rec)
                self.refused("secret_login", reason, name=KEY, **rec)
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)

    def test_the_operator_reads_everything_that_is_sent(self):
        """Review findings: the requests' addresses and headers, the bytes around the message, how values are made and
        the types on the wire were not shown; a factory reset beside the word "get" passed for a sure read."""
        rec = deepcopy(RECIPE)
        rec["mqtt"]["actions"]["odd"] = {"kind": "read", "send": {"method": "factory_reset", "params": ["get"]}}
        self.ok("secret_login", name=KEY, **rec)
        now = logins.shown(self.entry())["cloud"]
        wire = "\n".join(now["wire"])
        for step in rec["mqtt"]["steps"]:
            self.assertIn("GET " + step["url"].replace("{{home}}", "‹home›"), wire)
            for k in step.get("headers", {}):
                self.assertIn(f"with {k}: ", wire)
        for part in ('message bytes: "1.0" ‹seq›', "publishes to rover/in/", "‹mac› is ", "hmac_sha256 ‹h›", "‹local_key› from localKey"):
            self.assertIn(part, wire)
        acts = {a["name"]: a for a in now["actions"]}
        self.assertTrue(acts["odd"]["unsure"])
        self.assertFalse(acts["status"]["unsure"])
        self.assertIn('"id": ‹id›', acts["status"]["sends"])      # a number, not a text
        self.assertIn("‹text›{", acts["status"]["sends"])         # an object sent as text

    def test_nothing_is_hidden_in_a_recipe(self):
        def change(edit):
            rec = deepcopy(RECIPE)
            edit(rec["mqtt"])
            return rec
        for what, edit in {
            "control byte in the frame": lambda m: m["message"]["frame"].__setitem__(0, {"text": "\x01"}),
            "filler": lambda m: m["actions"]["status"].update(about="State\u3164"),
            "direction": lambda m: m["actions"]["status"]["send"].update(method="get\u202estatus"),
            "derived value named as a built-in": lambda m: m["derive"].append({"name": "now", "text": "other"}),
            "placeholder as a choice": lambda m: m["actions"]["clean_rooms"]["args"].update(rooms={"one_of": ["{{token}}"]}),
            "Host header": lambda m: m["steps"][0]["headers"].update(Host="other.example.com"),
            "deep nesting": lambda m: m["actions"]["status"]["send"].update(params=json.loads("[" * 900 + "]" * 900)),
        }.items():
            with self.subTest(what):
                self.refused("secret_login", "Bad", name=KEY, **change(edit))
        self.assertNotIn(KEY, core.read_secrets(self.root))

    def test_a_device_id_or_name_never_carries_a_secret(self):
        rule = {"at": ["d"], "id": "id", "name": "name", "keep": {"local_key": "k"}}
        row = {"id": "rover-1", "name": "Rover", "k": "abcd1234"}
        found = lambda **change: cloud._found(rule, {"d": [{**row, **change}]}, [TOKEN])
        self.assertEqual([d["id"] for d in found()], ["rover-1"])
        self.assertIsNone(found(id="abcd1234"))
        self.assertIsNone(found(name="my abcd1234"))
        self.assertIsNone(found(name=TOKEN))
        self.assertEqual(cloud._found(rule, {"d": []}, []), [])       # none is an answer: the old ones go
        self.assertIsNone(cloud._found(rule, {"other": 1}, []))

    def test_an_earlier_recipe_does_not_bring_back_its_grant(self):
        """Bug: A with commands, then B, then A again: A's devices and commands were on at once."""
        self.ready(commands=True)
        other = deepcopy(RECIPE)
        other["mqtt"]["actions"]["status"]["about"] = "Other"
        for rec in (other, RECIPE):
            self.ok("secret_login", name=KEY, **deepcopy(rec))
            self.fill()
            self.assertEqual(cloud.grant(self.entry()), {"devices": [], "commands": False})
        self.assertNotIn("grant", self.entry())

    def test_the_same_recipe_saved_again_keeps_its_grant(self):
        self.ready(commands=True)
        self.fill()
        self.assertEqual(cloud.grant(self.entry()), {"devices": [DEVICE], "commands": True})

    def test_an_answer_can_be_matched_by_its_device(self):
        """Bug: the test of a recipe knew the device's id and the real call did not (KeyError)."""
        rec = deepcopy(RECIPE)
        rec["mqtt"]["answer"]["match"]["device"] = "{{device}}"
        sent = {**FIXED, "device": DEVICE}
        plain = {**rec["mqtt"], "answer": {**rec["mqtt"]["answer"], "frame": None, "cipher": None, "derive": []}}
        raw = json.dumps({"device": DEVICE, "dps": {"102": {"id": FIXED["id"], "result": 1}}}).encode()
        self.assertEqual(cloud_format.answer(plain, raw, {}, sent)[:2], (True, 1))
        with mock.patch.object(cloud_format, "answer", return_value=(True, 1, None)) as match:
            self.ready()
            with self.server("answer"):
                self.ok("cloud_read", login=KEY, action="status")
        self.assertEqual(match.call_args.args[3]["device"], DEVICE)

    def test_masking_keeps_the_answer_whole(self):
        entry = {"seen": ["status", "4242"], "recipe": None}
        self.assertEqual(cloud._masked(entry, {"n": 4242, "status": [True, None, "x 4242"], "charge": 73}),
                         {"n": logins.MASKED, logins.MASKED: [True, None, "x " + logins.MASKED], "charge": 73})

    def test_a_sign_in_that_gets_no_answer_is_unavailable_and_a_refused_address_is_logged(self):
        self.ready()
        self.dns.side_effect = lambda host, port, *a, **k: self.addrinfo(port, ["192.168.1.5"])
        self.assertEqual(json.loads(self.ok("cloud_read", login=KEY, action="status"))["status"], "unavailable")
        self.assertEqual(self.dials, [])
        self.assertTrue(any("192.168.1.5" in json.dumps(r) for r in self.egress_rows()), self.egress_rows())

    def test_an_app_that_cannot_show_the_actions_cannot_approve_them(self):
        self.ok("secret_login", name=KEY, **deepcopy(RECIPE))
        digest = logins.shown(self.entry())["digest"]
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"username": USER, "password": PASSWORD}))), \
                mock.patch.object(cli, "instance_root", return_value=self.root), redirect_stdout(io.StringIO()) as out:
            code = cli.main(["secret", "wisp", "login", KEY, "--json", "--digest=" + digest])
        self.assertNotEqual(code, 0)
        self.assertIn("update the SHAFT app", out.getvalue())
        self.assertNotIn("recipe", {k for k, v in self.entry().items() if v})

    def test_mqtt_packets_that_are_not_an_answer(self):
        """A retained message answers an earlier request; a PUBLISH before CONNACK or with QoS 3 is no MQTT."""
        class Sock:
            def __init__(self, raw): self.raw = raw
            def settimeout(self, _): pass
            def sendall(self, _): pass
            def recv(self, n): out, self.raw = self.raw[:n], self.raw[n:]; return out
        session = lambda raw: mqtt.Session(Sock(raw), time.monotonic() + 5)
        s = session(packet(0x31, mqtt_text("t") + b"old") + packet(0x30, mqtt_text("t") + b"new"))
        s.topic = "t"
        self.assertEqual(s.receive(), b"new")
        s = session(packet(0x36, mqtt_text("t") + b"\0\1x"))
        s.topic = "t"
        self.assertRaises(mqtt.Lost, s.receive)
        self.assertRaises(mqtt.Lost, session(packet(0x30, mqtt_text("t") + b"x") + b"\x20\2\0\0").open, "u", "p")
        self.assertRaises(mqtt.Refused, session(b"\x90\3\0\1\x87").listen, "t")

    def test_a_derived_value_is_masked_in_the_answer(self):
        self.ready()
        part = self.entry()["recipe"]["mqtt"]
        endpoint = cloud_format.made_values(part, cloud_format.derived(part["derive"], {
            **TOKENS, **FIXED, "home": HOME, "local_key": LOCAL_KEY, "device": DEVICE}))
        self.assertTrue(endpoint)
        with self.server("answer", result={"charge": 73, "echo": endpoint}):
            text = self.ok("cloud_read", login=KEY, action="status")
        self.assertIn("73", text)
        for value in endpoint:
            self.assertNotIn(value, text)

    def test_fresh_session_backs_off_after_connack_five(self):
        self.ready()
        cloud.ready("wisp", self.root, KEY)
        with self.server("refuse"):
            self.assertIn("did not authorise", self.action("unavailable")["why"])
            self.assertIn("refused the last connection", self.action("unavailable")["why"])
            self.assert_connections(1)
        self.assertEqual(self.https.requests, self.routes)
        self.assertEqual(len(self.connects), 1)
        self.assertEqual(self.publications, [])

    def test_old_session_signs_in_once_after_connack_five(self):
        self.ready()
        cloud.ready("wisp", self.root, KEY)
        self.change(lambda e: e["session"].update(at=time.time() - cloud.RENEW_S - 1))
        with self.server("refuse", "answer"):
            self.assertEqual(self.action()["result"], STATE)
            self.assert_connections(2)
        self.assertEqual(self.https.requests, self.routes * 2)
        self.assertEqual(len(self.publications), 1)

    def test_a_session_made_with_a_code_ends_only_when_the_server_goes_on_refusing(self):
        """One refusal of an old session, which a busy server says the same way, must not cost the operator a code."""
        self.ready()
        cloud.ready("wisp", self.root, KEY)
        signed_in = len(self.https.requests)
        self.change(lambda e: e["session"].update(at=time.time() - cloud.RENEW_S - 1))
        with mock.patch.object(logins, "by_code", return_value=True):
            for n in range(1, logins.TRIES):
                with self.server("refuse"):
                    self.action(reply_status="unavailable")
                entry = core.read_secrets(self.root)[KEY]
                self.assertEqual((entry["server_refused"]["n"], logins.state(entry)), (n, "ready"))
                self.change(lambda e: e["server_refused"].update(at=time.time() - logins.SLOW_S - 1))
            with self.server("refuse"):
                out = self.b.call("cloud_read", {"login": KEY, "action": "status", "device": DEVICE})
            self.assertFalse(out["ok"])
            self.assertIn("one-time code", out["error"])
            self.assertEqual(logins.state(core.read_secrets(self.root)[KEY]), "code")
        self.assertEqual(len(self.https.requests), signed_in)      # nothing was asked of the service

    def test_refusals_of_an_earlier_session_do_not_count_against_a_new_one(self):
        self.ready()
        cloud.ready("wisp", self.root, KEY)
        old = time.time() - cloud.RENEW_S - 1
        self.change(lambda e: (e["session"].update(at=old), e.update(server_refused={
            "n": logins.TRIES, "session": old - 100, "at": old, "why": "refused"})))
        with mock.patch.object(logins, "by_code", return_value=True), self.server("refuse"):
            self.action(reply_status="unavailable")
        entry = core.read_secrets(self.root)[KEY]
        self.assertEqual((entry["server_refused"]["n"], logins.state(entry)), (1, "ready"))

    def test_failed_steps_are_bounded(self):
        self.ready()
        self.https.step_status = 503
        self.refused("cloud_read", "HTTP 503", login=KEY, action="status")
        for _ in range(3):
            self.refused("cloud_read", "tries again", login=KEY, action="status")
        self.assertEqual(self.https.requests, self.routes[:2])
        self.assert_connections(0)
        self.resolve.assert_not_called()

    def test_replay_and_offline_brokers_refuse_cloud_tools(self):
        self.ready(commands=True)
        replay_root = self.project / "replay"
        replay_root.mkdir()
        variants = (self.b, ReplayBroker("wisp", self.project, {}, self.log, state_root=replay_root,
                                         start_commit="HEAD", as_of=datetime.now(), cache={},
                                         cache_lock=threading.Lock(), billed="wisp:trial",
                                         tools_log=self.project / "tools.jsonl"),
                    Broker("wisp", self.project, {}, self.log, network=False))
        for index, variant in enumerate(variants):
            with self.subTest(broker=index):
                offered = {spec["function"]["name"] for spec in variant.tool_specs()}
                self.assertEqual(offered.intersection(self.tools), set(self.tools) if index == 0 else set())
                if index:
                    for command in (False, True):
                        tool, args = self.action_args(command)
                        self.assertFalse(variant.call(tool, args)["ok"])
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)

    def test_recipe_help_and_rehearsal_store_nothing(self):
        self.assertIn("no local connection", self.ok("secret_login", name=KEY, hosts=[], mqtt="help"))
        out = json.loads(self.ok("secret_login", name=KEY, **deepcopy(RECIPE), test={
            "values": {**TOKENS, "home": HOME, "local_key": LOCAL_KEY},
            "device": DEVICE, "action": "clean_rooms", "args": {"rooms": [2, 4]}, "fixed": FIXED,
            "answer": answer_frame(STATE).hex(),
        }))
        expected = frame(cipher(wire_json(request_body("clean_rooms", [[2, 4]])), FIXED["now"], True))
        self.assertEqual(bytes.fromhex(out["payload_hex"]), expected)
        self.assertEqual(out["connect"], {"username": MQTT_USER, "password": MQTT_PASSWORD})
        self.assertEqual((out["server"], out["publish"], out["subscribe"]), (TOKENS["address"], PUBLISH, SUBSCRIBE))
        self.assertEqual(out["steps"], [
            {"url": "https://service.example.com/api/v1/home", "headers": {"Authorization": TOKEN}},
            {"url": f"https://api.example.com/v1/homes/{HOME}", "headers": {"Authorization": home_auth()}},
        ])
        self.assertEqual(out["answer"], {"matches": True, "result": STATE, "error": None})
        self.assertEqual(core.read_secrets(self.root), {})
        self.assertEqual(self.https.requests, [])
        self.assert_connections(0)

    def test_egress_records_each_destination(self):
        self.ready()
        with self.server("answer"):
            self.assertEqual(self.action()["result"], STATE)
            self.assert_connections(1)
        rows = self.egress_rows()
        self.assertEqual([(r["host"], r["port"], r["via"], r["address"]) for r in rows], [
            ("service.example.com", 443, "login", PUBLIC),
            ("service.example.com", 443, "https", PUBLIC),
            ("api.example.com", 443, "https", PUBLIC),
            (HOST, PORT, "mqtt", LOOPBACK),
        ])

    def test_cli_lists_devices_and_checks_grant_digest(self):
        self.ready(grant=False)

        def verb(*args):
            out, err = io.StringIO(), io.StringIO()
            with (mock.patch.object(cli, "instance_root", return_value=self.root),
                  redirect_stdout(out), redirect_stderr(err)):
                code = cli.main(["secret", "wisp", "devices", KEY, "--json", *args])
            self.assertTrue(out.getvalue(), err.getvalue())
            return code, json.loads(out.getvalue().splitlines()[-1])

        code, reply = verb()
        self.assertEqual(code, 0)
        login = reply["keys"][0]["login"]
        self.assertEqual(login["cloud"]["devices"], [dict(id=DEVICE, name="Rover", allowed=False)])
        self.assertFalse(login["cloud"]["commands"])
        code, reply = verb("--allow", DEVICE, "--commands", "on", "--digest", login["digest"])
        self.assertEqual(code, 0)
        self.assertTrue(reply["keys"][0]["login"]["cloud"]["devices"][0]["allowed"])
        self.assertTrue(reply["keys"][0]["login"]["cloud"]["commands"])
        code, reply = verb("--allow", "none", "--commands", "off", "--digest", "wrong")
        self.assertEqual((code, reply["ok"], reply["code"]), (1, False, "changed"))
        self.assertEqual(cloud.grant(self.entry()), {"devices": [DEVICE], "commands": True})
        self.assertEqual(self.https.requests, self.routes)
        self.assert_connections(0)
