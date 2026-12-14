"""Unit tests for app/waveform.py: blob decode, downsampling, path matching,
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
    downsample,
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
    assert len(cols) == 1025
    assert all(len(c) == 3 for c in cols)
    assert all(0 <= v <= 255 for c in cols for v in c)


def test_decode_rejects_garbage():
    assert decode_overview_waveform(None) == []
    assert decode_overview_waveform(b"\x00") == []
    # valid length prefix but the payload is not a zlib stream
    assert decode_overview_waveform(b"\x00\x00\x00\x10" + b"not-zlib") == []


def test_downsample_max_pools():
    cols = [(i % 256, (i * 2) % 256, (i * 3) % 256) for i in range(1025)]
    out = downsample(cols, 240)
    assert len(out) == 240
    # first output column must dominate the first input chunk
    step = 1025 / 240
    chunk = cols[int(0 * step) : int(1 * step)]
    assert out[0] == [max(c[0] for c in chunk), max(c[1] for c in chunk), max(c[2] for c in chunk)]


def test_downsample_passthrough_when_small():
    cols = [(1, 2, 3), (4, 5, 6)]
    assert downsample(cols, 240) == [[1, 2, 3], [4, 5, 6]]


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
    assert wf is not None and len(wf) == 1025
    # via /media TrackName form
    wf2 = lib.lookup(track_name="/media/SIM (Internal)/Engine Library/Music/Sim/Midnight Runner.wav")
    assert wf2 is not None and len(wf2) == 1025
    # different tracks -> different waveforms
    assert wf != wf2
    # unknown track -> None
    assert lib.lookup(network_path="net://abc/SIM (Internal)/Engine Library/Music/Sim/Nope.wav") is None


def test_library_rejects_invalid_db():
    lib = WaveformLibrary()
    assert not lib._index(b"not a sqlite db")
    assert not lib.loaded
