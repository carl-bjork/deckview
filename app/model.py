"""Deck state model and snapshot computation for the deckview dashboard.

Pure data layer: no networking here. The StagelinQ client (client.py) feeds
StateMap/BeatInfo values into DeckState objects; build_snapshot() turns them
into the JSON contract served on /api/state and pushed on /events.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

DECKS = (1, 2)

# Local fallback build stamp (process start, UTC) used when the Docker
# build-args are absent, so the footer shows a version in dev runs too.
LOCAL_BUILD_DATE = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# Countdown timer maximum: 23:59:59.
MAX_TIMER_S = 23 * 3600 + 59 * 60 + 59

@dataclass
class DeckState:
    deck: int
    title: str | None = None
    artist: str | None = None
    rating: int | None = None  # star rating normalized to 0-5; 5 = "Gitarr" badge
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
    waveform: list | None = None  # full-resolution [[low, mid, high], ...] or None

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
        "rating": deck.rating,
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


class CountdownTimer:
    """Server-authoritative countdown shared by all views (DJ view + the
    technician header chip). While running, `end_at` (server epoch seconds)
    is the source of truth, so every client computes the same remaining time
    from the `server_time` stamped on each snapshot — no per-client drift.
    While paused/idle, `remaining_s` holds the value. `set_s` is the
    configured duration (clamped to MAX_TIMER_S)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.set_s: int | None = None
        self.remaining_s: float = 0.0
        self.running: bool = False
        self.expired: bool = False
        self.end_at: float | None = None

    def _remaining_now(self, now: float) -> float:
        if self.running and self.end_at is not None:
            return max(0.0, self.end_at - now)
        return max(0.0, self.remaining_s)

    def set(self, seconds, now: float) -> None:
        """Configure the duration (clamped to 0..MAX_TIMER_S); stops the timer."""
        seconds = int(seconds)
        if seconds < 0:
            raise ValueError("seconds must be >= 0")
        with self._lock:
            self.set_s = min(seconds, MAX_TIMER_S)
            self.remaining_s = float(self.set_s)
            self.running = False
            self.expired = False
            self.end_at = None

    def start(self, now: float) -> None:
        """Start (or resume) from the remaining time; a fresh/restarted timer
        after expiry begins again from the full configured duration."""
        with self._lock:
            if self.set_s is None:
                raise ValueError("no duration set")
            remaining = self.remaining_s
            if self.expired or remaining <= 0:
                remaining = float(self.set_s)
            if remaining <= 0:
                self.running = False
                self.expired = True
                self.end_at = None
                return
            self.remaining_s = remaining
            self.running = True
            self.expired = False
            self.end_at = now + remaining

    def pause(self, now: float) -> None:
        with self._lock:
            if self.running and self.end_at is not None:
                self.remaining_s = max(0.0, self.end_at - now)
                if self.remaining_s <= 0:
                    self.expired = True
                self.running = False
                self.end_at = None

    def reset(self) -> None:
        """Stop and restore the configured duration."""
        with self._lock:
            self.running = False
            self.expired = False
            self.end_at = None
            self.remaining_s = float(self.set_s or 0)

    def to_dict(self, now: float) -> dict:
        with self._lock:
            remaining = self._remaining_now(now)
            expired = self.expired or (self.running and self.end_at is not None
                                        and now >= self.end_at)
            running = self.running and not expired
            return {
                "set_s": self.set_s,
                "remaining_s": _round(remaining),
                "running": running,
                "expired": expired,
                # authoritative end timestamp for smooth client-side
                # interpolation; only meaningful while running
                "end_at": self.end_at if running else None,
            }


def build_snapshot(device: dict, decks: dict[int, DeckState], kind: str = "snapshot",
                   server_time: float | None = None,
                   timer: CountdownTimer | None = None,
                   mixer: dict | None = None) -> dict:
    """The JSON contract served by /api/state and pushed on /events."""
    now = server_time if server_time is not None else time.time()
    return {
        "kind": kind,
        "server_time": now,
        # image version tag + build time (build-args in Docker); locally
        # fall back to a "dev" tag and the process start time
        "version": os.environ.get("DECKVIEW_VERSION") or "dev",
        "build_date": os.environ.get("DECKVIEW_BUILD_DATE") or LOCAL_BUILD_DATE,
        "device": {
            "name": device.get("name"),
            "ip": device.get("ip"),
            "online": bool(device.get("online")),
        },
        "decks": [deck_to_dict(decks[n]) for n in DECKS],
        # mixer fader positions (0.0-1.0) from /Mixer/* StateMap paths;
        # None until the device has reported them
        "mixer": {
            "ch1": _round((mixer or {}).get("ch1"), 4),
            "ch2": _round((mixer or {}).get("ch2"), 4),
            "crossfader": _round((mixer or {}).get("crossfader"), 4),
        },
        "timer": timer.to_dict(now) if timer is not None else None,
    }
