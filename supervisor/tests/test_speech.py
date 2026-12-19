"""Server speech through the app dispatcher with a fake Pocket process and ZONOS HTTP server."""
from __future__ import annotations

import http.client
import io
import json
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from supervisor import app_api, core, speech, speech_setup, voices, web, web_chat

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
                ]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                assert self.path == "/v2/generate"
                fake.body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("X-Sample-Rate", "44100")
                self.send_header("Content-Length", "12")
                self.end_headers()
                first = struct.pack("<ff", -0.5, 1.5)
                self.wfile.write(first[:5])
                if fake.release.wait(WAIT):
                    self.wfile.write(first[5:] + struct.pack("<f", float("nan")))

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
        self.assertEqual(list(response.stream), [])

    def test_crash_before_audio_returns_json_and_next_request_restarts(self):
        self.errors(self.post("crash before audio"), 503, "unavailable")
        self.assertIsNone(self.pocket.proc)
        self.assertEqual(list(self.post().stream), [CHUNK])

    def test_crash_mid_audio_ends_body_without_json_and_next_request_restarts(self):
        response = self.post("crash mid audio")
        self.assertEqual(response.status, 200)
        self.assertEqual(list(response.stream), [CHUNK])
        self.assertIsNone(self.pocket.proc)
        self.assertEqual(list(self.post().stream), [CHUNK])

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
            ("il 24/12", "il ventiquattro dicembre"),
            ("entro il 24/12", "entro il ventiquattro dicembre"),
            ("dal 24/12 al 25/12", "dal ventiquattro dicembre al venticinque dicembre"),
            ("del 24/12", "del ventiquattro dicembre"),
            ("24/12 alle 9:00", "ventiquattro dicembre alle nove"),
            ("ore 9.00 24/12", "ore nove ventiquattro dicembre"),
            ("il 24/12–25/12", "dal ventiquattro dicembre al venticinque dicembre"),
            ("venerdì 24/12", "venerdì ventiquattro dicembre"),
            ("MER. 23 dic. 2026 alle 9:00", "mercoledì 23 dicembre 2026 alle nove"),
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


class WorkerTest(unittest.TestCase):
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
