#!/usr/bin/env python3
"""deckview test harness (ticket 06). Single command, exits non-zero on failure:
    .venv/bin/python tools/harness.py
Scenario (sim seconds): t=0.5 d1 plays; t=8 d2 plays; t=10 d2 SYNC on; t=12 track
switch d1; t=16 d2 pauses; t=18 SYNC off; t=20 d1 pitch x1.05; t=24 d2 resumes +
track switch d2; t=28 pitch neutral; t=34 disappear; t=40 reappear.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
import urllib.request

REPO = __file__.rsplit("/tools/", 1)[0]
PY = sys.executable

SIM_ARGS = [
    "--loop",
    "--deck2-play-at", "8",
    "--deck2-pause-at", "16",
    "--deck2-resume-at", "24",
    "--sync-on-at", "10",
    "--sync-off-at", "18",
    "--pitch-at", "20",
    "--pitch", "1.05",
    "--pitch-off-at", "28",
    "--track-change-every", "12",
    "--disappear-at", "34",
    "--reappear-at", "40",
]

failures = []
checks = 0


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        failures.append(name)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get_json(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


class Rig:
    def __init__(self):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.sim = subprocess.Popen(
            [PY, f"{REPO}/tools/stagelinq_sim.py", "--announce-to", "127.0.0.1", *SIM_ARGS],
            cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.t0 = time.monotonic()
        self.server_log = open("/tmp/harness_server.log", "w")
        self.server = subprocess.Popen(
            [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(self.port),
             "--bind-interface", "lo"],
            cwd=REPO, stdout=self.server_log, stderr=subprocess.STDOUT)

    def t(self):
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

    def stop(self):
        self.server.terminate()
        self.sim.terminate()
        try:
            self.server.wait(timeout=5)
            self.sim.wait(timeout=5)
        except Exception:
            self.server.kill()
            self.sim.kill()
        try:
            self.server_log.close()
        except Exception:
            pass


def deck(snap, n):
    return next(d for d in snap["decks"] if d["deck"] == n)


def main() -> int:
    rig = Rig()
    sse_frames = []
    sse_stop = threading.Event()
    timeline = []  # (t, snapshot) recorded for the whole run

    def collect_sse():
        try:
            req = urllib.request.Request(f"{rig.base}/events")
            with urllib.request.urlopen(req, timeout=90) as r:
                buf = b""
                while not sse_stop.is_set():
                    chunk = r.read1(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n\n" in buf:
                        raw, buf = buf.split(b"\n\n", 1)
                        for line in raw.split(b"\n"):
                            if line.startswith(b"data: "):
                                try:
                                    sse_frames.append(json.loads(line[6:]))
                                except Exception:
                                    pass
        except Exception:
            pass

    try:
        def record():
            while not sse_stop.is_set():
                try:
                    snap = get_json(f"{rig.base}/api/state")
                    timeline.append((rig.t(), snap))
                except Exception:
                    pass
                time.sleep(0.2)
        threading.Thread(target=record, daemon=True).start()

        print("[1] discovery and initial deck state")
        snap, ok = rig.wait_for(lambda s: s["device"]["online"], 20)
        check("device comes online", ok)
        snap, ok = rig.wait_until(
            7.0,
            lambda s: s["device"]["online"]
            and deck(s, 1)["state"] == "playing" and deck(s, 2)["state"] == "paused")
        check("deck1 playing, deck2 paused+loaded initially", ok,
              json.dumps(snap and snap["decks"]))
        if snap:
            d1 = deck(snap, 1)
            check("deck1 bpm ~128", d1["bpm"] is not None and abs(d1["bpm"] - 128.0) < 1.0,
                  f"bpm={d1['bpm']}")
            check("deck1 has title/artist", bool(d1["title"]) and bool(d1["artist"]))
            check("deck1 comment is 'Gitarr'", d1.get("comment") == "Gitarr",
                  f"comment={d1.get('comment')!r}")
            check("deck1 total_s > 100", d1["total_s"] is not None and d1["total_s"] > 100,
                  f"total={d1['total_s']}")
            check("elapsed+remaining ~= total",
                  d1["elapsed_s"] is not None and d1["remaining_s"] is not None
                  and abs(d1["elapsed_s"] + d1["remaining_s"] - d1["total_s"]) < 1.5)
        sse_thread = threading.Thread(target=collect_sse, daemon=True)
        sse_thread.start()

        print("[2] deck2 play/pause/resume timeline")
        _, ok = rig.wait_until(9, lambda s: deck(s, 2)["state"] == "playing")
        check("deck2 playing after t=8", ok)
        _, ok = rig.wait_until(17, lambda s: deck(s, 2)["state"] == "paused")
        check("deck2 paused after t=16", ok)
        _, ok = rig.wait_until(25, lambda s: deck(s, 2)["state"] == "playing")
        check("deck2 playing again after t=24", ok)

        print("[3] sync flag (asserted post-hoc on the recorded timeline)")
        print("[4] pitch event (asserted post-hoc; deck1 track switches to 125.5 BPM at t=12)")
        print("[5] track rotation (asserted post-hoc)")

        print("[6] device disappear t=34 .. reappear t=40")
        _, ok = rig.wait_until(35, lambda s: 34.5 < rig.t() < 39 and not s["device"]["online"])
        check("device offline during disappear window", ok)
        _, ok = rig.wait_until(41, lambda s: s["device"]["online"])
        check("device back online after reappear", ok)

        time.sleep(1.0)
    finally:
        sse_stop.set()
        rig.stop()

    print("[7] post-hoc timeline assertions (sync / pitch / track rotation)")

    def value_at(n, key, lo, hi):
        return [(t, deck(s, n)[key]) for t, s in timeline
                if lo <= t <= hi and deck(s, n)[key] is not None]

    check("deck2 sync true in t=11..17", any(v for _, v in value_at(2, "sync", 11, 17)))
    check("deck2 sync false after t=19", not any(v for _, v in value_at(2, "sync", 19, 30)))

    pitched = value_at(1, "effective_bpm", 21, 27)
    raw = value_at(1, "bpm", 21, 27)
    check("effective_bpm = bpm * 1.05 while pitched",
          bool(pitched) and bool(raw)
          and all(abs(e - b * 1.05) < 0.5 for (_, e), (_, b) in zip(pitched, raw)),
          f"pitched={pitched[:2]} raw={raw[:2]}")
    after = value_at(1, "effective_bpm", 29, 33)
    raw_after = value_at(1, "bpm", 29, 33)
    check("effective_bpm back to raw bpm after pitch off",
          bool(after) and bool(raw_after)
          and all(abs(e - b) < 0.5 for (_, e), (_, b) in zip(after, raw_after)),
          f"after={after[:2]} raw={raw_after[:2]}")

    titles = {deck(s, n)["title"] for _, s in timeline for n in (1, 2)
              if deck(s, n)["title"]}
    check("multiple distinct tracks seen", len(titles) >= 3, f"titles={sorted(titles)}")

    print("[8] /events SSE stream")
    check("SSE frames received", len(sse_frames) > 10, f"frames={len(sse_frames)}")
    kinds = [f["kind"] for f in sse_frames]
    check("beat-driven frames present", "beat" in kinds)
    check("heartbeat frames present (1 Hz, incl. offline window)",
          kinds.count("heartbeat") >= 5, f"heartbeats={kinds.count('heartbeat')}")
    check("offline transition visible on stream",
          any(not f["device"]["online"] for f in sse_frames))
    check("online again visible on stream",
          any(f["device"]["online"] for f in sse_frames[-30:]))
    hb_times = [f["server_time"] for f in sse_frames if f["kind"] == "heartbeat"]
    if len(hb_times) >= 5:
        span = hb_times[-1] - hb_times[0]
        rate = (len(hb_times) - 1) / span if span > 0 else 0
        check("heartbeat cadence ~1 Hz", 0.5 <= rate <= 2.0, f"rate={rate:.2f}/s")

    print()
    if failures:
        print(f"HARNESS FAILED: {len(failures)}/{checks} checks failed: {failures}")
        return 1
    print(f"HARNESS OK: all {checks} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
