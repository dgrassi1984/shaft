"""The fixture listener exits after its directory disappears or its requests go quiet."""
from concurrent.futures import Future
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from io import StringIO
from pathlib import Path
import tempfile
import threading
import unittest
from contextlib import redirect_stdout

import fixture_server as fixture


class FixtureLifetimeTest(unittest.TestCase):
    def serve(self, idle_hours, handler=BaseHTTPRequestHandler):
        folder = tempfile.TemporaryDirectory()
        base = Path(folder.name)
        ready = Future()
        stopped = threading.Event()
        output = StringIO()

        def run():
            try:
                with redirect_stdout(output):
                    fixture.serve(base, 0, handler, idle_hours, ready.set_result)
            except Exception as error:
                if ready.done():
                    raise
                ready.set_exception(error)
            finally:
                stopped.set()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(folder.cleanup)
        return base, ready.result(timeout=2), stopped, output

    def test_directory_removed_stops_even_with_idle_timeout_disabled(self):
        base, _, stopped, output = self.serve(0)
        base.rmdir()
        self.assertTrue(stopped.wait(2))
        self.assertEqual(output.getvalue().splitlines(),
                         ["SHAFT fixture server stopped: its fixture directory disappeared"])

    def test_an_open_stream_delays_the_idle_exit_until_it_ends(self):
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: start\n\n")
                release.wait(3)

            def log_message(self, *_):
                pass

        _, address, stopped, output = self.serve(0.0002, Handler)
        conn = HTTPConnection(*address, timeout=2)
        self.addCleanup(conn.close)
        self.addCleanup(release.set)
        conn.request("GET", "/")
        with conn.getresponse() as response:
            self.assertEqual(response.readline(), b"data: start\n")
            self.assertFalse(stopped.wait(0.8))
            release.set()
            self.assertEqual(response.read(), b"\n")
        self.assertTrue(stopped.wait(2))
        self.assertEqual(output.getvalue().splitlines(), ["SHAFT fixture server stopped: no requests for 0.0002 hours"])


if __name__ == "__main__":
    unittest.main()
