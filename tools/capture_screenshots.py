#!/usr/bin/env python3
"""Capture dashboard screenshots for UI verification (ticket 07).

One command:  .venv/bin/python tools/capture_screenshots.py

Starts the simulator (known scenario) and the dashboard, then screenshots the
UI with headless chromium at laptop (1440x900) and iPad (820x1180) viewports
across the states: playing, paused, track switch, device offline, reappeared.
PNGs land in shots/.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time

REPO = __file__.rsplit("/tools/", 1)[0]
PY = sys.executable
SHOTS = os.path.join(REPO, "shots")
CHROMIUM = "/usr/bin/chromium"

VIEWPORTS = {"laptop": (1440, 900), "ipad": (820, 1180)}

# (label, sim-time to capture at)
# sim scenario: d1 plays t=0.5; d2 plays t=8; d2 pauses t=16; d2 resumes t=24;
# track switches t=12 (d1), t=24 (d2); disappear t=34; reappear t=40
CAPTURES = [
    ("paused-deck2", 5),
    ("both-playing", 11),
    ("track-switch", 13),
    ("paused-again", 18),
    ("offline", 36),
    ("reappeared", 43),
]

SIM_ARGS = [
    "--loop",
    "--deck2-play-at", "8",
    "--deck2-pause-at", "16",
    "--deck2-resume-at", "24",
    "--sync-on-at", "10",
    "--sync-off-at", "18",
    "--track-change-every", "12",
    "--disappear-at", "34",
    "--reappear-at", "40",
]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def shoot(url, path, w, h):
    subprocess.run(
        [CHROMIUM, "--headless=new", "--disable-gpu", "--no-sandbox",
         f"--screenshot={path}", f"--window-size={w},{h}",
         "--timeout=8000", "--hide-scrollbars", url],
        check=True, capture_output=True, timeout=60)


def main() -> int:
    os.makedirs(SHOTS, exist_ok=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    sim = subprocess.Popen(
        [PY, f"{REPO}/tools/stagelinq_sim.py", "--announce-to", "127.0.0.1", *SIM_ARGS],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.monotonic()
    server = subprocess.Popen(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(port),
         "--bind-interface", "lo"],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # wait for the dashboard to come online
        import urllib.request, json
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{base}/api/state", timeout=2) as r:
                    if json.loads(r.read())["device"]["online"]:
                        break
            except Exception:
                pass
            time.sleep(0.3)

        for label, at in CAPTURES:
            wait = at - (time.monotonic() - t0)
            if wait > 0:
                time.sleep(wait)
            for vp, (w, h) in VIEWPORTS.items():
                path = os.path.join(SHOTS, f"{label}-{vp}.png")
                shoot(base + "/", path, w, h)
                print(f"captured {path}")
        # DJ view (shared countdown) in idle and running states
        import urllib.request as _rq
        for label, payload in (("dj-idle", {"action": "set", "seconds": 754}),
                               ("dj-running", {"action": "start"})):
            req = _rq.Request(f"{base}/api/timer", data=json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            _rq.urlopen(req, timeout=5).read()
            for vp, (w, h) in VIEWPORTS.items():
                path = os.path.join(SHOTS, f"{label}-{vp}.png")
                shoot(base + "/dj", path, w, h)
                print(f"captured {path}")
    finally:
        server.terminate()
        sim.terminate()
        try:
            server.wait(timeout=5)
            sim.wait(timeout=5)
        except Exception:
            server.kill()
            sim.kill()
    print(f"done -> {SHOTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
