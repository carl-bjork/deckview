#!/usr/bin/env python3
"""
stagelinq_sim.py - Test simulator acting as a Denon DJ PRIME 2 StagelinQ device.

Emulates a 2-deck standalone player:
  - broadcasts StagelinQ discovery frames on UDP port 51337
  - offers a "main" service (service request) on TCP
  - offers StateMap, BeatInfo and FileTransfer services on TCP
    (FileTransfer serves a synthetic library m.db with waveforms)

Used to validate prime2_monitor.py end-to-end (multiple decks, pause,
disappear/reappear) without hardware.

Scenario (seconds of runtime, overridable):
  t=0    deck 1 starts playing "Sim Track A" @ 128.00 BPM
  t=0    deck 2 paused with "Sim Track B" @ 124.00 BPM loaded
  t=20   deck 2 starts playing
  t=40   deck 2 pauses
  t=60   deck 2 resumes
  t=DISAPPEAR_AT (default 90):  stop broadcasting + close all TCP connections
  t=REAPPEAR_AT (default 110): come back online
"""

import argparse
import asyncio
import sqlite3
import struct
import time
import zlib

from PyStageLinQ.DataClasses import (
    StageLinQDiscoveryData,
    StageLinQServiceAnnouncementData,
    StageLinQReferenceData,
)
from PyStageLinQ.MessageClasses import (
    StageLinQDiscovery,
    StageLinQServiceAnnouncement,
    StageLinQReference,
    ConnectionTypes,
    StageLinQMessage,
)
from PyStageLinQ.Token import StageLinQToken

from sim_library import build_library_db

DISCOVERY_PORT = 51337


# Fictional but plausible-looking library:
# (title, artist, bpm, total_beats, key_index 0-23 -> Camelot 1A..12B)
PLAYLISTS = {
    1: [
        ("Midnight Runner", "Neon Coast", 128.0, 496.0, 8),
        ("Solar Flare", "Kaya Blue", 125.5, 520.0, 11),
        ("Concrete Jungle", "MC Vertex", 122.0, 480.0, 5),
        ("Golden Hour", "The Paper Suns", 118.0, 448.0, 9),
        ("Afterglow", "Luna Waves", 120.0, 512.0, 2),
        ("Turbo", "DJ Anvil", 130.0, 500.0, 10),
    ],
    2: [
        ("Vinyl Days", "Cassette Club", 124.0, 613.0, 7),
        ("Low End Theory", "Bassline Kid", 140.0, 560.0, 1),
        ("Slow Burn", "Ember & Oak", 110.0, 440.0, 4),
        ("Neon Nights", "Chrome Hearts", 126.0, 504.0, 0),
        ("Static Bloom", "The Modulators", 123.0, 492.0, 6),
        ("Last Train Home", "Harbor Lights", 116.0, 464.0, 3),
    ],
}


# Star ratings as the real PRIME 2 reports them on StateMap: 0-100 scale
# (5 stars = 100); unrated tracks report 0.
RATINGS = {
    "Midnight Runner": 100,
    "Vinyl Days": 100,
    "Slow Burn": 60,
}


class Deck:
    def __init__(self, n, title, artist, bpm, total_beats, key):
        self.n = n
        self.title = title
        self.artist = artist
        self.rating = RATINGS.get(title, 0)
        self.bpm = bpm
        self.total_beats = total_beats
        self.key = key
        self.track_index = 0
        self.playing = False
        self.beat_pos = 0.0
        self.song_loaded = True
        self.speed = 1.0          # pitch fader multiplier (1.0 = neutral)
        self.sync = 0             # SyncMode
        self.loop_enabled = 0
        self.loop_size = 4.0      # beats
        self.loop_in = 0.0
        self.loop_out = 0.0
        self.cue = 0.0

    def elapsed(self):
        return self.beat_pos * 60.0 / self.bpm if self.bpm else 0.0

    def network_path(self, source="SIM (Internal)"):
        return (
            f"net://simtoken/{source}/Engine Library/Music/Sim/{self.title}.wav"
        )


