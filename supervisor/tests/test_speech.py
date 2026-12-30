"""Server speech through the app dispatcher with a fake Pocket process and ZONOS HTTP server."""
from __future__ import annotations

import http.client
import io
import json
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext, redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from supervisor import app_api, core, speech, speech_setup, speech_worker, voices, web, web_chat

POCKET = "server:pocket:giovanni"
ZONOS = "server:zonos:imogen"
CHUNK = b"\x01\x00"
WAIT = 3

FAKE_WORKER = r"""
import json, os, select, struct, sys, time
from pathlib import Path

root = Path(sys.argv[1])
if sys.argv[2:] == ["zonos"]:
    print("INFO: Uvicorn running on http://127.0.0.1:56789", file=sys.stderr, flush=True)
    sys.stdin.buffer.read()
    sys.exit()

def output(kind, payload=b""):
    sys.stdout.buffer.write(struct.pack("!cI", kind, len(payload)) + payload)
    sys.stdout.buffer.flush()

while (root / "loading").exists():
    time.sleep(0.01)
output(b"R", (24000).to_bytes(4, "big"))
for line in sys.stdin.buffer:
    req = json.loads(line)
    if req.get("cancel"):
        continue
    text = req["text"]
    with (root / "requests").open("a") as out:
        print(text, file=out)
    if text == "crash before audio":
        os._exit(1)
    if text == "hang":
        time.sleep(30)
    if text == "private text":
        print(text, file=sys.stderr)
        output(b"X", text.encode())
        break
    if text != "hold before audio":
        output(b"A", b"\x01\x00")
    if text == "crash mid audio":
        os._exit(1)
    if text.startswith("hold"):
        while not (root / "release").exists():
            if select.select([sys.stdin.buffer], [], [], 0.01)[0]:
                line = sys.stdin.buffer.readline()
                if not line:
                    sys.exit()
                if json.loads(line).get("cancel"):
                    (root / "cancelled").touch()
                    break
        else:
            output(b"A", b"\x02\x00")
    output(b"E")
"""


