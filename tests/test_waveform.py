"""Unit tests for app/waveform.py: blob decode, path matching,
and library indexing/lookup. Pure data layer, no networking.

Run: .venv/bin/python -m pytest tests/test_waveform.py
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from app.waveform import (
    WaveformLibrary,
    decode_overview_waveform,
    library_path_from_network_path,
)
from sim_library import build_library_db, overview_blob

PLAYLISTS = {
    1: [("Midnight Runner", "Neon Coast", 128.0, 496.0, 8)],
    2: [("Vinyl Days", "Cassette Club", 124.0, 613.0, 7)],
}


def test_decode_overview_waveform_roundtrip():
    blob = overview_blob("Midnight Runner")
    cols = decode_overview_waveform(blob)
    assert len(cols) == 1024
    assert all(len(c) == 3 for c in cols)
    assert all(0 <= v <= 255 for c in cols for v in c)


def test_decode_drops_trailing_peak_bytes():
    """Real firmware appends a 3-byte per-band peak after the columns (the
    header's column count is 1024). The peak must not surface as a phantom
    non-zero last column — that rendered as sound at the end of quiet songs."""
    import struct
    import zlib

    cols = bytearray()
    for i in range(1024):
        cols += bytes((i % 256, (i * 2) % 256, 0 if i < 1023 else 7))
    peak = bytes((250, 251, 252))  # per-band peak, non-zero
    header = struct.pack(">6I", 0, 1024, 0, 1024, 0, 0)
    raw = header + bytes(cols) + peak
    blob = struct.pack(">I", len(raw)) + zlib.compress(raw)
    decoded = decode_overview_waveform(blob)
    assert len(decoded) == 1024
    assert decoded[-1] == (1023 % 256, (1023 * 2) % 256, 7)
    assert decoded[-1] != (250, 251, 252)


def test_decode_falls_back_to_length_without_header_count():
    """A blob whose header carries no usable column count (all zeros) is
    decoded by length, as before."""
    import struct
    import zlib

    body = bytes(range(256)) * 4  # 1024 bytes -> 341 columns, trailing 1 byte dropped
    raw = bytes(24) + body
    blob = struct.pack(">I", len(raw)) + zlib.compress(raw)
    decoded = decode_overview_waveform(blob)
    assert len(decoded) == 341


def test_decode_rejects_garbage():
    assert decode_overview_waveform(None) == []
    assert decode_overview_waveform(b"\x00") == []
    # valid length prefix but the payload is not a zlib stream
    assert decode_overview_waveform(b"\x00\x00\x00\x10" + b"not-zlib") == []


def test_library_path_from_network_path():
    assert library_path_from_network_path(
        "net://d8a2c192-7c32-4eb3-ac88-8bdfcf307466/MeckDeckSSD (Internal)/Engine Library/Music/A/B/track.wav"
    ) == "Music/A/B/track.wav"
    assert library_path_from_network_path(
        "/media/MeckDeckSSD/Engine Library/Music/A/track.wav"
    ) == "Music/A/track.wav"
    assert library_path_from_network_path("") is None
    assert library_path_from_network_path(None) is None
    assert library_path_from_network_path("some random string") is None


def test_library_index_and_lookup():
    lib = WaveformLibrary()
    assert lib.lookup(network_path="net://x/SIM (Internal)/Engine Library/Music/Sim/Midnight Runner.wav") is None
    assert lib._index(build_library_db(PLAYLISTS))
    assert lib.loaded
    wf = lib.lookup(
        network_path="net://abc/SIM (Internal)/Engine Library/Music/Sim/Vinyl Days.wav"
    )
    assert wf is not None and len(wf) == 1024
    # via /media TrackName form
    wf2 = lib.lookup(track_name="/media/SIM (Internal)/Engine Library/Music/Sim/Midnight Runner.wav")
    assert wf2 is not None and len(wf2) == 1024
    # different tracks -> different waveforms
    assert wf != wf2
    # unknown track -> None
    assert lib.lookup(network_path="net://abc/SIM (Internal)/Engine Library/Music/Sim/Nope.wav") is None


def test_library_rejects_invalid_db():
    lib = WaveformLibrary()
    assert not lib._index(b"not a sqlite db")
    assert not lib.loaded
