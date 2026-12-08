"""Unit tests for StateMap value handling (app/client.py).

Real Denon hardware sends string StateMap values as tagged JSON objects
({"string": ..., "type": 8}); the simulator sends plain values. Both must
end up as plain strings in the deck model.
"""
from PyStageLinQ.DataClasses import StageLinQStateMapData

from app.client import DeckViewClient, _as_text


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