class FakeZonosHTTP:
    """The official server's two HTTP endpoints over a socket pair, with no listener or port."""
    def __init__(self):
        self.body = None
        self.bodies = []
        self.rates = []
        self.audio = struct.pack("<fff", -0.5, 1.5, float("nan"))
        self.audios = []             # of the next requests, instead of `audio`
        self.release = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                assert self.path == "/v2/speakers"
                body = json.dumps({"speakers": [
                    {"original_name": "IMOGEN_en-British_F_1.embedding.npy", "id": "embedding"},
                    {"label": "Imogen en-British F 1", "source_type": "audio", "id": "reference"},
                    {"label": "Ginevra it F 1", "source_type": "audio", "id": "italian-reference"},
                ]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                assert self.path == "/v2/generate"
                fake.body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.bodies.append(fake.body)
                self.send_response(200)
                self.send_header("X-Sample-Rate", str(fake.rates.pop(0) if fake.rates else 44100))
                audio = fake.audios.pop(0) if fake.audios else fake.audio
                self.send_header("Content-Length", str(len(audio)))
                self.end_headers()
                try:
                    self.wfile.write(audio[:5])
                    if fake.release.wait(WAIT):
                        self.wfile.write(audio[5:])
                except BrokenPipeError:
                    pass  # the client cancelled generation or rejected the sample rate

        self.handler = Handler

    def connect(self, port):
        assert port == 56789
        return connect_http(self.handler)


def connect_http(handler):
    client, server = socket.socketpair()
    client.settimeout(WAIT)
    server.settimeout(WAIT)

    def handle():
        with server:
            handler(server, ("127.0.0.1", 0), None)

    threading.Thread(target=handle, daemon=True).start()
    conn = http.client.HTTPConnection(f"127.0.0.1:{web.PORT}")
    conn.sock = client
    return conn


class SpeechTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.root))
        self.logs = self.enterContext(mock.patch.object(core, "log"))
        self.app_logs = self.enterContext(mock.patch.object(app_api, "log"))
        self.enterContext(mock.patch.object(app_api, "device", return_value="paired"))
        self.enterContext(mock.patch.object(app_api, "_who", return_value="app example"))
        self.enterContext(mock.patch.object(web, "_names", return_value=["example", "other"]))
        self.enterContext(mock.patch.object(speech, "POLL_S", 0.01))
        # Byte for byte, what the engine sends: the volume has its own tests (test_loudness).
        self.enterContext(mock.patch.object(speech, "Leveler", lambda *_: mock.Mock(feed=lambda raw: raw, finish=lambda: b"")))
        self.pocket = speech.Pocket("pocket")
        self.zonos = speech.Zonos("zonos")
        self.enterContext(mock.patch.dict(speech.MANAGERS, {"pocket": self.pocket, "zonos": self.zonos}))
        self.addCleanup(self.zonos.stop)
        self.addCleanup(self.pocket.stop)
        self.enable("pocket")
        script = self.root / "worker.py"
        script.write_text(FAKE_WORKER)
        launch = subprocess.Popen

        def worker(command, **kwargs):
            if "--zonos" in command:
                self.assertEqual(command[command.index("--port") + 1], "0")
                kwargs["cwd"] = self.root
                return launch([sys.executable, str(script), str(self.root), "zonos"], **kwargs)
            return launch([sys.executable, str(script), str(self.root)], **kwargs)

        self.enterContext(mock.patch.object(speech.subprocess, "Popen", side_effect=worker))

    def enable(self, *engines):
        speech.state_path().write_text(json.dumps({engine: "test" for engine in engines}))

    def post(self, text="reads aloud", voice=POCKET, path="/speech", *, body=None, gone=None):
        data = {"voice": voice, "text": text} if body is None else body
        req = web.Request("POST", "/app/v1" + path, {}, json.dumps(data).encode())
        req.client_gone = gone
        response = app_api.route(req)
        if response.stream:
            self.addCleanup(response.stream.close)
        return response

    def wait_for(self, condition):
        until = time.monotonic() + WAIT
        while not condition():
            if time.monotonic() >= until:
                self.fail("timed out waiting for the fake engine")
            time.sleep(0.01)

    def errors(self, response, status, code):
        self.assertEqual(response.status, status, response.body)
        self.assertEqual(json.loads(response.body)["error"]["code"], code)
        self.assertIsNone(response.stream)

    def test_audio_starts_before_generation_ends(self):
        with mock.patch.object(web, "LOCAL", True):
            conn = connect_http(web.Handler)
            self.addCleanup(conn.close)
            conn.request("POST", "/app/v1/speech", json.dumps({"voice": POCKET, "text": "hold"}))
            with conn.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"], "audio/pcm")
                self.assertEqual(response.headers["X-Shaft-Sample-Rate"], "24000")
                self.assertEqual(response.headers["Connection"], "close")
                self.assertIsNone(response.headers["Content-Length"])
                self.assertEqual(response.headers["Transfer-Encoding"], "chunked")
                self.assertEqual(response.read(2), CHUNK)
                (self.root / "release").touch()
                self.assertEqual(response.read(), b"\x02\x00")

    def test_broken_client_write_cancels_worker_and_leaves_it_reusable(self):
        response = self.post("hold")
        worker = self.pocket.proc
        handler = object.__new__(web.Handler)
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        handler.wfile = mock.Mock()
        handler.wfile.write.side_effect = BrokenPipeError
        handler._pour(response.stream)
        self.assertTrue((self.root / "cancelled").exists())
        self.assertEqual(list(self.post().stream), [CHUNK])
        self.assertIs(self.pocket.proc, worker)

    def test_client_leaving_before_audio_cancels_a_quiet_worker(self):
        gone = threading.Event()
        with ThreadPoolExecutor() as pool:
            result = pool.submit(self.post, "hold before audio", gone=gone.is_set)
            self.wait_for((self.root / "requests").exists)
            gone.set()
            self.assertIsNone(result.result(WAIT).stream)
        self.assertTrue((self.root / "cancelled").exists())
        self.assertEqual(list(self.post().stream), [CHUNK])

    def test_idle_process_is_reaped_then_restarted(self):
        with mock.patch.object(speech, "IDLE_S", 0.04):
            self.assertEqual(list(self.post().stream), [CHUNK])
            worker = self.pocket.proc
            self.wait_for(lambda: self.pocket.proc is None and worker.poll() is not None)
            self.assertEqual(list(self.post().stream), [CHUNK])
            self.assertIsNot(self.pocket.proc, worker)

    def test_off_stops_an_active_worker_and_hides_its_voices(self):
        response = self.post("hold")
        child = self.pocket.proc
        speech.state_path().unlink()
        self.wait_for(lambda: child.poll() is not None)
        self.assertNotIn("server", voices.available())
        self.assertEqual(next(response.stream), CHUNK)
        with self.assertRaises(speech.Unavailable):
            next(response.stream)

    def test_crash_before_audio_returns_json_and_next_request_restarts(self):
        self.errors(self.post("crash before audio"), 503, "unavailable")
        self.assertIsNone(self.pocket.proc)
        self.assertEqual(list(self.post().stream), [CHUNK])

    def test_crash_mid_audio_aborts_stream_and_next_request_restarts(self):
        response = self.post("crash mid audio")
        self.assertEqual(response.status, 200)
        self.assertEqual(next(response.stream), CHUNK)
        with self.assertRaises(speech.Unavailable):
            next(response.stream)
        self.assertIsNone(self.pocket.proc)
        self.assertEqual(list(self.post().stream), [CHUNK])

    def test_a_broken_pcm_stream_ends_in_a_chunk_no_client_accepts(self):
        """URLSession takes a stream that only lacks its last chunk for a whole one (measured 2026-12-23): half a sentence
        was then counted as heard."""
        with mock.patch.object(web, "LOCAL", True):
            conn = connect_http(web.Handler)
            self.addCleanup(conn.close)
            conn.request("POST", "/app/v1/speech", json.dumps({"voice": POCKET, "text": "crash mid audio"}))
            with conn.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Transfer-Encoding"], "chunked")
                self.assertEqual(response.fp.read(), f"{len(CHUNK):x}\r\n".encode() + CHUNK + b"\r\n!\r\n")

    def test_worker_hung_without_audio_is_killed(self):
        self.assertEqual((speech.STALL_S, speech.LOAD_S), (20, 120))
        for loaded in (False, True):
            if loaded:
                list(self.post().stream)
            with mock.patch.object(speech, "STALL_S", 0.3 if loaded else 20), \
                    mock.patch.object(speech, "LOAD_S", 120 if loaded else 0.3):
                response = self.post("hang")
            self.errors(response, 503, "unavailable")
            self.assertIn(b"timed out", response.body)
            self.assertIsNone(self.pocket.proc)
            self.assertEqual(list(self.post().stream), [CHUNK])
            self.pocket.stop()

    def test_a_slow_first_load_is_not_taken_for_a_hang(self):
        """Bug (review, 2026-12-10): on a busy Mac the model took longer to load than a hang is given, so it was killed
        and loaded again for ever."""
        with mock.patch.object(speech, "STALL_S", 0.01):
            response = self.post("slow")
        self.assertEqual(response.status, 200, response.body)

    def test_a_client_leaving_while_the_model_loads_does_not_start_it_again(self):
        """Bug (review, 2026-12-10): the app gives up on a sentence after some seconds; each time the loading engine
        was killed, so a model that loads in fifteen never did."""
        (self.root / "loading").touch()
        with self.assertRaises(speech.Disconnected):
            polls = iter([False] * 3)
            next(speech.stream(POCKET, "Ciao.", lambda: next(polls, True)))
        proc = self.pocket.proc
        self.assertIsNotNone(proc)
        (self.root / "loading").unlink()
        self.assertEqual(list(self.post().stream), [CHUNK])
        self.assertIs(self.pocket.proc, proc)

    def test_the_engines_get_none_of_the_services_environment(self):
        with mock.patch.dict("os.environ", {"SHAFT_API_KEY": "secret"}):
            self.assertNotIn("secret", str(speech._env()))

    def test_waiting_request_gives_up_without_interrupting_active_generation(self):
        self.assertEqual(speech.WAIT_S, 10)
        active = self.post("hold")
        with mock.patch.object(speech, "WAIT_S", 0.05):
            queued = self.post("would overlap")
        self.errors(queued, 503, "unavailable")
        self.assertIn(b"busy", queued.body)
        self.assertEqual((self.root / "requests").read_text().splitlines(), ["hold"])
        (self.root / "release").touch()
        self.assertEqual(list(active.stream), [CHUNK, b"\x02\x00"])
        self.assertEqual(list(self.post().stream), [CHUNK])

    def test_bad_shape_unknown_voice_and_disabled_engine_refuse_before_audio(self):
        for body in ([], {}, {"voice": POCKET, "text": 1}, {"voice": POCKET, "text": ""},
                     {"voice": POCKET, "text": "a" * 2001}, {"voice": "", "text": "hello"}):
            self.errors(self.post(body=body), 400, "bad_request")
        self.errors(self.post(voice="server:pocket:no-such-voice"), 409, "refused")
        self.errors(self.post(voice=ZONOS), 409, "refused")
        self.assertFalse((self.root / "requests").exists())

    def test_engine_error_and_logs_do_not_expose_spoken_text(self):
        response = self.post("private text")
        self.errors(response, 503, "unavailable")
        surfaced = response.body.decode() + str(self.logs.call_args_list) + str(self.app_logs.call_args_list)
        self.assertNotIn("private text", surfaced)
        self.assertIn("12 characters", surfaced)

    def test_server_voices_follow_assignment_proposal_and_exclusivity_rules(self):
        rows = voices.available("it")["server"]
        self.assertEqual(len(rows), 27)
        self.assertEqual(rows[0], {"identifier": POCKET, "name": "Giovanni (Pocket)", "language": "it-IT",
                                   "quality": "premium"})
        self.assertIn("Peter Yearsley (Pocket)", [row["name"] for row in rows])
        p = voices.propose("example", "it", POCKET, "proposal")
        with mock.patch("supervisor.messages.deliver_background"):
            rejected = voices.decide("example", p["id"], False)
        self.assertEqual(rejected["state"], "rejected")
        self.assertIsNone(voices.get("example")["it"])
        assigned = self.post(path="/voices/example", body={"language": "it", "identifier": POCKET})
        self.assertEqual(assigned.status, 200, assigned.body)
        self.assertEqual(json.loads(assigned.body)["voices"]["it"]["identifier"], POCKET)
        with self.assertRaisesRegex(voices.Refused, "is taken"):
            voices.propose("other", "it", POCKET, "proposal")
        self.errors(self.post(path="/voices/other", body={"language": "it", "identifier": POCKET}), 409, "refused")

    def test_device_cannot_report_server_platform_or_impersonate_its_identifier(self):
        row = speech.CATALOGUE[POCKET]
        self.errors(self.post(path="/voices/report", body={"platform": "server", "voices": [row]}), 400, "bad_request")
        self.errors(self.post(path="/voices/report", body={"platform": "ios", "voices": [row]}), 409, "refused")

    def test_warm_with_no_open_chat_loads_only_assigned_server_voices(self):
        self.enable("pocket", "zonos")
        voices.assign("example", "it", POCKET, "operator")
        with mock.patch.object(core, "instance_config", return_value={"VOICE_MODE": "on"}), \
                mock.patch.object(web_chat, "target", return_value=None), \
                mock.patch.object(self.zonos, "launch") as unassigned:
            response = self.post(path="/chat/example/voice/warm", body={})
            self.assertEqual(response.status, 200)
            self.wait_for((self.root / "requests").exists)
            self.wait_for(lambda: self.pocket.idle_since is not None)
            self.assertEqual((self.root / "requests").read_text().splitlines(), ["Ciao."])
            unassigned.assert_not_called()

    def test_warm_starts_the_assigned_server_voice_for_each_language(self):
        self.enable("pocket", "zonos")
        voices.assign("example", "it", POCKET, "operator")
        voices.assign("example", "en", ZONOS, "operator")
        with mock.patch.object(core, "instance_config", return_value={"VOICE_MODE": "on"}), \
                mock.patch.object(web_chat, "target", return_value=None), mock.patch.object(speech, "warm") as warm:
            self.post(path="/chat/example/voice/warm", body={})
        self.assertCountEqual(warm.call_args_list, [mock.call(POCKET), mock.call(ZONOS)])

    def test_zonos_resolves_speaker_and_streams_across_split_float_boundaries(self):
        fake = FakeZonosHTTP()
        self.addCleanup(fake.release.set)
        self.enable("zonos")
        self.enterContext(mock.patch.object(self.zonos, "_connect", fake.connect))
        response = self.post("Hello", ZONOS)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.headers["X-Shaft-Sample-Rate"], "44100")
        self.assertEqual(next(response.stream), struct.pack("<h", -16383))
        self.assertEqual(fake.body, {"text": "Hello", "stream": True, "format": "pcm", "language": "en_gb",
                                     "speaker_embedding_id": "reference"})
        fake.release.set()
        self.assertEqual(b"".join(response.stream), struct.pack("<hh", 32767, 0))

    def test_zonos_italian_voice_switches_language_issue_374(self):
        fake = FakeZonosHTTP()
        fake.release.set()
        self.enable("zonos")
        self.enterContext(mock.patch.object(self.zonos, "_connect", fake.connect))
        response = self.post("PR #374. After the meeting I will send you feedback on the roadmap. Grazie.",
                             "server:zonos:ginevra")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(b"".join(response.stream), struct.pack("<hhh", -16383, 32767, 0) * 3)
        self.assertEqual([(b["language"], b["text"], b["speaker_embedding_id"]) for b in fake.bodies], [
            ("it", "PR numero 374.", "italian-reference"),
            ("en_us", " After the meeting I will send you feedback on the roadmap.", "italian-reference"),
            ("it", " Grazie.", "italian-reference"),
        ])
        text = "Ciao. Please send the report."
        self.assertEqual(b"".join(self.post(text, ZONOS).stream), struct.pack("<hhh", -16383, 32767, 0))
        self.assertEqual(len(fake.bodies), 4)
        self.assertEqual((fake.body["language"], fake.body["text"]), ("en_gb", text))

    def test_zonos_stops_between_clauses_and_rejects_rate_changes_issue_374(self):
        fake = FakeZonosHTTP()
        fake.release.set()
        self.enterContext(mock.patch.object(self.zonos, "_connect", fake.connect))
        ready = Future()
        ready.set_result(56789)
        proc = mock.Mock()
        proc.poll.return_value = None
        done = threading.Event()
        sentence = "Ciao. Please send the report."
        self.zonos._generate(proc, ready, "ginevra", sentence, lambda _: done.set(), done)
        self.assertEqual(len(fake.bodies), 1)
        done.clear()
        fake.rates = [44100, 24000]
        with self.assertRaisesRegex(speech.Unavailable, "sample rate"):
            self.zonos._generate(proc, ready, "ginevra", sentence, lambda _: None, done)

    def test_zonos_shortens_switch_pause_issue_374(self):
        fake = FakeZonosHTTP()
        rate = 44100
        lead = (0.0,) * (rate * 3 // 10)
        tail = (0.0,) * (rate * 45 // 100)
        voiced = (-0.5, 0.5)
        fake.audio = struct.pack(f"<{len(lead) + len(voiced) + len(tail)}f", *lead, *voiced, *tail)
        fake.release.set()
        self.enable("zonos")
        self.enterContext(mock.patch.object(self.zonos, "_connect", fake.connect))
        voice = "server:zonos:ginevra"
        spoken = struct.pack("<hh", -16383, 16383)
        first = self.post("Ciao.", voice)
        self.assertEqual(b"".join(first.stream), b"\0\0" * len(lead) + spoken + b"\0\0" * len(tail))
        mixed = self.post("Ciao. Please send the report.", voice)
        self.assertEqual(b"".join(mixed.stream), b"\0\0" * len(lead) + spoken + b"\0\0" * (rate // 5)
                         + spoken + b"\0\0" * len(tail))

    def test_a_client_leaving_zonos_keeps_its_server(self):
        """Bug (review, 2026-12-10): every sentence talked over ended the server, and the next waited ten seconds."""
        fake = FakeZonosHTTP()
        self.addCleanup(fake.release.set)
        self.enable("zonos")
        self.enterContext(mock.patch.object(self.zonos, "_connect", fake.connect))
        response = self.post("Hello", ZONOS)
        next(response.stream)
        proc = self.zonos.proc
        # the reader sits in a full queue, as behind a slow client: closing lets it go (review, 2026-12-10)
        threading.Timer(0.2, fake.release.set).start()
        closed = time.monotonic()
        response.stream.close()
        self.assertLess(time.monotonic() - closed, 1.5)
        self.assertIs(self.zonos.proc, proc)
        self.assertEqual(self.post("Hello", ZONOS).status, 200)

    def test_prepass_preserves_decimals_and_expands_versions_issues_durations(self):
        self.assertEqual(speech.prepare("La v0.138.0, V3.12, 3.12.14. PR #182, 3h 20m, 3h20, 1h1m."),
                         "La versione 0 punto 138 punto 0, versione 3 punto 12, 3 punto 12 punto 14. "
                         "PR numero 182, 3 ore e 20 minuti, 3 ore e 20 minuti, 1 ora e 1 minuto.")
        self.assertEqual(speech.prepare("2.50, 2,5 kg, API, #ops, v 4, av3.12.14, 3h, 3h 20."),
                         "2.50, 2,5 kg, API, #ops, v 4, av3.12.14, 3h, 3h 20.")

    def test_italian_dates_and_times_issue_375(self):
        cases = [
            ("Oggi alle 08:05", "Oggi alle otto e cinque"),
            ("Il 23/12/2026 alle 15:40", "Il ventitré dicembre duemilaventisei alle quindici e quaranta"),
            ("alle 13:01", "alle tredici e uno"),
            ("alle 1:00", "all'una"),
            ("dalle 1:00", "dall'una"),
            ("alle 1:20", "all'una e venti"),
            ("alle 01:20", "all'una e venti"),
            ("all’01:05", "all'una e cinque"),
            ("dall'01:00", "dall'una"),
            ("alle 00:00", "a mezzanotte"),
            ("dalle 00:00", "da mezzanotte"),
            ("00:00", "mezzanotte"),
            ("00:30", "mezzanotte e trenta"),
            ("alle 00:30", "a mezzanotte e trenta"),
            ("dalle 00:30", "da mezzanotte e trenta"),
            ("12:00", "dodici"),
            ("17:00", "diciassette"),
            ("alle 08:05?", "alle otto e cinque?"),
            ("ore 14.30", "ore quattordici e trenta"),
            ("alle 8.05", "alle otto e cinque"),
            ("Sono le 9.30 in punto", "Sono le nove e trenta in punto"),
            ("fra le 9.30 e le 10.30", "fra le nove e trenta e le dieci e trenta"),
            ("tra le 9.30 e le 10.00", "tra le nove e trenta e le dieci"),
            ("le 1:00", "l'una"),
            ("le 00:00", "mezzanotte"),
            ("le 09:00–10:15", "dalle nove alle dieci e quindici"),
            ("fra le 09:00–10:15", "dalle nove alle dieci e quindici"),
            ("alle 10:00:00", "alle dieci"),
            ("12:30:00", "dodici e trenta"),
            ("12:00:45", "dodici e quarantacinque secondi"),
            ("12:30:45", "dodici, trenta minuti e quarantacinque secondi"),
            ("09:00–10:15", "dalle nove alle dieci e quindici"),
            ("dalle 09:00–10:15", "dalle nove alle dieci e quindici"),
            ("alle 09:00 — 10:15", "dalle nove alle dieci e quindici"),
            ("ore 9:00-10:00", "dalle nove alle dieci"),
            ("dalle ore 9:00–10:00", "dalle nove alle dieci"),
            ("alle ore 08:05", "alle ore otto e cinque"),
            ("tra le 09:00 - 10:15", "dalle nove alle dieci e quindici"),
            ("00:00–01:00", "da mezzanotte all'una"),
            ("gio 24/12 17:00–19:00", "giovedì ventiquattro dicembre dalle diciassette alle diciannove"),
            ("31/12/2026–02/01/2027", "dal trentuno dicembre duemilaventisei al due gennaio duemilaventisette"),
            ("dal 31/12/2026 - 02/01/2027", "dal trentuno dicembre duemilaventisei al due gennaio duemilaventisette"),
            ("1/1/27", "primo gennaio duemilaventisette"),
            ("2026-12-23", "ventitré dicembre duemilaventisei"),
            ("1/1/2033", "primo gennaio duemilatrentatré"),
            ("29/2/2024", "ventinove febbraio duemilaventiquattro"),
            ("31/02/2026", "31/02/2026"),
            ("29/02/2025", "29/02/2025"),
            ("31/12/2026–31/02/2027", "31/12/2026–31/02/2027"),
            ("il 2/3 della somma", "il due terzi della somma"),
            ("il 1/2 della torta", "il mezzo della torta"),
            ("entro il 12/3", "entro il dodici marzo"),
            ("il 2/3 del 2027", "il due marzo del 2027"),
            ("lun 1/2 alle 9:00", "lunedì primo febbraio alle nove"),
            ("il 24/12", "il ventiquattro dicembre"),
            ("entro il 24/12", "entro il ventiquattro dicembre"),
            ("dal 24/12 al 25/12", "dal ventiquattro dicembre al venticinque dicembre"),
            ("del 24/12", "del ventiquattro dicembre"),
            ("24/12 alle 9:00", "ventiquattro dicembre alle nove"),
            ("ore 9.00 24/12", "ore nove ventiquattro dicembre"),
            ("il 24/12–25/12", "dal ventiquattro dicembre al venticinque dicembre"),
            ("venerdì 24/12", "venerdì ventiquattro dicembre"),
            ("MER. 23 dic. 2026 alle 9:00", "Mercoledì 23 dicembre 2026 alle nove"),
            ("lun 1 gennaio", "lunedì 1 gennaio"),
            ("mar. 2 febbraio", "martedì 2 febbraio"),
            ("ven 3 marzo", "venerdì 3 marzo"),
            ("sab 4 aprile", "sabato 4 aprile"),
            ("dom 5 maggio", "domenica 5 maggio"),
            ("1 gen, 2 feb, 3 mar, 4 apr, 5 mag, 6 giu, 7 lug, 8 ago, 9 ott, 10 nov",
             "1 gennaio, 2 febbraio, 3 marzo, 4 aprile, 5 maggio, 6 giugno, 7 luglio, 8 agosto, 9 ottobre, 10 novembre"),
            ("23 dic", "23 dicembre"),
            ("23 dic. 2026", "23 dicembre 2026"),
            ("23 dic.", "23 dicembre."),
            ("il 2 set", "il 2 settembre"),
            ("2 set 2026", "2 settembre 2026"),
            ("2 set", "2 set"),
            ("2 set di tennis", "2 set di tennis"),
            ("ha vinto il 2 set di tennis", "ha vinto il 2 set di tennis"),
            ("23 dicembre", "23 dicembre"),
            ("1 gennaio", "1 gennaio"),
            ("1° gennaio 2027", "1° gennaio 2027"),
            ('Prima (08:05), poi "23/12/2026".', 'Prima (otto e cinque), poi "ventitré dicembre duemilaventisei".'),
            ("24/7, 1/2 tazza, 9/10 dei casi", "24/7, 1/2 tazza, 9/10 dei casi"),
            ("3:2, 16:9, 24:00, 13:60", "3:2, 16:9, 24:00, 13:60"),
            ("https://example.com/10:30, localhost:8080, x10:30", "https://example.com/10:30, localhost:8080, x10:30"),
            ("Prezzo 8.05 € e 4,50 €", "Prezzo 8.05 € e 4,50 €"),
            ("+39 02 12345678, 5-10 minuti", "+39 02 12345678, 5-10 minuti"),
            ("v3.12.14, 192.168.0.1, #375, 2h30", "versione 3 punto 12 punto 14, 192 punto 168 punto 0 punto 1, numero 375, 2 ore e 30 minuti"),
        ]
        cases.extend((f"il 12/3 {tail}", f"il 12/3 {tail}") for tail in
                     ("di torta", "d'acqua", "dell’acqua", "della somma", "dello spazio",
                      "dei casi", "degli esempi", "delle torte", "del totale"))
        cases.extend((f"Aggiungi {fraction} alle 9:00", f"Aggiungi {fraction} alle nove") for fraction in
                     ("1/2", "1/3", "2/3", "1/4", "3/4"))
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(speech.prepare(source), expected)

    def test_cli_failure_does_not_advertise_uninstalled_optional_engine(self):
        from supervisor import __main__ as cli
        with mock.patch.object(speech_setup.platform, "system", return_value="Darwin"), \
                mock.patch.object(speech_setup.platform, "machine", return_value="arm64"), \
                mock.patch.object(speech_setup.pyenv, "uv_binary", return_value="uv"), \
                mock.patch.object(speech_setup, "_pocket"), \
                mock.patch.object(speech_setup, "_zonos", side_effect=RuntimeError("optional setup failed")), \
                mock.patch("sys.stderr", new_callable=io.StringIO), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["speech", "on", "--zonos"]), 1)
            self.assertNotIn("zonos", speech.state())
            self.assertEqual(cli.main(["speech", "status"]), 0)
            self.assertIn("ZONOS: off (model download: about 1.2 GB)", out.getvalue())
            self.assertEqual(cli.main(["speech", "off"]), 0)
            self.assertEqual(speech.state(), {})

    def test_setup_restarts_pocket_after_adding_english_issue_374(self):
        before = speech.state()["pocket"]
        with mock.patch.object(speech_setup.platform, "system", return_value="Darwin"), \
                mock.patch.object(speech_setup.platform, "machine", return_value="arm64"), \
                mock.patch.object(speech_setup.pyenv, "uv_binary", return_value="uv"), \
                mock.patch.object(speech_setup, "_pocket"), redirect_stdout(io.StringIO()) as out:
            speech_setup._on(False)
        self.assertNotEqual(speech.state()["pocket"], before)
        self.assertIn("about 1.7 GB", out.getvalue())


class ClauseTest(unittest.TestCase):
    def test_segments_issue_374(self):
        cases = [
            [("en", "After the meeting I will send you feedback on the roadmap.")],
            [("en", "All the work is done.")],
            [("it", "Ho fatto il deploy del branch")],
            [("it", "budget del team")],
            [("it", "pull request, merge e deploy")],
            [("it", "The Beatles")],
            [("it", "thank you")],
            [("it", "Ho fatto il check: è tutto pronto.")],
            [("it", 'Mi ha scritto '), ("en", '"please send me the report by Friday"'), ("it", " e poi basta.")],
            [("it", "Mi ha detto «thank you», e poi basta.")],
            [("it", "Ascolta the Beatles oggi.")],
            [("it", "Manda the report subito.")],
            [("it", "Ascolta the Beatles.")],
            [("it", "the citta\u0300 is ready.")],
            [("it", '"thank you"')],
            [("en", "Please send me the report by Friday.")],
            [("en", "Thank you very much!")],
            [("en", "You have 3 new messages")],
            [("en", "will you be there?")],
            [("it", "Ha detto "), ("en", '"open source for all"'), ("it", " e basta.")],
            [("en", "Mr. Smith has arrived and will see you today.")],
            [("it", "Ciao "), ("en", "(please send the report)"), ("it", " poi basta.")],
            [("en", "I will call you at 10:30, and I will send the report.")],
            [("en", "Please check the URL https://example.com/a?b=1.2."), ("it", " Grazie.")],
            [("it", "Alle 09:00 — 10:15, 2,5 kg e v3.12.14.")],
            [("it", "Ciao,"), ("en", " please send the report! ..."), ("it", " Grazie.")],
            [("it", "  ...  ")],
            # a clause that shows neither language follows the others
            [("en", "Please check the dashboard, then call me.")],
            [("it", "Pull request, merge, deploy.")],
        ]
        cases.extend([("en", f"{abbr}. Smith has arrived and will see you today.")] for abbr in
                     ("Mrs", "Ms", "Dr", "Prof", "vs", "etc", "St", "No", "e.g", "i.e", "dott", "sig", "ecc"))
        for expected in cases:
            text = "".join(part for _, part in expected)
            with self.subTest(text=text):
                actual = speech.segments(text)
                self.assertEqual(actual, expected)
                self.assertEqual("".join(part for _, part in actual), text)

    def test_respell_issue_374(self):
        source = ("Queue, CACHE queueing cached https://example.com/cache cache@example.com /cache "
                  "queue.py myCache cache_file .cache queue. queue/ cache.xml example.com/search?tag=cache")
        expected = ("chiù, cash queueing cached https://example.com/cache cache@example.com /cache "
                    "queue.py myCache cache_file .cache chiù. queue/ cache.xml example.com/search?tag=cache")
        self.assertEqual(speech.respell(source, "pocket"), expected)
        self.assertEqual(speech.respell(source, "zonos"), expected.replace("cash", "CACHE"))
        with mock.patch.dict(speech.ENGLISH_WORDS["pocket"], {"pull": "pul", "pull request": "pul ricuest"}):
            self.assertEqual(speech.respell("Pull request, PULL-REQUEST e pull.", "pocket"),
                             "pul ricuest, pul ricuest e pul.")


class SegmentPauseTest(unittest.TestCase):
    def test_marked_pause_keeps_only_the_last_30_ms_of_soft_onset(self):
        """Bug guarded: trimming a pause drops a quiet consonant when it spans several chunks."""
        soft = b"".join(struct.pack("<h", sample) for sample in range(1, 101))
        voiced = struct.pack("<h", 330)
        following = speech.SegmentPause(1000, False, True)
        following.marked(1000, before=True, after=False)
        for start in range(0, len(soft), 17):
            self.assertEqual(list(following.feed(soft[start:start + 17])), [])
        self.assertEqual(b"".join(following.feed(voiced + soft)), soft[-60:] + voiced + soft)
        self.assertEqual(list(following.finish()), [])

    def test_switch_pause_pcm_issue_374(self):
        rate = 24000
        lead = struct.pack("<h", -329) * 7200
        inside = struct.pack("<h", 11) * 6000
        tail = struct.pack("<h", 329) * 10800
        voiced = struct.pack("<hhh", -330, 330, -32768)
        raw = lead + voiced + inside + voiced + tail
        cases = [
            (True, False, lead + voiced + inside + voiced + tail[:9600]),
            (False, False, voiced + inside + voiced + tail[:9600]),
            (False, True, voiced + inside + voiced + tail),
            (True, True, raw),
        ]
        for first, last, expected in cases:
            with self.subTest(first=first, last=last):
                pause = speech.SegmentPause(rate, first, last)
                chunks = [out for i in range(0, len(raw), 1001) for out in pause.feed(raw[i:i + 1001])]
                chunks.extend(pause.finish())
                self.assertTrue(all(chunk and len(chunk) % 2 == 0 for chunk in chunks))
                self.assertEqual(b"".join(chunks), expected)

    def test_switch_pause_streams_and_discards_quiet_segments_issue_374(self):
        voiced = struct.pack("<h", 330)
        quiet = struct.pack("<h", -329) * 7200
        first = speech.SegmentPause(24000, True, False)
        self.assertEqual(list(first.feed(voiced + quiet)), [voiced])
        self.assertEqual(b"".join(first.feed(voiced)), quiet + voiced)
        self.assertEqual(list(first.finish()), [])
        for is_first, is_last in ((True, False), (False, False), (False, True)):
            with self.subTest(first=is_first, last=is_last):
                pause = speech.SegmentPause(24000, is_first, is_last)
                self.assertEqual(list(pause.feed(quiet[:1])), [])
                self.assertEqual(list(pause.feed(quiet[1:])), [])
                self.assertEqual(list(pause.finish()), [])


class WorkerTest(unittest.TestCase):
    def run_pocket(self, requests, models, normalizer, loader=None):
        def thread(target, **_):
            """The English model loads at once; the stdin reader does not run."""
            if target is speech_worker._watch_parent:
                return mock.Mock()
            return loader or mock.Mock(start=target, is_alive=lambda: False)

        out = io.BytesIO()
        pending = mock.Mock()
        pending.get.side_effect = [*requests, StopIteration]
        with mock.patch.dict(sys.modules, {"pocket_tts": mock.Mock(TTSModel=models),
                                          "zyphra_textnorm": mock.Mock(Normalizer=lambda: normalizer)}), \
                mock.patch.object(speech_worker.os, "dup"), mock.patch.object(speech_worker.os, "dup2"), \
                mock.patch.object(speech_worker.os, "fdopen", return_value=nullcontext(out)), \
                mock.patch.object(speech_worker.queue, "Queue", return_value=pending), \
                mock.patch.object(speech_worker.threading, "Thread", side_effect=thread):
            with self.assertRaises(StopIteration):
                speech_worker._pocket()
        frames = []
        out.seek(0)
        while header := out.read(speech.FRAME.size):
            kind, size = speech.FRAME.unpack(header)
            frames.append((kind, out.read(size)))
        return frames

    def test_pocket_models_and_voice_states_issue_374(self):
        italian = mock.Mock(sample_rate=24000)
        english = mock.Mock(sample_rate=24000)
        chunk = mock.MagicMock()
        voiced = struct.pack("<h", 330)
        chunk.numpy.return_value.clip.return_value.__mul__.return_value.astype.return_value.tobytes.return_value = voiced
        for model in (italian, english):
            model.generate_audio_stream.side_effect = lambda *a, **k: iter([chunk])
        models = mock.Mock()
        models.load_model.side_effect = [italian, english]
        norm = mock.Mock()
        norm.normalize.side_effect = lambda text, lang: text
        stop = threading.Event()
        request = ({"voice": "giovanni", "text": "PR #374 e cache. Please send the queue. Grazie."}, stop)
        frames = self.run_pocket([request, request], models, norm)
        self.assertEqual(frames, [(b"R", (24000).to_bytes(4, "big"))] + [(b"A", voiced)] * 3 + [(b"E", b"")]
                         + [(b"A", voiced)] * 3 + [(b"E", b"")])
        self.assertEqual(models.load_model.call_args_list, [
            mock.call(language="italian_24l"), mock.call(language="english_2026-10")])
        italian.get_state_for_audio_prompt.assert_called_once_with("giovanni")
        english.get_state_for_audio_prompt.assert_called_once_with("giovanni")
        self.assertEqual(italian.generate_audio_stream.call_args_list, [
            mock.call(italian.get_state_for_audio_prompt.return_value, "PR numero 374 e cash.", stop=stop),
            mock.call(italian.get_state_for_audio_prompt.return_value, " Grazie.", stop=stop),
        ] * 2)
        self.assertEqual(english.generate_audio_stream.call_args_list, [
            mock.call(english.get_state_for_audio_prompt.return_value, " Please send the queue.", stop=stop),
        ] * 2)
        self.assertEqual(norm.normalize.call_args_list, [
            mock.call("PR numero 374 e cache.", "it"), mock.call(" Please send the queue.", "en"),
            mock.call(" Grazie.", "it"),
        ] * 2)

    def test_pocket_shortens_switch_pause_issue_374(self):
        rate = 24000
        italian = mock.Mock(sample_rate=rate)
        english = mock.Mock(sample_rate=rate)
        lead = b"\0\0" * 7200
        tail = b"\0\0" * 10800
        voiced = struct.pack("<hh", -1200, 1200)
        chunks = []
        for pcm in (lead, voiced, tail):
            chunk = mock.MagicMock()
            chunk.numpy.return_value.clip.return_value.__mul__.return_value.astype.return_value.tobytes.return_value = pcm
            chunks.append(chunk)
        for model in (italian, english):
            model.generate_audio_stream.side_effect = lambda *a, **k: iter(chunks)
        models = mock.Mock()
        models.load_model.side_effect = [italian, english]
        norm = mock.Mock()
        norm.normalize.side_effect = lambda text, lang: text
        requests = [({"voice": "giovanni", "text": text}, threading.Event()) for text in
                    ("Ciao.", "Ciao. Please send the report.")]
        frames = self.run_pocket(requests, models, norm)
        end = frames.index((b"E", b""))
        self.assertEqual(frames[1:end], [(b"A", pcm) for pcm in (lead, voiced, tail)])
        self.assertEqual(b"".join(pcm for kind, pcm in frames[end + 1:] if kind == b"A"),
                         lead + voiced + tail[:9600] + voiced + tail)
        self.assertEqual(frames[-1], (b"E", b""))

    def test_pocket_english_unavailable_and_cancel_issue_374(self):
        for failure in (FileNotFoundError(), mock.Mock(sample_rate=44100)):
            with self.subTest(failure=failure):
                italian = mock.Mock(sample_rate=24000)
                models = mock.Mock()
                models.load_model.side_effect = [italian, failure]
                norm = mock.Mock()
                norm.normalize.side_effect = lambda text, lang: text
                chunk = mock.MagicMock()
                chunk.numpy.return_value.clip.return_value.__mul__.return_value.astype.return_value.tobytes.return_value = CHUNK

                def generate(state, text, stop):
                    yield chunk
                    if "cancel" in text:
                        stop.set()
                    yield chunk

                italian.generate_audio_stream.side_effect = generate
                requests = [({"voice": "giovanni", "text": text}, threading.Event()) for text in
                            ("Please cancel the report. Grazie.", "Please send the report.")]
                frames = self.run_pocket(requests, models, norm)
                self.assertEqual(frames, [(b"R", (24000).to_bytes(4, "big")), (b"A", CHUNK), (b"E", b""),
                                          (b"A", CHUNK), (b"A", CHUNK), (b"E", b"")])
                self.assertEqual(models.load_model.call_count, 2)
                self.assertEqual([call.args[1] for call in italian.generate_audio_stream.call_args_list],
                                 ["Please cancel the report. Grazie.", "Please send the report."])

    def test_a_slow_english_load_does_not_hold_the_sentence_issue_374(self):
        """The service kills an engine that is silent for STALL_S: the Italian model speaks while English loads."""
        self.assertLess(speech_worker.ENGLISH_WAIT_S, speech.STALL_S / 2)
        italian = mock.Mock(sample_rate=24000)
        italian.generate_audio_stream.return_value = []
        loader = mock.Mock()
        models = mock.Mock()
        models.load_model.side_effect = [italian]
        norm = mock.Mock()
        norm.normalize.side_effect = lambda text, lang: text
        elapsed = 0.0

        def join(timeout):
            nonlocal elapsed
            self.assertLessEqual(timeout, 0.1)
            elapsed += timeout

        loader.join.side_effect = join
        with mock.patch.object(speech_worker.time, "monotonic", side_effect=lambda: elapsed):
            self.run_pocket([({"voice": "giovanni", "text": "Please send the report."}, threading.Event())],
                            models, norm, loader)
        self.assertAlmostEqual(elapsed, speech_worker.ENGLISH_WAIT_S, delta=0.11)
        self.assertGreater(loader.join.call_count, 1)
        self.assertEqual(italian.generate_audio_stream.call_args.args[1], "Please send the report.")
        norm.normalize.assert_called_once_with("Please send the report.", "it")

    def test_cancel_during_english_load_issue_374(self):
        italian = mock.Mock(sample_rate=24000)
        models = mock.Mock()
        models.load_model.return_value = italian
        stop = threading.Event()
        loader = mock.Mock()
        loader.join.side_effect = lambda _: stop.set()
        frames = self.run_pocket([({"voice": "giovanni", "text": "Please send the report."}, stop)],
                                 models, mock.Mock(), loader)
        loader.join.assert_called_once_with(0.1)
        italian.get_state_for_audio_prompt.assert_not_called()
        italian.generate_audio_stream.assert_not_called()
        self.assertEqual(frames, [(b"R", (24000).to_bytes(4, "big")), (b"E", b"")])

    def test_pocket_setup_downloads_english_voices_or_keeps_italian_issue_374(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                italian, english = mock.Mock(), mock.Mock()
                italian.generate_audio_stream.return_value = [mock.Mock(numel=lambda: 1)]
                models = mock.Mock()
                models.load_model.side_effect = [italian, FileNotFoundError() if missing else english]
                with mock.patch.dict(sys.modules, {"pocket_tts": mock.Mock(TTSModel=models),
                                                  "zyphra_textnorm": mock.Mock()}), redirect_stdout(io.StringIO()) as out:
                    speech_worker._setup()
                self.assertEqual(models.load_model.call_args_list, [
                    mock.call(language="italian_24l"), mock.call(language="english_2026-10")])
                expected = [mock.call(voice) for voice in speech.POCKET_VOICES]
                self.assertEqual(italian.get_state_for_audio_prompt.call_args_list, expected)
                self.assertEqual(english.get_state_for_audio_prompt.call_args_list, [] if missing else expected)
                self.assertEqual(bool(out.getvalue()), missing)

    def test_the_zonos_wrapper_does_not_shadow_python_modules(self):
        """Bug (2026-12-10): the real server never started: supervisor/calendar.py stood for the standard one."""
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "zonos3_mlx.py").write_text(
                "import calendar, sys; print(calendar.__file__, sys.argv[1:], flush=True)")
            # its stdin stays open: closed, the wrapper takes the service for gone and ends
            proc = subprocess.Popen([sys.executable, str(speech.WORKER), "--zonos", "model"], cwd=folder,
                                    env={**speech._env(), "PYTHONPATH": folder}, stdin=subprocess.PIPE, text=True,
                                    stdout=subprocess.PIPE)
            with proc:
                said = proc.stdout.readline()
                proc.stdin.close()
        self.assertIn("['model']", said)
        self.assertNotIn("supervisor", said)
