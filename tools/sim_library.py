"""Synthetic Engine library database for the StageLinq simulator.

Builds a minimal m.db (Track + PerformanceData tables) with one entry per
simulator playlist track and a deterministic 3-band overview waveform, so
the dashboard's FileTransfer/waveform path can be tested end-to-end without
hardware. Blob format matches real hardware: qCompress (uint32be length +
zlib) of a 24-byte header + 1025 columns x 3 bytes (low, mid, high).
"""
import sqlite3
import struct
import zlib

WAVE_COLUMNS = 1025
HEADER_LEN = 24


def overview_blob(seed_text: str) -> bytes:
    seed = sum(ord(c) for c in seed_text)
    cols = bytearray()
    for i in range(WAVE_COLUMNS):
        for band in range(3):
            v = int(110 + 100 * abs(((i * (band + 2) * (seed % 7 + 1)) % 97) / 97.0))
            cols.append(min(255, v))
    raw = bytes(HEADER_LEN) + bytes(cols)
    return struct.pack(">I", len(raw)) + zlib.compress(raw)


def build_library_db(playlists: dict) -> bytes:
    """playlists: {deck_no: [(title, artist, bpm, total_beats, key), ...]}"""
    con = sqlite3.connect(":memory:")
    cur = con.cursor()
    cur.execute("CREATE TABLE Track (id INTEGER PRIMARY KEY, path TEXT, uri TEXT, title TEXT)")
    cur.execute(
        "CREATE TABLE PerformanceData (trackId INTEGER PRIMARY KEY, overviewWaveFormData BLOB)"
    )
    tid = 0
    for plist in playlists.values():
        for title, artist, bpm, total, key in plist:
            tid += 1
            path = f"Music/Sim/{title}.wav"
            cur.execute("INSERT INTO Track VALUES (?, ?, ?, ?)", (tid, path, "", title))
            cur.execute(
                "INSERT INTO PerformanceData VALUES (?, ?)",
                (tid, overview_blob(title)),
            )
    con.commit()
    data = bytes(con.serialize())
    con.close()
    return data
