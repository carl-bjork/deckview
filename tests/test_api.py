"""End-to-end JSON contract test (ticket 04): run the StagelinQ simulator and
the dashboard, then assert the server's externally visible output on
/api/state and /events. External behavior only.

Run: .venv/bin/python -m pytest tests/test_api.py
"""
import json
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

REPO = __file__.rsplit("/tests/", 1)[0]
PY = sys.executable


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_http(url, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return json.loads(r.read())
        except Exception:
            time.sleep(0.25)
    raise TimeoutError(f"server did not answer {url}")


def _wait_state(base, predicate, timeout=15.0):
    """Poll /api/state until predicate(snapshot) holds (StateMap values arrive
    shortly after the device-online broadcast)."""
    deadline = time.monotonic() + timeout
    snap = None
    while time.monotonic() < deadline:
        snap = _wait_http(f"{base}/api/state", timeout=5)
        if predicate(snap):
            return snap
        time.sleep(0.25)
    return snap


@pytest.fixture(scope="module")
def sim_and_server():
    port = _free_port()
    sim = subprocess.Popen(
        [PY, f"{REPO}/tools/stagelinq_sim.py", "--loop",
         "--disappear-at", "9999", "--track-change-every", "0",
         "--announce-to", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    server = subprocess.Popen(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(port),
         "--bind-interface", "lo"],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        # wait until the dashboard has discovered the simulated device
        deadline = time.monotonic() + 20
        snap = None
        while time.monotonic() < deadline:
            snap = _wait_http(f"{base}/api/state", timeout=5)
            if snap["device"]["online"]:
                break
            time.sleep(0.5)
        assert snap is not None and snap["device"]["online"], \
            "dashboard never came online against the simulator"
        yield base
    finally:
        server.terminate()
        sim.terminate()
        server.wait(timeout=5)
        sim.wait(timeout=5)


def test_api_state_contract(sim_and_server):
    base = sim_and_server
    snap = _wait_state(base, lambda s: s["device"]["online"]
                       and next(d for d in s["decks"] if d["deck"] == 1)["state"] == "playing")

    assert snap["kind"] == "snapshot"
    assert isinstance(snap["server_time"], float)
    assert snap["device"]["online"] is True
    assert snap["device"]["ip"] is not None

    decks = {d["deck"]: d for d in snap["decks"]}
    assert set(decks) == {1, 2}

    # simulator scenario: deck 1 playing, deck 2 paused-but-loaded
    d1 = decks[1]
    assert d1["state"] == "playing"
    assert d1["loaded"] is True
    assert d1["title"]
    # sim's initial deck-1 track ("Midnight Runner") is rated 5/5 stars
    assert d1["rating"] == 5
    assert d1["bpm"] == pytest.approx(128.0, abs=0.5)
    assert d1["effective_bpm"] == pytest.approx(d1["bpm"], abs=1.0)
    assert d1["elapsed_s"] is not None and d1["elapsed_s"] >= 0
    assert d1["total_s"] is not None and d1["total_s"] > 0
    assert d1["remaining_s"] is not None and d1["remaining_s"] >= 0
    assert 0.0 <= d1["progress"] <= 1.0
    # elapsed + remaining ~= total
    assert d1["elapsed_s"] + d1["remaining_s"] == pytest.approx(d1["total_s"], abs=1.0)

    d2 = decks[2]
    assert d2["state"] in ("playing", "paused")
    assert d2["loaded"] is True


def test_waveform_in_snapshot(sim_and_server):
    """The sim serves a synthetic library over FileTransfer; once the client
    has downloaded it, loaded decks must carry the full-resolution 3-band
    waveform (the UI renders a sliding time window from these columns)."""
    base = sim_and_server
    snap = _wait_state(
        base,
        lambda s: s["device"]["online"]
        and all(
            d["loaded"] and isinstance(d.get("waveform"), list) and len(d["waveform"]) == 1025
            for d in s["decks"]
        ),
        timeout=25.0,
    )
    for d in snap["decks"]:
        assert d["loaded"] and isinstance(d.get("waveform"), list)
        assert len(d["waveform"]) == 1025
        assert all(len(col) == 3 and all(0 <= v <= 255 for v in col) for col in d["waveform"])


def test_elapsed_time_advances(sim_and_server):
    base = sim_and_server
    a = _wait_state(base, lambda s: s["device"]["online"]
                    and next(d for d in s["decks"] if d["deck"] == 1)["elapsed_s"] is not None)
    time.sleep(2.5)
    b = _wait_http(f"{base}/api/state")
    e1 = next(d for d in a["decks"] if d["deck"] == 1)
    e2 = next(d for d in b["decks"] if d["deck"] == 1)
    assert e2["elapsed_s"] > e1["elapsed_s"]


def test_events_sse_beat_frames_and_heartbeat(sim_and_server):
    req = urllib.request.Request(f"{sim_and_server}/events")
    frames = []
    with urllib.request.urlopen(req, timeout=8) as r:
        deadline = time.monotonic() + 6
        buf = b""
        while time.monotonic() < deadline and len(frames) < 8:
            chunk = r.read1(4096)
            if not chunk:
                break
            buf += chunk
            while b"\n\n" in buf:
                raw, buf = buf.split(b"\n\n", 1)
                for line in raw.split(b"\n"):
                    if line.startswith(b"data: "):
                        frames.append(json.loads(line[6:]))

    assert frames, "no SSE frames received"
    kinds = [f["kind"] for f in frames]
    # beat-driven frames arrive (sim streams ~2 Hz per deck)
    assert "beat" in kinds
    # and the initial snapshot frame is sent immediately on connect
    assert kinds[0] == "snapshot"
    for f in frames:
        assert "decks" in f and "device" in f


def test_index_page_served(sim_and_server):
    with urllib.request.urlopen(f"{sim_and_server}/", timeout=5) as r:
        html = r.read().decode()
    assert r.status == 200
    assert "deckview" in html
    assert 'id="card-1"' in html and 'id="card-2"' in html
    # the SSE wiring lives in the shared bootstrap script
    assert 'src="/common.js"' in html


@pytest.fixture(scope="module")
def muted_sim_and_server():
    """Sim that goes silent (no discovery broadcasts, TCP kept open) after
    ~4 s: the cable-pull scenario. The dashboard must mark the device
    offline even though no TCP error ever arrives."""
    port = _free_port()
    sim = subprocess.Popen(
        [PY, f"{REPO}/tools/stagelinq_sim.py", "--loop",
         "--name", "prime2-mute",
         "--mute-at", "4", "--disappear-at", "9999", "--track-change-every", "0",
         "--announce-to", "127.0.0.1",
         # distinct TCP ports: the module-scoped sim of the other fixture may
         # still be alive (same-scope fixtures overlap), and 51338 would clash
         "--service-port", "51438", "--statemap-port", "51439",
         "--beatinfo-port", "51440", "--filetransfer-port", "51441"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    server = subprocess.Popen(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(port),
         "--bind-interface", "lo"],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20
        snap = None
        while time.monotonic() < deadline:
            snap = _wait_http(f"{base}/api/state", timeout=5)
            if snap["device"]["online"]:
                break
            time.sleep(0.5)
        assert snap is not None and snap["device"]["online"], \
            "dashboard never came online against the simulator"
        yield base
    finally:
        server.terminate()
        sim.terminate()
        server.wait(timeout=5)
        sim.wait(timeout=5)


def test_device_marked_offline_when_announcements_stop(muted_sim_and_server):
    """Cable-pull regression: TCP stays half-open (no socket error), only the
    UDP discovery announcements stop. The watchdog must flip online->false."""
    base = muted_sim_and_server
    deadline = time.monotonic() + 20  # mute at 4s + 5s watchdog timeout + margin
    snap = None
    while time.monotonic() < deadline:
        snap = _wait_http(f"{base}/api/state", timeout=5)
        if not snap["device"]["online"]:
            break
        time.sleep(0.5)
    assert snap is not None and snap["device"]["online"] is False, \
        "device still reported online after announcements stopped"


@pytest.fixture(scope="module")
def mute_cycle_sim_and_server():
    """Sim that stops announcing at ~4 s (cable pull, TCP stays open) and
    resumes at ~14 s (cable replugged)."""
    port = _free_port()
    sim = subprocess.Popen(
        [PY, f"{REPO}/tools/stagelinq_sim.py", "--loop",
         "--name", "prime2-cycle",
         "--mute-at", "4", "--unmute-at", "14",
         "--disappear-at", "9999", "--track-change-every", "0",
         "--announce-to", "127.0.0.1",
         # distinct TCP ports: same-scope fixtures overlap, 51338 would clash
         "--service-port", "51538", "--statemap-port", "51539",
         "--beatinfo-port", "51540", "--filetransfer-port", "51541"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    server = subprocess.Popen(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(port),
         "--bind-interface", "lo"],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20
        snap = None
        while time.monotonic() < deadline:
            snap = _wait_http(f"{base}/api/state", timeout=5)
            if snap["device"]["online"]:
                break
            time.sleep(0.5)
        assert snap is not None and snap["device"]["online"], \
            "dashboard never came online against the simulator"
        yield base
    finally:
        server.terminate()
        sim.terminate()
        server.wait(timeout=5)
        sim.wait(timeout=5)


def test_device_recovers_when_announcements_resume(mute_cycle_sim_and_server):
    """Cable replug regression: after the watchdog marked the device offline,
    resumed announcements must re-register it and flip online back to true."""
    base = mute_cycle_sim_and_server
    # mute at 4s + 5s watchdog timeout + margin
    snap = _wait_state(base, lambda s: not s["device"]["online"], timeout=20)
    assert snap["device"]["online"] is False, \
        "device was not marked offline after announcements stopped"
    # unmute at 14s + rediscovery + margin
    snap = _wait_state(base, lambda s: s["device"]["online"], timeout=25)
    assert snap["device"]["online"] is True, \
        "device did not come back online after announcements resumed"
    # and it must actually be usable again: StateMap subscription re-established
    snap = _wait_state(
        base,
        lambda s: any(d["loaded"] and d["title"] for d in s["decks"]),
        timeout=20,
    )
    assert any(d["loaded"] and d["title"] for d in snap["decks"]), \
        "no track data flowing after reconnect"
