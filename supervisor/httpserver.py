"""The HTTP servers every local service is built on: the standard ones, with room for a burst of connections."""
from http import server


class LocalServer(server.ThreadingHTTPServer):
    """Up to 128 connections wait for accept (the most macOS allows by default). The standard library keeps 5: when an
    app opened and asked for eight things at once, macOS reset the rest and the proxy in front answered HTTP 502."""

    request_queue_size = 128


class SerialLocalServer(server.HTTPServer):
    """The same queue for a listener that answers one request at a time (the Google sign-in's callback)."""

    request_queue_size = LocalServer.request_queue_size
