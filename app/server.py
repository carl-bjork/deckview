"""Stdlib HTTP + Server-Sent Events server for the deckview dashboard.

Endpoints:
  /          -> dashboard page (HTML placeholder until the UI lands)
  /api/state -> current snapshot as JSON
  /events    -> SSE stream: a snapshot frame on every beat/StateMap change,
                plus a 1 Hz heartbeat so pauses and disconnects are visible
                even when no beats arrive. Slow clients drop frames; the next
                beat follows within ~0.5 s.

No third-party dependencies.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger("deckview.server")

HEARTBEAT_INTERVAL_S = 1.0
CLIENT_QUEUE_MAX = 50  # frames buffered per SSE client before dropping

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _load_page() -> str:
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        return f.read()


class DashboardServer:
    def __init__(self, client, host: str = "0.0.0.0", port: int = 8080,
                 page: str | None = None):
        self.client = client
        self.host = host
        self.port = port
        self.page = page if page is not None else _load_page()
        self._queues: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False

        client.on_update = self.broadcast

    # ------------------------------------------------------------ broadcast

    def broadcast(self, snapshot: dict) -> None:
        """Called from the asyncio thread on every beat/StateMap change."""
        data = json.dumps(snapshot)
        with self._lock:
            queues = list(self._queues)
        for q in queues:
            try:
                q.put_nowait(data)
            except queue.Full:
                pass  # slow client: drop the frame, the next beat follows soon

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def _send_json(self, obj, status=200):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/state":
                    self._send_json(server.client.snapshot())
                elif self.path == "/events":
                    self._handle_events()
                elif self.path == "/":
                    body = server.page.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def _handle_events(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q: queue.Queue = queue.Queue(maxsize=CLIENT_QUEUE_MAX)
                with server._lock:
                    server._queues.add(q)
                try:
                    # send an immediate snapshot so clients don't wait for a beat
                    self._sse_write(json.dumps(server.client.snapshot()))
                    while server._running:
                        try:
                            data = q.get(timeout=HEARTBEAT_INTERVAL_S)
                            self._sse_write(data)
                        except queue.Empty:
                            self._sse_write(json.dumps(
                                server.client.snapshot(kind="heartbeat")))
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with server._lock:
                        server._queues.discard(q)

            def _sse_write(self, data: str) -> None:
                self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._running = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        logger.info("Dashboard on http://%s:%d", self.host, self.port)

    def stop(self) -> None:
        self._running = False
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"
