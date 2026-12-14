"""StagelinQ client wiring for deckview.

Standalone: consumes only the fixed PyStageLinQ library, no code shared with
the prototype CLI monitor. Autodetects the PRIME 2 via UDP broadcast discovery
(no configured IP), subscribes to StateMap and BeatInfo, and maintains the
deck model. Every BeatInfo frame and StateMap change triggers on_update with
a fresh snapshot dict (beat-driven push; the 1 Hz heartbeat lives in
server.py).
"""
from __future__ import annotations

import asyncio
import logging
import time

from PyStageLinQ.PyStageLinQ import PyStageLinQ
from PyStageLinQ.DataClasses import StageLinQStateMapData

from .model import DECKS, DeckState, build_snapshot
from .waveform import WaveformLibrary

logger = logging.getLogger("deckview")

# StateMap paths subscribed per deck (technician-facing subset, plus the
# track identity paths used to look up waveforms in the library database).
STATEMAP_PATHS = [
    "/Engine/Deck{n}/CurrentBPM",
    "/Engine/Deck{n}/Play",
    "/Engine/Deck{n}/SpeedState",
    "/Engine/Deck{n}/SyncMode",
    "/Engine/Deck{n}/Track/SongLoaded",
    "/Engine/Deck{n}/Track/SongName",
    "/Engine/Deck{n}/Track/ArtistName",
    "/Engine/Deck{n}/Track/Rating",
    "/Engine/Deck{n}/Track/TrackLength",
    "/Engine/Deck{n}/Track/TrackUri",
    "/Engine/Deck{n}/Track/TrackNetworkPath",
    "/Engine/Deck{n}/Track/TrackName",
]


def _deck_number(path: str) -> int | None:
    for n in DECKS:
        if f"/Deck{n}/" in path:
            return n
    return None


def _unwrap(value):
    """Unwrap StageLinQ tagged values sent by real Denon hardware:
    {"value": x, "type": 0} (numeric), {"state": x, "type": 1} (bool),
    {"string": x, "type": 8} (text). The simulator sends plain scalars.
    """
    if isinstance(value, dict):
        for key in ("value", "state", "string"):
            if key in value:
                return value[key]
        return None
    return value


def _as_float(value) -> float | None:
    try:
        return float(_unwrap(value))
    except (TypeError, ValueError):
        return None


def _as_int(value) -> int | None:
    try:
        return int(float(_unwrap(value)))
    except (TypeError, ValueError):
        return None


def _as_text(value) -> str | None:
    inner = _unwrap(value)
    return None if inner is None else str(inner)


