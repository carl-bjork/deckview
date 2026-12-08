"""Unit tests for the snapshot math (app/model.py)."""
import pytest

from app.model import DECKS, DeckState, build_snapshot


def test_empty_deck():
    d = DeckState(deck=1)
    assert d.state() == "empty"
    assert d.effective_bpm() is None
    assert d.elapsed_s() is None
    assert d.remaining_s() is None
    assert d.total_s() is None
    assert d.progress() is None


def test_playing_deck_math():
    # 128 BPM, beat 64 -> elapsed 30s; 320 total beats -> total 150s, remaining 120s
    d = DeckState(deck=1, loaded=True, playing=True, bpm=128.0, beat=64.0, total_beats=320.0)
    assert d.state() == "playing"
    assert d.elapsed_s() == pytest.approx(30.0)
    assert d.total_s() == pytest.approx(150.0)
    assert d.remaining_s() == pytest.approx(120.0)
    assert d.progress() == pytest.approx(64.0 / 320.0)


def test_paused_deck():
    d = DeckState(deck=2, loaded=True, playing=False, bpm=124.0)
    assert d.state() == "paused"


def test_effective_bpm_applies_pitch():
    d = DeckState(deck=1, loaded=True, playing=True, bpm=128.0, pitch_pct=5.0, beat=64.0,
                  total_beats=320.0)
    assert d.effective_bpm() == pytest.approx(134.4)
    # elapsed uses the effective (pitch-adjusted) tempo
    assert d.elapsed_s() == pytest.approx(64.0 * 60.0 / 134.4)


def test_total_falls_back_to_track_length():
    d = DeckState(deck=1, loaded=True, playing=True, bpm=128.0, beat=10.0,
                  track_length_s=200.0)
    assert d.total_s() == pytest.approx(200.0)
    assert d.remaining_s() is None  # no total_beats -> no remaining


def test_snapshot_contract():
    decks = {n: DeckState(deck=n, loaded=True, playing=True, bpm=128.0, beat=32.0,
                          total_beats=320.0, title="Song", artist="Artist", sync=n == 1)
             for n in DECKS}
    device = {"name": "PRIME2", "ip": "10.0.0.2", "online": True}
    snap = build_snapshot(device, decks, kind="beat", server_time=1000.0)

    assert snap["kind"] == "beat"
    assert snap["server_time"] == 1000.0
    assert snap["device"] == {"name": "PRIME2", "ip": "10.0.0.2", "online": True}
    assert len(snap["decks"]) == 2
    d1 = snap["decks"][0]
    assert d1["deck"] == 1
    assert d1["state"] == "playing"
    assert d1["title"] == "Song"
    assert d1["artist"] == "Artist"
    assert d1["bpm"] == 128.0
    assert d1["effective_bpm"] == 128.0
    assert d1["elapsed_s"] == pytest.approx(15.0)
    assert d1["remaining_s"] == pytest.approx(135.0)
    assert d1["total_s"] == pytest.approx(150.0)
    assert d1["sync"] is True
    assert snap["decks"][1]["sync"] is False


def test_snapshot_offline_device():
    decks = {n: DeckState(deck=n) for n in DECKS}
    snap = build_snapshot({"name": None, "ip": None, "online": False}, decks)
    assert snap["device"]["online"] is False
    assert all(d["state"] == "empty" for d in snap["decks"])
