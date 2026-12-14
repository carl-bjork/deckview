#!/usr/bin/env python3
"""Shared validation rig for tools: simulator + dashboard subprocesses.

Starts tools/stagelinq_sim.py and the dashboard (python -m app) on a free
port, waits until the dashboard has discovered the simulated device, and
cleans both up. Used by tools/harness.py and tools/capture_screenshots.py.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request

REPO = __file__.rsplit("/tools/", 1)[0]
PY = sys.executable


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get_json(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


class Rig:
    """sim + dashboard running together; call stop() when done."""

    def __init__(self, sim_args=(), server_log=None):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.t0 = time.monotonic()
        sim_cmd = [PY, f"{REPO}/tools/stagelinq_sim.py", "--announce-to", "127.0.0.1",
                   *sim_args]
        self.sim = subprocess.Popen(sim_cmd, cwd=REPO,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.server_log = server_log
        log = server_log if server_log is not None else subprocess.DEVNULL
        self.server = subprocess.Popen(
            [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(self.port),
             "--bind-interface", "lo"],
            cwd=REPO, stdout=log, stderr=subprocess.STDOUT)

    def t(self) -> float:
        """Seconds since the rig started (matches the simulator's clock)."""
        return time.monotonic() - self.t0

    def wait_for(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        snap = None
        while time.monotonic() < deadline:
            try:
                snap = get_json(f"{self.base}/api/state")
                if predicate(snap):
                    return snap, True
            except Exception:
                pass
            time.sleep(0.15)
        return snap, False

    def wait_until(self, sim_time, predicate, margin=6.0):
        timeout = max(1.0, sim_time - self.t() + margin)
        return self.wait_for(predicate, timeout)

    def wait_online(self, timeout=20):
        return self.wait_for(lambda s: s["device"]["online"], timeout)

    def stop(self):
        self.server.terminate()
        self.sim.terminate()
        try:
            self.server.wait(timeout=5)
            self.sim.wait(timeout=5)
        except Exception:
            self.server.kill()
            self.sim.kill()
        if self.server_log is not None:
            try:
                self.server_log.close()
            except Exception:
                pass