class DeckViewClient:
    def __init__(self, name: str = "deckview", on_update=None, bind_device: str | None = None):
        self.decks = {n: DeckState(deck=n) for n in DECKS}
        self.device = {"name": None, "ip": None, "online": False}
        self.waveforms = WaveformLibrary()
        self.on_update = on_update
        self.loop: asyncio.AbstractEventLoop | None = None
        self._ft_service = None  # FileTransfer ServiceHandle, for waveform reloads
        self._waveform_lock = asyncio.Lock()
        self._wf_task: asyncio.Task | None = None  # in-flight library download
        self.pylq = PyStageLinQ(
            new_device_found_callback=self._device_found,
            name=name,
            device_lost_callback=self._device_lost,
            bind_device=bind_device,
        )

    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.pylq.start()

    def stop(self) -> None:
        if self._wf_task is not None and not self._wf_task.done():
            self._wf_task.cancel()
        self.pylq.stop()

    def snapshot(self, kind: str = "snapshot") -> dict:
        return build_snapshot(self.device, self.decks, kind=kind)

    def _broadcast(self, kind: str) -> None:
        if self.on_update is not None:
            self.on_update(self.snapshot(kind=kind))

    # ------------------------------------------------------------ callbacks

    def _device_found(self, ip, discovery_frame, service_list) -> None:
        self.device = {
            "name": discovery_frame.device_name,
            "ip": ip,
            "online": True,
        }
        logger.info("Device found: %s @ %s", discovery_frame.device_name, ip)

        service_list = service_list or []
        state_map = next((s for s in service_list if s.service == "StateMap"), None)
        beat_info = next((s for s in service_list if s.service == "BeatInfo"), None)
        file_transfer = next((s for s in service_list if s.service == "FileTransfer"), None)

        if state_map is not None:
            sub_list = {p.format(n=n): p.format(n=n) for n in DECKS for p in STATEMAP_PATHS}
            self.pylq.subscribe_to_statemap(state_map, sub_list, self._statemap_data)
            logger.info("Subscribed to StateMap (%d parameters)", len(sub_list))
        else:
            logger.warning("Device offers no StateMap service")

        if beat_info is not None:
            self.pylq.subscribe_to_beatinfo(beat_info, self._beatinfo_data)
            logger.info("Subscribed to BeatInfo")
        else:
            logger.warning("Device offers no BeatInfo service")

        if file_transfer is not None:
            self._ft_service = file_transfer
            ft = self.pylq.subscribe_to_filetransfer(file_transfer)
            if ft is not None:
                self._wf_task = asyncio.create_task(self._load_waveforms(ft))
                logger.info("Subscribed to FileTransfer (waveform library)")
        else:
            logger.warning("Device offers no FileTransfer service (no waveforms)")

        self._broadcast("device_online")

    async def _load_waveforms(self, ft) -> bool:
        """Download the player's library database once per connection and
        attach waveforms to any already-loaded decks. The FileTransfer
        connection is closed afterwards: on real hardware the player stops
        pushing StateMap updates while a FileTransfer connection is open."""
        try:
            await asyncio.sleep(1.0)  # let the FileTransfer subscribe connect
            ok = await self.waveforms.load(ft)
            if ok:
                for n, deck in self.decks.items():
                    self._attach_waveform(deck)
                self._broadcast("waveforms")
            return ok
        except Exception as e:
            logger.warning("Waveform library load failed: %s", e)
            return False
        finally:
            ft.close()

    async def reload_waveforms(self) -> bool:
        """Re-extract the waveform library: open a fresh FileTransfer
        connection, re-download m.db and re-attach waveforms to all decks.
        Runs on the client's event loop (scheduled from the HTTP thread)."""
        if not self.device.get("online") or self._ft_service is None:
            raise RuntimeError("device offline or no FileTransfer service")
        if self._waveform_lock.locked():
            raise RuntimeError("waveform reload already in progress")
        async with self._waveform_lock:
            ft = self.pylq.subscribe_to_filetransfer(self._ft_service)
            if ft is None:
                raise RuntimeError("could not subscribe to FileTransfer")
            logger.info("Re-extracting waveform library on request")
            return await self._load_waveforms(ft)

    def _attach_waveform(self, deck: DeckState) -> None:
        deck.waveform = self.waveforms.lookup(
            track_uri=deck.track_uri,
            network_path=deck.network_path,
            track_name=deck.track_name,
        )

    def _device_lost(self, ip: str) -> None:
        if self.device.get("ip") == ip or self.device.get("online"):
            self.device["online"] = False
            self._ft_service = None
            logger.info("Device lost: %s", ip)
            self._broadcast("device_offline")

    def _statemap_data(self, states) -> None:
        changed = False
        for state in states:
            if not isinstance(state, StageLinQStateMapData):
                continue
            deck_no = _deck_number(state.ParameterName or "")
            if deck_no is None:
                continue
            deck = self.decks[deck_no]
            name = state.ParameterName
            value = state.ParameterValue
            changed = True
            if name.endswith("/Play"):
                deck.playing = bool(_as_int(value))
            elif name.endswith("/SpeedState"):
                # pitch offset in percent (e.g. 5.41 = +5.41%); CurrentBPM is
                # the raw track BPM, so effective tempo = bpm * (1 + pct/100)
                deck.pitch_pct = _as_float(value)
            elif name.endswith("/SyncMode"):
                deck.sync = bool(_as_int(value))
            elif name.endswith("/SongLoaded"):
                deck.loaded = bool(_as_int(value))
                if not deck.loaded:
                    deck.waveform = None
                else:
                    # Re-attach on every load: StateMap only pushes the track
                    # identity paths when they *change*, so reloading the same
                    # track sends SongLoaded but no identity update.
                    self._attach_waveform(deck)
            elif name.endswith("/SongName"):
                # display title; TrackName on real hardware is a file path
                deck.title = _as_text(value)
                deck.loaded = deck.loaded or bool(deck.title)
            elif name.endswith("/ArtistName"):
                deck.artist = _as_text(value)
            elif name.endswith("/Track/Rating"):
                # PRIME 2 reports the star rating on a 0-100 scale
                # (5 stars = 100, verified against live hardware); normalize
                # to 0-5 stars. 5 stars marks the track as "Gitarr".
                raw = _as_int(value)
                if raw is None:
                    deck.rating = None
                elif raw <= 5:
                    deck.rating = raw
                else:
                    deck.rating = min(5, raw // 20)
            elif name.endswith("/Track/TrackUri"):
                deck.track_uri = _as_text(value) or None
                self._attach_waveform(deck)
            elif name.endswith("/Track/TrackNetworkPath"):
                deck.network_path = _as_text(value) or None
                self._attach_waveform(deck)
            elif name.endswith("/Track/TrackName"):
                deck.track_name = _as_text(value) or None
                self._attach_waveform(deck)
            elif name.endswith("/TrackLength"):
                deck.track_length_s = _as_float(value)
            elif name.endswith("/CurrentBPM") and not name.endswith("/Track/CurrentBPM"):
                # deck-level CurrentBPM is already pitch-adjusted; the
                # /Track/CurrentBPM variant is the raw track BPM (pitch is
                # applied separately via Speed), so don't double-count it.
                bpm = _as_float(value)
                if bpm:
                    deck.bpm = bpm
        if changed:
            self._broadcast("statemap")

    def _beatinfo_data(self, info) -> None:
        now = time.monotonic()
        for n, deck_beat in ((1, info.deck1), (2, info.deck2)):
            if deck_beat is None:
                continue
            deck = self.decks[n]
            if deck_beat.currentBPM:
                deck.bpm = deck_beat.currentBPM
            deck.beat = deck_beat.currentBeat
            deck.total_beats = deck_beat.trackTotalBeats
            deck.loaded = deck.loaded or deck.beat is not None
            deck.last_beat_ts = now
        self._broadcast("beat")
