"""Unit tests for StateMap value handling (app/client.py).

Real Denon hardware sends string StateMap values as tagged JSON objects
({"string": ..., "type": 8}); the simulator sends plain values. Both must
end up as plain strings in the deck model.
"""
import os
import sys

from PyStageLinQ.DataClasses import StageLinQStateMapData

from app.client import DeckViewClient, _as_text

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

from sim_library import build_library_db


def _state(path, value):
    return StageLinQStateMapData(
        BlockLength=0,
        MagicFlag="smaa",
        MagicFlag2=b"\0\0\0\0",
        ParameterLength=0,
        ParameterName=path,
        ValueLength=0,
        ParameterValue=value,
    )


def test_as_text_plain_string():
    assert _as_text("Midnight Runner") == "Midnight Runner"


def test_as_text_tagged_value():
    assert _as_text({"string": "Astronaut (JulleMeck Remix).wav", "type": 8}) == (
        "Astronaut (JulleMeck Remix).wav"
    )


def test_as_text_none_and_empty():
    assert _as_text(None) is None
    assert _as_text({"string": "", "type": 8}) == ""


def test_statemap_tagged_title_and_artist():
    client = DeckViewClient()
    client._statemap_data(
        [
            _state("/Engine/Deck1/Track/SongName", {"string": "Astronaut.wav", "type": 8}),
            _state("/Engine/Deck1/Track/ArtistName", {"string": "JulleMeck", "type": 8}),
            _state("/Engine/Deck1/Track/SongLoaded", 1),
        ]
    )
    deck = client.decks[1]
    assert deck.title == "Astronaut.wav"
    assert deck.artist == "JulleMeck"
    assert deck.loaded is True


def test_statemap_tagged_bool_and_float():
    # real hardware: Play/SongLoaded/SyncMode -> {"state": bool, "type": 1},
    # Speed -> {"value": float, "type": 0}
    client = DeckViewClient()
    client._statemap_data(
        [
            _state("/Engine/Deck1/Play", {"state": True, "type": 1}),
            _state("/Engine/Deck1/Track/SongLoaded", {"state": True, "type": 1}),
            _state("/Engine/Deck1/SyncMode", {"state": True, "type": 1}),
            _state("/Engine/Deck1/SpeedState", {"value": 5.0, "type": 0}),
            _state("/Engine/Deck1/CurrentBPM", {"value": 128.0, "type": 0}),
        ]
    )
    deck = client.decks[1]
    assert deck.playing is True
    assert deck.loaded is True
    assert deck.sync is True
    assert deck.pitch_pct == 5.0
    assert deck.bpm == 128.0


def test_statemap_plain_values_still_work():
    client = DeckViewClient()
    client._statemap_data(
        [
            _state("/Engine/Deck2/Track/SongName", "Vinyl Days"),
            _state("/Engine/Deck2/Play", 1),
            _state("/Engine/Deck2/CurrentBPM", 124.0),
        ]
    )
    deck = client.decks[2]
    assert deck.title == "Vinyl Days"
    assert deck.playing is True
    assert deck.bpm == 124.0


def test_statemap_rating():
    client = DeckViewClient()
    # PRIME 2 hardware scale: 0-100, 5 stars = 100
    client._statemap_data([
        _state("/Engine/Deck1/Track/Rating", {"value": 100, "type": 0}),
    ])
    assert client.decks[1].rating == 5
    client._statemap_data([
        _state("/Engine/Deck1/Track/Rating", {"value": 60, "type": 0}),
    ])
    assert client.decks[1].rating == 3
    client._statemap_data([
        _state("/Engine/Deck1/Track/Rating", 0),
    ])
    assert client.decks[1].rating == 0


def test_statemap_rating_boundaries():
    # Pin the boundary behavior of the 0-100 -> 0-5 normalization:
    # raw <= 5 passes through untouched, above 5 it is raw // 20 capped at 5.
    client = DeckViewClient()
    cases = [
        (1, 1),    # passthrough range
        (5, 5),    # top of the passthrough range
        (19, 0),   # just below the first //20 bucket
        (20, 1),   # first bucket boundary
        (21, 1),
        (99, 4),   # just below 5 stars
        (100, 5),
        (120, 5),  # above 100 clamps to 5 stars
        (-5, -5),  # negatives pass through (hardware never sends these)
    ]
    for raw, expected in cases:
        client._statemap_data([
            _state("/Engine/Deck1/Track/Rating", {"value": raw, "type": 0}),
        ])
        assert client.decks[1].rating == expected, f"raw={raw}"


def test_waveform_reattaches_on_reload_without_identity_change():
    # Real hardware StateMap only pushes a parameter when its value changes:
    # ejecting and reloading the SAME track sends SongLoaded 0 -> 1 but no
    # TrackUri/TrackNetworkPath/TrackName update. The waveform must still come
    # back on the SongLoaded 1 (previously it stayed None until a manual
    # "reload waveforms").
    client = DeckViewClient()
    client.waveforms._index(build_library_db({1: [("Midnight Runner", "Neon Coast", 128.0, 496.0, 8)]}))
    net_path = "net://abc/SIM (Internal)/Engine Library/Music/Sim/Midnight Runner.wav"

    client._statemap_data(
        [
            _state("/Engine/Deck1/Track/SongLoaded", 1),
            _state("/Engine/Deck1/Track/TrackNetworkPath", net_path),
        ]
    )
    deck = client.decks[1]
    assert deck.waveform is not None and len(deck.waveform) == 1024

    client._statemap_data([_state("/Engine/Deck1/Track/SongLoaded", 0)])
    assert deck.waveform is None

    # same track loaded again: only SongLoaded changes, identity does not
    client._statemap_data([_state("/Engine/Deck1/Track/SongLoaded", 1)])
    assert deck.loaded is True
    assert deck.waveform is not None and len(deck.waveform) == 1024
