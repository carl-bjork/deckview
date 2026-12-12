"""Deck state model and snapshot computation for the deckview dashboard.

Pure data layer: no networking here. The StagelinQ client (client.py) feeds
StateMap/BeatInfo values into DeckState objects; build_snapshot() turns them
into the JSON contract served on /api/state and pushed on /events.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

DECKS = (1, 2)

# Seconds without any BeatInfo frame after which a deck's beat stream is
# considered stale (used for the offline heuristics, not for display).
BEAT_STALE_AFTER = 3.0


@dataclass
class DeckState:
    deck: int
    title: str | None = None
    artist: str | None = None
    loaded: bool = False
    playing: bool = False
    sync: bool = False
    bpm: float | None = None  # raw track BPM from BeatInfo/StateMap
    pitch_pct: float | None = None  # pitch offset in % from StateMap SpeedState (0 = neutral)
    beat: float | None = None  # current beat counter from BeatInfo
    total_beats: float | None = None  # total beats of the loaded track
    track_length_s: float | None = None  # from StateMap TrackTrackLength
    last_beat_ts: float = 0.0  # monotonic timestamp of last BeatInfo frame
    # track identity for waveform lookup (raw StateMap strings)
    track_uri: str | None = None
    network_path: str | None = None
    track_name: str | None = None
    waveform: list | None = None  # downsampled [[low, mid, high], ...] or None

    def effective_bpm(self) -> float | None:
        """Tempo actually playing: raw BPM adjusted by the pitch offset."""
        if self.bpm is None:
            return None
        if self.pitch_pct:
            return self.bpm * (1.0 + self.pitch_pct / 100.0)
        return self.bpm

    def elapsed_s(self) -> float | None:
        bpm = self.effective_bpm()
        if self.beat is None or not bpm:
            return None
        return self.beat * 60.0 / bpm

    def total_s(self) -> float | None:
        bpm = self.effective_bpm()
        if self.total_beats and bpm:
            return self.total_beats * 60.0 / bpm
        return self.track_length_s

    def remaining_s(self) -> float | None:
        bpm = self.effective_bpm()
        if self.beat is None or not self.total_beats or not bpm:
            return None
        return max(0.0, self.total_beats - self.beat) * 60.0 / bpm

    def progress(self) -> float | None:
        if self.beat is None or not self.total_beats:
            return None
        return min(1.0, max(0.0, self.beat / self.total_beats))

    def state(self) -> str:
        """One of: playing / paused / empty."""
        if not self.loaded:
            return "empty"
        return "playing" if self.playing else "paused"


def _round(value, ndigits=3):
    return round(value, ndigits) if value is not None else None


def deck_to_dict(deck: DeckState) -> dict:
    return {
        "deck": deck.deck,
        "state": deck.state(),
        "loaded": deck.loaded,
        "playing": deck.playing,
        "sync": deck.sync,
        "title": deck.title,
        "artist": deck.artist,
        "bpm": _round(deck.bpm, 4),
        "effective_bpm": _round(deck.effective_bpm(), 4),
        "beat": deck.beat,
        "total_beats": deck.total_beats,
        "elapsed_s": _round(deck.elapsed_s()),
        "remaining_s": _round(deck.remaining_s()),
        "total_s": _round(deck.total_s()),
        "progress": _round(deck.progress(), 6),
        "waveform": deck.waveform,
    }


def build_snapshot(device: dict, decks: dict[int, DeckState], kind: str = "snapshot",
                   server_time: float | None = None) -> dict:
    """The JSON contract served by /api/state and pushed on /events."""
    return {
        "kind": kind,
        "server_time": server_time if server_time is not None else time.time(),
        # image version tag + build time (build-args in Docker); None locally
        "version": os.environ.get("DECKVIEW_VERSION"),
        "build_date": os.environ.get("DECKVIEW_BUILD_DATE"),
        "device": {
            "name": device.get("name"),
            "ip": device.get("ip"),
            "online": bool(device.get("online")),
        },
        "decks": [deck_to_dict(decks[n]) for n in DECKS],
    }
