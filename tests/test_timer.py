"""External JSON contract tests for the shared countdown timer (DJ view).

The timer is device-independent server state, so these run the dashboard
without the simulator and assert only what is externally visible:
POST /api/timer, the "timer" object in /api/state and /events snapshots,
and the /dj page. Run: .venv/bin/python -m pytest tests/test_timer.py
"""
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

REPO = __file__.rsplit("/tests/", 1)[0]
PY = sys.executable

MAX_TIMER_S = 23 * 3600 + 59 * 60 + 59


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get_json(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def _post(base, payload, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{base}/api/timer", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    proc = subprocess.Popen(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(port),
         "--bind-interface", "lo"],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                _get_json(f"{base}/api/state", timeout=2)
                break
            except Exception:
                time.sleep(0.25)
        else:
            raise TimeoutError("server did not answer /api/state")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_timer_in_initial_state(server):
    snap = _get_json(f"{server}/api/state")
    assert "timer" in snap
    t = snap["timer"]
    assert t["set_s"] is None
    assert t["running"] is False
    assert t["expired"] is False
    assert t["end_at"] is None


def test_timer_set_start_pause_reset(server):
    base = server
    status, snap = _post(base, {"action": "set", "seconds": 90})
    assert status == 200
    assert snap["kind"] == "timer"
    t = snap["timer"]
    assert t["set_s"] == 90
    assert t["remaining_s"] == pytest.approx(90, abs=1)
    assert t["running"] is False

    # visible on /api/state too
    t = _get_json(f"{base}/api/state")["timer"]
    assert t["set_s"] == 90 and t["running"] is False

    status, snap = _post(base, {"action": "start"})
    assert status == 200
    t = snap["timer"]
    assert t["running"] is True
    assert t["expired"] is False
    assert t["end_at"] == pytest.approx(snap["server_time"] + 90, abs=2)
    assert t["remaining_s"] == pytest.approx(90, abs=2)

    # remaining decreases over time
    time.sleep(1.5)
    t = _get_json(f"{base}/api/state")["timer"]
    assert t["running"] is True
    assert 87 <= t["remaining_s"] <= 89

    status, snap = _post(base, {"action": "pause"})
    assert status == 200
    t = snap["timer"]
    assert t["running"] is False
    assert 86 <= t["remaining_s"] <= 90
    assert t["end_at"] is None

    status, snap = _post(base, {"action": "reset"})
    assert status == 200
    t = snap["timer"]
    assert t["running"] is False
    assert t["expired"] is False
    assert t["remaining_s"] == pytest.approx(90, abs=0.5)


def test_timer_clamps_to_max(server):
    base = server
    status, snap = _post(base, {"action": "set", "seconds": 999999})
    assert status == 200
    assert snap["timer"]["set_s"] == MAX_TIMER_S  # 23:59:59
    assert snap["timer"]["remaining_s"] == pytest.approx(MAX_TIMER_S, abs=1)


def test_timer_rejects_bad_requests(server):
    base = server
    status, body = _post(base, {"action": "set", "seconds": -5})
    assert status == 400 and "error" in body
    status, body = _post(base, {"action": "explode"})
    assert status == 400 and "error" in body
    status, body = _post(base, {"action": "set"})  # missing seconds
    assert status == 400 and "error" in body
    status, body = _post(base, None, raw=b"{not json")
    assert status == 400 and "error" in body


def test_timer_expires(server):
    base = server
    status, _ = _post(base, {"action": "set", "seconds": 1})
    assert status == 200
    status, _ = _post(base, {"action": "start"})
    assert status == 200
    deadline = time.monotonic() + 5
    t = None
    while time.monotonic() < deadline:
        t = _get_json(f"{base}/api/state")["timer"]
        if t["expired"]:
            break
        time.sleep(0.25)
    assert t["expired"] is True
    assert t["running"] is False
    assert t["remaining_s"] == 0
    assert t["end_at"] is None


def test_dj_page_served(server):
    with urllib.request.urlopen(f"{server}/dj", timeout=5) as r:
        html = r.read().decode()
    assert r.status == 200
    assert 'id="timer-display"' in html
    assert "/api/timer" in html
    # the SSE wiring lives in the shared bootstrap script
    assert 'src="/common.js"' in html


def test_sse_frames_carry_timer(server):
    req = urllib.request.Request(f"{server}/events")
    with urllib.request.urlopen(req, timeout=5) as r:
        buf = r.read1(65536)
    assert b"data: " in buf
    frame = json.loads(buf.split(b"data: ", 1)[1].split(b"\n", 1)[0])
    assert "timer" in frame
    assert "set_s" in frame["timer"] and "running" in frame["timer"]
