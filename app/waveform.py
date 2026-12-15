"""Waveform support for the deckview dashboard.

Waveforms are not streamed by the player; they live in the Engine library
database (m.db) that we download over the StageLinq FileTransfer service.
On current firmware the performance data sits in m.db itself, table
PerformanceData, column overviewWaveFormData.

Blob format (validated against a real PRIME 2, Engine OS JC16 5.4.0):
  - Qt qCompress: uint32be uncompressed length + zlib stream
  - decompressed: 24-byte header, then 1 column per 3 bytes (low, mid, high),
    each 0-255, then a trailing 3-byte per-band peak. The header's uint32be
    at offset 4 (repeated at offset 12) holds the column count: 1024 on the
    firmware we inspected. The trailing peak triple is NOT a waveform column
    (rendering it showed a phantom non-zero point at the end of every track).

Track matching: the deck's TrackNetworkPath looks like
  net://<uuid>/<source>/Engine Library/Music/Artist/Album/track.wav
and m.db Track.path is the same path relative to "Engine Library"
  (Music/Artist/Album/track.wav). Streaming tracks instead carry a TrackUri
  like streaming://TIDAL/Track/413126355 which matches Track.uri.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import struct
import zlib

logger = logging.getLogger("deckview.waveform")

# The overview waveform has ~1024 columns for the whole track; we send all of
# them and let the UI render a sliding time window (the only resolution the
# player provides — the detailed per-sample data is not exposed).
_OVERVIEW_HEADER_LEN = 24
_DB_CANDIDATES = ("Engine Library/Database2/m.db", "Engine Library/m.db")

_NET_PATH_RE = re.compile(r"^net://[^/]+/[^/]+/Engine Library/(.+)$")
_MEDIA_PATH_RE = re.compile(r"^/media/[^/]+/Engine Library/(.+)$")


def decode_overview_waveform(blob: bytes) -> list[tuple[int, int, int]]:
    """Decode one overviewWaveFormData blob into (low, mid, high) columns.

    The column count comes from the 24-byte header (uint32be at offset 4,
    repeated at offset 12) when plausible; the bytes after the last column
    (a 3-byte per-band peak on real firmware) are not waveform data and are
    dropped. Blobs without a usable header field fall back to the
    length-derived column count.
    """
    if blob is None or len(blob) < 4:
        return []
    try:
        raw = zlib.decompress(blob[4:])  # strip qCompress length prefix
    except zlib.error as e:
        logger.warning("waveform: corrupt blob (%s), treating as empty", e)
        return []
    if len(raw) <= _OVERVIEW_HEADER_LEN:
        return []
    body = raw[_OVERVIEW_HEADER_LEN:]
    n = struct.unpack(">I", raw[4:8])[0]
    if not (0 < n and _OVERVIEW_HEADER_LEN + n * 3 <= len(raw)):
        n = len(body) // 3  # no usable header count: derive from length
    cols = body[: n * 3]
    return [(cols[i], cols[i + 1], cols[i + 2]) for i in range(0, len(cols), 3)]


def library_path_from_network_path(network_path: str | None) -> str | None:
    """Extract the m.db-relative library path from a deck's TrackNetworkPath
    or TrackName (both carry .../Engine Library/<path>)."""
    if not network_path:
        return None
    m = _NET_PATH_RE.match(network_path) or _MEDIA_PATH_RE.match(network_path)
    return m.group(1) if m else None


class WaveformLibrary:
    """In-memory copy of the player's m.db, indexed for waveform lookup."""

    def __init__(self) -> None:
        self._by_path: dict[str, bytes] = {}
        self._by_uri: dict[str, bytes] = {}
        self.loaded = False

    async def load(self, ft) -> bool:
        """Download m.db via a FileTransferSubscription and index it.
        Returns True when a database was loaded."""
        try:
            sources = await ft.get_sources()
        except Exception as e:
            logger.warning("waveform: could not list sources: %s", e)
            return False
        for source in sources or ["(Internal)"]:
            for rel in _DB_CANDIDATES:
                path = f"/{source}/{rel}"
                try:
                    size = await ft.get_file_size(path)
                except Exception as e:
                    logger.warning("waveform: stat %s failed: %s", path, e)
                    continue
                if size <= 0:
                    continue
                logger.info("waveform: downloading %s (%d bytes)", path, size)
                data = await ft.download_file(path)
                if len(data) != size:
                    logger.warning("waveform: short download of %s", path)
                    continue
                if self._index(data):
                    logger.info(
                        "waveform: library loaded, %d tracks with waveform",
                        len(self._by_path) + len(self._by_uri),
                    )
                    return True
        logger.warning("waveform: no usable m.db found on device")
        return False

    def _index(self, data: bytes) -> bool:
        try:
            con = sqlite3.connect(":memory:")
            con.deserialize(data)
            cur = con.cursor()
            rows = cur.execute(
                "SELECT t.path, t.uri, p.overviewWaveFormData "
                "FROM Track t JOIN PerformanceData p ON p.trackId = t.id "
                "WHERE p.overviewWaveFormData IS NOT NULL"
            ).fetchall()
            con.close()
        except Exception as e:
            logger.warning("waveform: could not parse m.db: %s", e)
            return False
        by_path, by_uri = {}, {}
        for path, uri, blob in rows:
            if path:
                by_path[path] = blob
            if uri:
                by_uri[uri] = blob
        if not by_path and not by_uri:
            return False
        self._by_path, self._by_uri = by_path, by_uri
        self.loaded = True
        return True

    def lookup(
        self,
        track_uri: str | None = None,
        network_path: str | None = None,
        track_name: str | None = None,
    ) -> list[list[int]] | None:
        """Return full-resolution waveform columns for a loaded track, or None."""
        if not self.loaded:
            return None
        blob = None
        if track_uri:
            blob = self._by_uri.get(track_uri)
        if blob is None:
            for p in (library_path_from_network_path(network_path),
                      library_path_from_network_path(track_name)):
                if p and p in self._by_path:
                    blob = self._by_path[p]
                    break
        if blob is None:
            return None
        return [list(c) for c in decode_overview_waveform(blob)]
