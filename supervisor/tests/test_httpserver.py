"""Regression tests for local connection bursts causing proxy 502s (#546)."""
import ast
import http.client
import socket
import threading
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from supervisor.httpserver import LocalServer


class LocalServerTest(unittest.TestCase):
    def test_proxy_502_connection_burst_fits_before_first_accept(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        with LocalServer(("127.0.0.1", 0), Handler) as server, ExitStack() as clients:
            burst = []
            for _ in range(40):
                client = clients.enter_context(socket.create_connection(server.server_address, timeout=30))
                client.sendall(b"GET / HTTP/1.0\r\n\r\n")
                burst.append(client)

            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for client in burst:
                    with http.client.HTTPResponse(client) as response:
                        response.begin()
                        self.assertEqual(response.status, 200)
            finally:
                server.shutdown()
                thread.join()

    def test_proxy_502_short_queue_cannot_return_in_another_server(self):
        supervisor = Path(__file__).resolve().parents[1]
        plain_servers = {"HTTPServer", "ThreadingHTTPServer"}
        violations = []
        for path in sorted(supervisor.rglob("*.py")):
            relative = path.relative_to(supervisor)
            if relative.parts[0] == "tests" or relative == Path("httpserver.py"):
                continue
            for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "http.server":
                    if any(alias.name in plain_servers or alias.name == "*" for alias in node.names):
                        violations.append(f"{relative}:{node.lineno}")
                elif isinstance(node, ast.Attribute) and node.attr in plain_servers:
                    violations.append(f"{relative}:{node.lineno}")
        self.assertEqual(violations, [], "Use a server from supervisor.httpserver to keep the larger queue.")
