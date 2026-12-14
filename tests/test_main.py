"""Entrypoint tests (app/main.py): argument validation is externally visible
as the process exit code and stderr. Run: .venv/bin/python -m pytest tests/test_main.py
"""
import os
import socket
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_unknown_bind_interface_rejected():
    proc = subprocess.run(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(_free_port()),
         "--bind-interface", "deckview-no-such-iface0"],
        cwd=REPO, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode != 0
    assert "deckview-no-such-iface0" in proc.stderr


def test_known_bind_interface_accepted():
    # "lo" exists on any Linux host; the server must start and answer
    port = _free_port()
    proc = subprocess.Popen(
        [PY, "-m", "app", "--host", "127.0.0.1", "--port", str(port),
         "--bind-interface", "lo"],
        cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        import json
        import time
        import urllib.request
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
                    assert json.loads(r.read())["device"]["online"] is False
                    return
            except Exception:
                time.sleep(0.25)
        raise AssertionError("server did not answer /api/state")
    finally:
        proc.terminate()
        proc.wait(timeout=5)
