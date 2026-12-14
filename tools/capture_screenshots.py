#!/usr/bin/env python3
"""Capture dashboard screenshots for UI verification (ticket 07).

One command:  .venv/bin/python tools/capture_screenshots.py

Starts the simulator (known scenario) and the dashboard, then screenshots the
UI with headless chromium at laptop (1440x900) and iPad (820x1180) viewports
across the states: playing, paused, track switch, device offline, reappeared.
PNGs land in shots/.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

from rig import Rig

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


def shoot(url, path, w, h):
    subprocess.run(
        [CHROMIUM, "--headless=new", "--disable-gpu", "--no-sandbox",
         f"--screenshot={path}", f"--window-size={w},{h}",
         "--timeout=8000", "--hide-scrollbars", url],
        check=True, capture_output=True, timeout=60)


def main() -> int:
    os.makedirs(SHOTS, exist_ok=True)
    rig = Rig(SIM_ARGS)
    base = rig.base
    try:
        # wait for the dashboard to come online
        rig.wait_online(20)

        for label, at in CAPTURES:
            wait = at - rig.t()
            if wait > 0:
                time.sleep(wait)
            for vp, (w, h) in VIEWPORTS.items():
                path = os.path.join(SHOTS, f"{label}-{vp}.png")
                shoot(base + "/", path, w, h)
                print(f"captured {path}")
        # DJ view (shared countdown) in idle and running states
        for label, payload in (("dj-idle", {"action": "set", "seconds": 754}),
                               ("dj-running", {"action": "start"})):
            req = urllib.request.Request(
                f"{base}/api/timer", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=5).read()
            for vp, (w, h) in VIEWPORTS.items():
                path = os.path.join(SHOTS, f"{label}-{vp}.png")
                shoot(base + "/dj", path, w, h)
                print(f"captured {path}")
    finally:
        rig.stop()
    print(f"done -> {SHOTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
