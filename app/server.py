"""Stdlib HTTP + Server-Sent Events server for the deckview dashboard.

Endpoints:
  /            -> technician dashboard page
  /dj          -> DJ view page (shared countdown timer)
  /api/state   -> current snapshot as JSON (includes the shared timer)
  /api/timer   -> POST {"action": "set"|"start"|"pause"|"reset", "seconds"?}
                  controls the shared countdown; responds with a fresh snapshot
  /api/waveforms/reload -> POST, re-downloads the waveform library (m.db) from
                  the player; responds {"ok": bool, "detail": str}
  /events      -> SSE stream: a snapshot frame on every beat/StateMap change
                  (plus timer changes), plus a 1 Hz heartbeat so pauses,
                  disconnects and timer expiry are visible even when no beats
                  arrive. Slow clients drop frames; the next beat follows
                  within ~0.5 s.

No third-party dependencies.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .model import CountdownTimer

logger = logging.getLogger("deckview.server")

HEARTBEAT_INTERVAL_S = 1.0
CLIENT_QUEUE_MAX = 50  # frames buffered per SSE client before dropping
MAX_BODY_BYTES = 64 * 1024  # POST body cap; timer payloads are a few dozen bytes
SSE_MAX_AGE_S = 3600  # recycle SSE connections after an hour; clients reconnect

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _load_page(name: str) -> str:
    with open(os.path.join(STATIC_DIR, name), encoding="utf-8") as f:
        return f.read()


class Handler(BaseHTTPRequestHandler):
    """Request handler; reaches the DashboardServer via self.server.dashboard."""

    def log_message(self, *args):  # quiet
        pass

    @property
    def server_app(self) -> "DashboardServer":
        return self.server.dashboard

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        server = self.server_app
        if self.path == "/api/state":
            self._send_json(server._with_timer(server.client.snapshot()))
        elif self.path == "/events":
            self._handle_events()
        elif self.path == "/":
            self._send_page(server.page)
        elif self.path == "/dj":
            self._send_page(server.dj_page)
        elif self.path == "/favicon.svg":
            self._send_file("favicon.svg", "image/svg+xml")
        elif self.path in ("/common.css", "/common.js"):
            ctype = "text/css" if self.path.endswith(".css") else "text/javascript"
            self._send_file(self.path.lstrip("/"), f"{ctype}; charset=utf-8")
        else:
            self.send_response(404)
            self.end_headers()

    def _send_file(self, name: str, content_type: str):
        with open(os.path.join(STATIC_DIR, name), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_page(self, html: str):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        server = self.server_app
        if self.path == "/api/waveforms/reload":
            self._handle_waveform_reload()
            return
        if self.path != "/api/timer":
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                self._send_json({"error": "request body too large"}, status=413)
                return
            payload = json.loads(self.rfile.read(length) or b"{}")
            action = payload.get("action")
            now = time.time()
            if action == "set":
                server.timer.set(payload["seconds"], now)
            elif action == "start":
                server.timer.start(now)
            elif action == "pause":
                server.timer.pause(now)
            elif action == "reset":
                server.timer.reset()
            else:
                raise ValueError(f"unknown action: {action!r}")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as e:
            body = json.dumps({"error": str(e)}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        # push the change to all viewers immediately, then answer
        server.broadcast(server.client.snapshot(kind="timer"))
        self._send_json(server._with_timer(server.client.snapshot(kind="timer")))

    def _handle_waveform_reload(self):
        """Re-extract the waveform database on request. The download runs
        on the client's asyncio loop (the HTTP handler is a plain
        thread), so block this thread until it finishes."""
        client = self.server_app.client
        loop = getattr(client, "loop", None)
        if loop is None or not client.device.get("online"):
            self._send_json({"ok": False, "detail": "device offline"}, status=409)
            return
        fut = asyncio.run_coroutine_threadsafe(client.reload_waveforms(), loop)
        try:
            ok = fut.result(timeout=120)
        except Exception as e:
            self._send_json({"ok": False, "detail": str(e)}, status=502)
            return
        if ok:
            self._send_json({"ok": True, "detail": "waveform library reloaded"})
        else:
            self._send_json({"ok": False, "detail": "no usable m.db found on device"},
                            status=502)

    def _handle_events(self):
        server = self.server_app
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q: queue.Queue = queue.Queue(maxsize=CLIENT_QUEUE_MAX)
        with server._lock:
            server._queues.add(q)
        connected_at = time.monotonic()
        try:
            # send an immediate full snapshot so clients don't wait for a beat
            initial = server.client.snapshot()
            for d in initial["decks"]:
                server._waveform_sent[d["deck"]] = d.get("waveform")
            self._sse_write(json.dumps(server._with_timer(initial)))
            while server._running:
                if time.monotonic() - connected_at > SSE_MAX_AGE_S:
                    break  # recycle long-lived streams; the client reconnects
                try:
                    data = q.get(timeout=HEARTBEAT_INTERVAL_S)
                    self._sse_write(data)
                except queue.Empty:
                    self._sse_write(json.dumps(server._with_timer(
                        server.client.snapshot(kind="heartbeat"))))
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with server._lock:
                server._queues.discard(q)

    def _sse_write(self, data: str) -> None:
        self.wfile.write(f"data: {data}\n\n".encode())
        self.wfile.flush()


class _DashboardHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying a reference to the DashboardServer."""

    def __init__(self, addr, handler_cls, dashboard: "DashboardServer"):
        self.dashboard = dashboard
        super().__init__(addr, handler_cls)


class DashboardServer:
    def __init__(self, client, host: str = "0.0.0.0", port: int = 8080,
                 page: str | None = None, dj_page: str | None = None):
        self.client = client
        self.host = host
        self.port = port
        self.page = page if page is not None else _load_page("index.html")
        self.dj_page = dj_page if dj_page is not None else _load_page("dj.html")
        self.timer = CountdownTimer()
        self._queues: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        # last waveform object sent per deck; SSE frames omit the waveform
        # key while it is unchanged (see broadcast())
        self._waveform_sent: dict[int, object] = {}

        client.on_update = self.broadcast

    # ------------------------------------------------------------ snapshot

    def _with_timer(self, snapshot: dict) -> dict:
        """Attach the shared countdown to a client snapshot, computed against
        the snapshot's own server_time so clients interpolate drift-free."""
        snapshot["timer"] = self.timer.to_dict(snapshot["server_time"])
        return snapshot

    # ------------------------------------------------------------ broadcast

    def broadcast(self, snapshot: dict) -> None:
        """Called from the asyncio thread on every beat/StateMap change.
        The waveform only changes on track load/unload/reload, so frames
        omit the deck's waveform key while it is unchanged; clients keep
        the last received waveform. /api/state always returns it in full."""
        frame = dict(snapshot)
        decks = []
        for d in snapshot["decks"]:
            wave = d.get("waveform")
            if wave is self._waveform_sent.get(d["deck"]):
                d = {k: v for k, v in d.items() if k != "waveform"}
            else:
                self._waveform_sent[d["deck"]] = wave
            decks.append(d)
        frame["decks"] = decks
        data = json.dumps(self._with_timer(frame))
        with self._lock:
            queues = list(self._queues)
        for q in queues:
            try:
                q.put_nowait(data)
            except queue.Full:
                pass  # slow client: drop the frame, the next beat follows soon

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self._httpd = _DashboardHTTPServer((self.host, self.port), Handler, self)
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