class SimDevice:
    def __init__(self, args):
        self.args = args
        self.token = StageLinQToken()
        self.token.generate_token()
        self.decks = {
            n: Deck(n, *PLAYLISTS[n][0]) for n in (1, 2)
        }
        self.online = True
        # mixer fader positions (0.0-1.0): both channel faders up, crossfader center
        self.ch1_fader = 1.0
        self.ch2_fader = 1.0
        self.crossfader = 0.5
        # mute = stop UDP discovery announcements but keep TCP open, to
        # simulate a cable pull (half-open TCP, no announcements)
        self.muted = False
        self.statemap_writers = []
        self.beatinfo_writers = []
        self.main_writers = []
        self.library_db = build_library_db(PLAYLISTS)
        self.ft_source = "SIM (Internal)"
        self.ft_db_path = f"/{self.ft_source}/Engine Library/Database2/m.db"

    # ------------------------------------------------------------ discovery

    def discovery_frame(self):
        return StageLinQDiscovery().encode_frame(
            StageLinQDiscoveryData(
                Token=self.token,
                DeviceName=self.args.name,
                ConnectionType=ConnectionTypes.HOWDY,
                SwName="P2-Sim",
                SwVersion="2.4.0-sim",
                ReqServicePort=self.args.service_port,
            )
        )

    async def announce_loop(self):
        import socket as _socket

        sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol,
            sock=sock,
        )
        target = (self.args.announce_to, DISCOVERY_PORT)
        while True:
            if self.online and not self.muted:
                try:
                    transport.sendto(self.discovery_frame(), target)
                except OSError as e:
                    print(f"[sim] broadcast failed: {e}", flush=True)
            await asyncio.sleep(1.0)

    # ------------------------------------------------------------ main svc

    async def handle_main(self, reader, writer):
        peer = writer.get_extra_info("peername")
        print(f"[sim] main connection from {peer}", flush=True)
        self.main_writers.append(writer)
        own_token = StageLinQToken()
        own_token.generate_token()
        self.last_ref = time.monotonic()
        try:
            # keepalive references on a timer, like real Prime hardware
            ref_task = asyncio.create_task(self._reference_loop(writer))
            while True:
                hdr = await reader.readexactly(4)
                msg_id = int.from_bytes(hdr, "big")
                if msg_id == 2:  # request services
                    await reader.readexactly(16)
                    for service, port in (
                        ("StateMap", self.args.statemap_port),
                        ("BeatInfo", self.args.beatinfo_port),
                        ("FileTransfer", self.args.filetransfer_port),
                    ):
                        frame = StageLinQServiceAnnouncement().encode_frame(
                            StageLinQServiceAnnouncementData(
                                Token=self.token, Service=service, Port=port
                            )
                        )
                        writer.write(frame)
                    await writer.drain()
                elif msg_id == 1:  # reference keepalive: record, do not echo
                    await reader.readexactly(16 + 16 + 8)
                    self.last_ref = time.monotonic()
                elif msg_id == 0:  # service announcement from client, ignore
                    await reader.readexactly(16)
                    name = await self._read_string(reader)
                    await reader.readexactly(2)
                else:
                    print(f"[sim] unknown main frame id {msg_id}", flush=True)
                    break
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            ref_task.cancel()
            print(f"[sim] main connection closed {peer}", flush=True)
            if writer in self.main_writers:
                self.main_writers.remove(writer)
            writer.close()

    async def _reference_loop(self, writer):
        """Send a reference keepalive every 0.5s (real devices do not echo
        received references; doing so amplifies into a packet storm with
        PyStageLinQ's echo-on-receive behavior)."""
        ref_frame = StageLinQReference().encode_frame(
            StageLinQReferenceData(
                OwnToken=self.token,
                DeviceToken=StageLinQToken(),
                Reference=0,
            )
        )
        while True:
            await asyncio.sleep(0.5)
            try:
                writer.write(ref_frame)
                await writer.drain()
            except (ConnectionResetError, BrokenPipeError):
                return

    @staticmethod
    async def _read_string(reader):
        len_buf = await reader.readexactly(4)
        n = int.from_bytes(len_buf, "big")
        data = await reader.readexactly(n)
        return data.decode("utf-16-be")

    # ------------------------------------------------------------ statemap

    @staticmethod
    def state_block(path: str, value) -> bytes:
        """Encode one StateMap block (device -> client). Value is JSON-encoded
        (strings quoted, numbers plain)."""
        if isinstance(value, str):
            value_json = f'"{value}"'
        elif isinstance(value, float):
            value_json = f"{value:.2f}"
        else:
            value_json = str(value)
        path_bytes = path.encode("utf-16-be")
        value_bytes = value_json.encode("utf-16-be")
        body = b"smaa"
        body += bytes.fromhex("000007D2")
        body += len(path_bytes).to_bytes(4, "big")
        body += path_bytes
        body += len(value_bytes).to_bytes(4, "big")
        body += value_bytes
        return len(body).to_bytes(4, "big") + body

    def current_states(self):
        out = []
        for n, d in self.decks.items():
            out += [
                (f"/Engine/Deck{n}/Play", 1 if d.playing else 0),
                (f"/Engine/Deck{n}/PlayState", 1 if d.playing else 0),
                # hardware-faithful: CurrentBPM is the raw track BPM; the
                # pitch offset is reported separately via SpeedState (%)
                (f"/Engine/Deck{n}/CurrentBPM", float(d.bpm)),
                (f"/Engine/Deck{n}/SpeedState", float((d.speed - 1.0) * 100.0)),
                (f"/Engine/Deck{n}/Speed", float(0.5 + (d.speed - 1.0) * 0.5 / 0.08)),
                (f"/Engine/Deck{n}/SyncMode", int(d.sync)),
                (f"/Engine/Deck{n}/Track/SongLoaded", 1 if d.song_loaded else 0),
                (f"/Engine/Deck{n}/Track/SongName", d.title),
                (f"/Engine/Deck{n}/Track/ArtistName", d.artist),
                (f"/Engine/Deck{n}/Track/Rating", d.rating),
                (f"/Engine/Deck{n}/Track/TrackName", f"/media/{self.ft_source}/Engine Library/Music/Sim/{d.title}.wav"),
                (f"/Engine/Deck{n}/Track/TrackNetworkPath", d.network_path(self.ft_source)),
                (f"/Engine/Deck{n}/Track/TrackUri", ""),
                (f"/Engine/Deck{n}/Track/TrackLength", d.total_beats * 60.0 / d.bpm),
                (f"/Engine/Deck{n}/Track/CurrentBPM", float(d.bpm)),
                (f"/Engine/Deck{n}/Track/CurrentKeyIndex", int(d.key)),
                (f"/Engine/Deck{n}/Track/KeyLock", 0),
                (f"/Engine/Deck{n}/Track/LoopEnableState", int(d.loop_enabled)),
                (f"/Engine/Deck{n}/Track/CurrentLoopSizeInBeats", float(d.loop_size)),
                (f"/Engine/Deck{n}/Track/CurrentLoopInPosition", float(d.loop_in)),
                (f"/Engine/Deck{n}/Track/CurrentLoopOutPosition", float(d.loop_out)),
                (f"/Engine/Deck{n}/Track/SampleRate", 44100),
                (f"/Engine/Deck{n}/Track/CuePosition", float(d.cue)),
            ]
        out.append(("/Engine/DeckCount", 2))
        out += [
            ("/Mixer/CH1faderPosition", float(self.ch1_fader)),
            ("/Mixer/CH2faderPosition", float(self.ch2_fader)),
            ("/Mixer/CrossfaderPosition", float(self.crossfader)),
        ]
        return out

    async def broadcast_states(self, states):
        for w in list(self.statemap_writers):
            try:
                for path, value in states:
                    w.write(self.state_block(path, value))
                await w.drain()
            except (ConnectionResetError, BrokenPipeError):
                if w in self.statemap_writers:
                    self.statemap_writers.remove(w)

    async def handle_statemap(self, reader, writer):
        peer = writer.get_extra_info("peername")
        print(f"[sim] StateMap connection from {peer}", flush=True)
        self.statemap_writers.append(writer)
        try:
            # client sends its own ServiceAnnouncement frame first
            await reader.readexactly(4)  # id 0
            await reader.readexactly(16)  # token
            await self._read_string(reader)  # "StateMap"
            await reader.readexactly(2)  # client port

            # then one subscription block per subscribed path; the client
            # keeps the connection open (it wants the data stream), so end
            # the list on a short timeout, not only on disconnect
            subscribed = set()
            while True:
                try:
                    len_buf = await asyncio.wait_for(reader.readexactly(4), timeout=0.5)
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    break
                body_len = int.from_bytes(len_buf, "big")
                body = await reader.readexactly(body_len)
                if body[0:4] != b"smaa":
                    continue
                path_len = int.from_bytes(body[8:12], "big")
                path = body[12 : 12 + path_len].decode("utf-16-be")
                subscribed.add(path)
                if len(body) < 12 + path_len + 4:
                    break

            print(f"[sim] StateMap: {len(subscribed)} subscriptions", flush=True)

            # send initial values for subscribed paths
            initial = [
                (p, v) for p, v in self.current_states() if p in subscribed
            ]
            for path, value in initial:
                writer.write(self.state_block(path, value))
            await writer.drain()

            while True:
                await asyncio.sleep(3600)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            print(f"[sim] StateMap connection closed {peer}", flush=True)
            if writer in self.statemap_writers:
                self.statemap_writers.remove(writer)

    # ------------------------------------------------------------ beatinfo

    def beat_frame(self):
        buf = bytearray(80)
        struct.pack_into(">I", buf, 0, 2)  # deck count / header
        struct.pack_into(">Q", buf, 4, int((time.monotonic() - self.t0) * 1e6))
        d1, d2 = self.decks[1], self.decks[2]
        struct.pack_into(">d", buf, 16, d1.beat_pos)
        struct.pack_into(">d", buf, 24, d1.total_beats)
        struct.pack_into(">d", buf, 32, float(d1.bpm))
        struct.pack_into(">d", buf, 40, d2.beat_pos)
        struct.pack_into(">d", buf, 48, d2.total_beats)
        struct.pack_into(">d", buf, 56, float(d2.bpm))
        struct.pack_into(">Q", buf, 64, int(d1.elapsed() * 1e6))
        struct.pack_into(">Q", buf, 72, int(d2.elapsed() * 1e6))
        return len(buf).to_bytes(4, "big") + bytes(buf)

    async def handle_beatinfo(self, reader, writer):
        peer = writer.get_extra_info("peername")
        print(f"[sim] BeatInfo connection from {peer}", flush=True)
        self.beatinfo_writers.append(writer)
        try:
            await reader.readexactly(4)  # id 0
            await reader.readexactly(16)  # token
            await self._read_string(reader)  # "BeatInfo"
            await reader.readexactly(2)  # client port
            start = await reader.readexactly(8)  # start flag
            print(f"[sim] BeatInfo start flag: {start.hex()}", flush=True)
            while True:
                await asyncio.sleep(0.05)
                if not self.beatinfo_writers:
                    break
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            print(f"[sim] BeatInfo connection closed {peer}", flush=True)
            if writer in self.beatinfo_writers:
                self.beatinfo_writers.remove(writer)

    async def beatinfo_stream(self):
        last_beat_emit = 0.0
        last_heartbeat = 0.0
        while True:
            await asyncio.sleep(0.005)
            if not self.online or not self.beatinfo_writers:
                last_beat_emit = time.monotonic()
                continue
            now = time.monotonic()
            playing = [d for d in self.decks.values() if d.playing]
            if playing:
                fastest = min(60.0 / d.bpm for d in playing)
                if now - last_beat_emit >= fastest:
                    last_beat_emit = now
                    self._send_beat_frames()
            elif now - last_heartbeat >= 1.0:
                last_heartbeat = now
                self._send_beat_frames()

    def _send_beat_frames(self):
        frame = self.beat_frame()
        for w in list(self.beatinfo_writers):
            try:
                w.write(frame)
            except (ConnectionResetError, BrokenPipeError):
                if w in self.beatinfo_writers:
                    self.beatinfo_writers.remove(w)

    # -------------------------------------------------------- filetransfer

    @staticmethod
    def _ft_frame(code, msgid, body=b""):
        payload = b"fltx" + struct.pack(">II", code, msgid) + body
        return struct.pack(">I", len(payload)) + payload

    async def handle_filetransfer(self, reader, writer):
        """Minimal FileTransfer service: serves the synthetic library m.db."""
        peer = writer.get_extra_info("peername")
        print(f"[sim] FileTransfer connection from {peer}", flush=True)
        try:
            await reader.readexactly(4)  # id 0
            await reader.readexactly(16)  # token
            await self._read_string(reader)  # "FileTransfer"
            await reader.readexactly(2)  # client port
            # greeting: Unknown0 + timecode heartbeat, like real hardware
            writer.write(self._ft_frame(0, 8, b"\x00\x00\x00\x02\x00\x31"))
            writer.write(self._ft_frame(0x1A, 0x7D2, struct.pack(">I", 0)))
            txid = 0
            pending = b""
            while True:
                len_buf = await reader.readexactly(4)
                payload = await reader.readexactly(int.from_bytes(len_buf, "big"))
                if payload[:4] != b"fltx":
                    continue
                _code, cmd = struct.unpack(">II", payload[4:12])
                body = payload[12:]
                if cmd == 0x7D2:  # sources
                    names = [self.ft_source]
                    resp = struct.pack(">I", len(names))
                    for nme in names:
                        b = nme.encode("utf-16-be")
                        resp += struct.pack(">I", len(b)) + b
                    resp += b"\x01\x01\x01"
                    writer.write(self._ft_frame(0, 3, resp))
                elif cmd == 0x7D1:  # stat
                    n = struct.unpack(">I", body[:4])[0]
                    path = body[4 : 4 + n].decode("utf-16-be")
                    size = len(self.library_db) if path == self.ft_db_path else 0
                    resp = bytearray(53)
                    struct.pack_into(">I", resp, 49, size)
                    writer.write(self._ft_frame(0, 1, bytes(resp)))
                elif cmd == 0x7D4:  # transfer id
                    n = struct.unpack(">I", body[:4])[0]
                    path = body[4 : 4 + n].decode("utf-16-be")
                    pending = self.library_db if path == self.ft_db_path else b""
                    txid += 1
                    writer.write(self._ft_frame(0, 4, struct.pack(">III", 0, len(pending), txid)))
                elif cmd == 0x7D5:  # chunk range
                    _z, _txid, _z2, start, _z3, end = struct.unpack(">IIIIII", body)
                    chunk_size = 4096
                    for i in range(start, end + 1):
                        off = i * chunk_size
                        chunk = pending[off : off + chunk_size]
                        if not chunk:
                            break
                        writer.write(self._ft_frame(0, 5, struct.pack(">III", 0, off, len(chunk)) + chunk))
                    writer.write(self._ft_frame(0, 2))
                elif cmd == 0x7D6:  # complete
                    pass
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            print(f"[sim] FileTransfer connection closed {peer}", flush=True)
            writer.close()

    # ------------------------------------------------------------ scenario

    def load_track(self, deck_no):
        """Load the next playlist entry on a deck (like a DJ swapping tracks)."""
        d = self.decks[deck_no]
        pl = PLAYLISTS[deck_no]
        d.track_index = (d.track_index + 1) % len(pl)
        title, artist, bpm, total, key = pl[d.track_index]
        d.title, d.artist, d.rating = title, artist, RATINGS.get(title, 0)
        d.bpm, d.total_beats, d.key = bpm, total, key
        d.beat_pos = 0.0
        print(
            f'[sim] deck {deck_no} loaded "{title}" - {artist} ({bpm} BPM)',
            flush=True,
        )

    async def track_change(self, deck_no):
        """Realistic track switch: pause the deck, swap the track, resume."""
        d = self.decks[deck_no]
        was_playing = d.playing
        if was_playing:
            d.playing = False
            await self.broadcast_states(self.current_states())
            print(f"[sim] deck {deck_no} PAUSE (track switch)", flush=True)
            await asyncio.sleep(1.0)
        self.load_track(deck_no)
        if was_playing:
            d.playing = True
            print(f"[sim] deck {deck_no} PLAY (new track)", flush=True)
        await self.broadcast_states(self.current_states())

    async def playback_engine(self):
        """Advance deck beat positions and drive the scripted scenario."""
        prev = time.monotonic()
        events = self.build_scenario()
        t_sim = 0.0
        announced = set()
        next_change = self.args.track_change_every
        rot_deck = 1
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            dt = now - prev
            prev = now
            t_sim += dt

            for d in self.decks.values():
                if d.playing:
                    new_pos = d.beat_pos + d.bpm * d.speed / 60.0 * dt
                    if new_pos >= d.total_beats and self.args.loop:
                        new_pos -= d.total_beats  # loop track
                    d.beat_pos = min(new_pos, d.total_beats)

            if self.args.track_change_every > 0 and t_sim >= next_change:
                next_change += self.args.track_change_every
                await self.track_change(rot_deck)
                rot_deck = 2 if rot_deck == 1 else 1
                print(f"[sim] t={t_sim:.1f}s track change on deck", flush=True)

            for t_event, action in events:
                if t_sim >= t_event and t_event not in announced:
                    announced.add(t_event)
                    action()
                    # push changed state to StateMap subscribers
                    await self.broadcast_states(self.current_states())
                    print(f"[sim] t={t_sim:.1f}s scenario event at {t_event}s", flush=True)

            await asyncio.sleep(0)

    def build_scenario(self):
        a = self.args

        def play(deck_no, state):
            def _f():
                d = self.decks[deck_no]
                d.playing = state
                print(
                    f"[sim] deck {deck_no} {'PLAY' if state else 'PAUSE'}", flush=True
                )
            return _f

        def set_sync(deck_no, on):
            def _f():
                self.decks[deck_no].sync = 1 if on else 0
                print(f"[sim] deck {deck_no} SYNC {'ON' if on else 'OFF'}", flush=True)
            return _f

        def set_loop(deck_no, on):
            def _f():
                d = self.decks[deck_no]
                d.loop_enabled = 1 if on else 0
                if on:
                    d.loop_size = 4.0
                    d.loop_in = float(int(d.beat_pos))
                    d.loop_out = d.loop_in + d.loop_size
                print(f"[sim] deck {deck_no} LOOP {'ON (4 beats)' if on else 'OFF'}", flush=True)
            return _f

        def set_speed(deck_no, speed):
            def _f():
                self.decks[deck_no].speed = speed
                print(f"[sim] deck {deck_no} pitch {speed:.2f}", flush=True)
            return _f

        def set_ch1_fader(pos):
            def _f():
                self.ch1_fader = pos
                print(f"[sim] CH1 fader -> {pos:.2f}", flush=True)
            return _f

        def set_crossfader(pos):
            def _f():
                self.crossfader = pos
                print(f"[sim] crossfader -> {pos:.2f}", flush=True)
            return _f

        events = [
            (0.5, play(1, True)),
            (a.deck2_play_at, play(2, True)),
            (a.deck2_pause_at, play(2, False)),
            (a.deck2_resume_at, play(2, True)),
            (a.sync_on_at, set_sync(2, True)),
            (a.sync_off_at, set_sync(2, False)),
            (a.loop_on_at, set_loop(1, True)),
            (a.pitch_at, set_speed(1, a.pitch)),
            (a.pitch_off_at, set_speed(1, 1.0)),
            (a.ch1_fader_at, set_ch1_fader(a.ch1_fader)),
            (a.crossfader_at, set_crossfader(a.crossfader)),
        ]

        def disappear():
            self.online = False
            for lst in (
                self.statemap_writers,
                self.beatinfo_writers,
                self.main_writers,
            ):
                for w in list(lst):
                    try:
                        w.close()
                    except Exception:
                        pass
                lst.clear()
            print("[sim] DISAPPEARING (no broadcasts, all TCP closed)", flush=True)

        def reappear():
            self.online = True
            print("[sim] REAPPEARING (broadcasting again)", flush=True)

        def mute():
            # cable-pull simulation: announcements stop, TCP stays open
            self.muted = True
            print("[sim] MUTED (no broadcasts, TCP still open)", flush=True)

        def unmute():
            # cable replugged: announcements resume
            self.muted = False
            print("[sim] UNMUTED (broadcasting again)", flush=True)

        if a.mute_at > 0:
            events.append((a.mute_at, mute))
        if a.unmute_at > 0 and a.mute_at > 0:
            events.append((a.unmute_at, unmute))
        if a.disappear_at > 0:
            events.append((a.disappear_at, disappear))
        if a.reappear_at > 0 and a.disappear_at > 0:
            events.append((a.reappear_at, reappear))
        return events

    # ---------------------------------------------------------------- server

    async def run(self):
        self.t0 = time.monotonic()
        loop = asyncio.get_running_loop()

        main_srv = await asyncio.start_server(
            self.handle_main, "0.0.0.0", self.args.service_port
        )
        sm_srv = await asyncio.start_server(
            self.handle_statemap, "0.0.0.0", self.args.statemap_port
        )
        bi_srv = await asyncio.start_server(
            self.handle_beatinfo, "0.0.0.0", self.args.beatinfo_port
        )
        ft_srv = await asyncio.start_server(
            self.handle_filetransfer, "0.0.0.0", self.args.filetransfer_port
        )
        print(
            f"[sim] PRIME 2 simulator up: "
            f"svc={self.args.service_port} statemap={self.args.statemap_port} "
            f"beatinfo={self.args.beatinfo_port} filetransfer={self.args.filetransfer_port}",
            flush=True,
        )

        tasks = [
            asyncio.create_task(self.announce_loop()),
            asyncio.create_task(self.beatinfo_stream()),
            asyncio.create_task(self.playback_engine()),
        ]
        async with main_srv, sm_srv, bi_srv, ft_srv:
            await asyncio.gather(*tasks)


def main():
    parser = argparse.ArgumentParser(description="Denon PRIME 2 StagelinQ simulator")
    parser.add_argument("--name", default="prime2-sim")
    parser.add_argument("--service-port", type=int, default=51338)
    parser.add_argument("--statemap-port", type=int, default=51339)
    parser.add_argument("--beatinfo-port", type=int, default=51340)
    parser.add_argument("--filetransfer-port", type=int, default=51341)
    parser.add_argument("--deck2-play-at", type=float, default=20)
    parser.add_argument("--deck2-pause-at", type=float, default=40)
    parser.add_argument("--deck2-resume-at", type=float, default=60)
    parser.add_argument("--mute-at", type=float, default=0,
                        help="after N seconds, stop discovery broadcasts but keep "
                        "TCP open (simulates a pulled cable; 0 = never)")
    parser.add_argument("--unmute-at", type=float, default=0,
                        help="after N seconds, resume discovery broadcasts "
                        "(cable replugged; requires --mute-at)")
    parser.add_argument("--disappear-at", type=float, default=90)
    parser.add_argument("--reappear-at", type=float, default=110)
    parser.add_argument("--loop", action="store_true", help="loop tracks instead of stopping at track end")
    parser.add_argument("--track-change-every", type=float, default=10.0,
                        help="load a new track on alternating decks every N seconds (0 = off, default 10)")
    parser.add_argument("--sync-on-at", type=float, default=50.0)
    parser.add_argument("--sync-off-at", type=float, default=65.0)
    parser.add_argument("--loop-on-at", type=float, default=70.0)
    parser.add_argument("--pitch-at", type=float, default=80.0)
    parser.add_argument("--pitch", type=float, default=1.02)
    parser.add_argument("--pitch-off-at", type=float, default=85.0)
    parser.add_argument("--ch1-fader-at", type=float, default=14.0,
                        help="move the CH1 channel fader at N seconds")
    parser.add_argument("--ch1-fader", type=float, default=0.0,
                        help="CH1 fader position (0.0-1.0) set at --ch1-fader-at")
    parser.add_argument("--crossfader-at", type=float, default=26.0,
                        help="move the crossfader at N seconds")
    parser.add_argument("--crossfader", type=float, default=0.25,
                        help="crossfader position (0.0-1.0) set at --crossfader-at")
    parser.add_argument("--announce-to", default="255.255.255.255",
                        help="destination address for discovery announcements "
                        "(use 127.0.0.1 together with the server's --bind-interface lo "
                        "to isolate tests from real StagelinQ devices on the LAN)")
    args = parser.parse_args()

    import logging

    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(SimDevice(args).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
