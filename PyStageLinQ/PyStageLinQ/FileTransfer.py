"""FileTransfer service client for StageLinq devices.

Reverse-engineered against a Denon PRIME 2 (Engine OS, firmware JC16 5.4.0) and
cross-checked with the open-source chrisle/stagelinq implementation.

Wire format (all integers big-endian):
    frame   = uint32 length + payload        (length excludes its own 4 bytes)
    payload = "fltx" + uint32 code + uint32 id/cmd + body

Client -> device commands (code = 0):
    0x7d1  stat:            body = netstr16(path)
    0x7d2  list sources:    body = uint32 0
    0x7d4  request txid:    body = netstr16(path) + uint32 0
    0x7d5  request chunks:  body = uint32 0, txid, 0, chunkStart, 0, chunkEnd
    0x7d6  transfer done:   body = empty

Device -> client messages:
    code > 0  timecode heartbeat: code, 0x7d2, uint32 0 (id field is 0x7d2)
    code = 0, id = 1  FileStat:          53-byte body, file size = uint32 at offset 49
              id = 2  EndOfMessage
              id = 3  SourceLocations:   uint32 count, count * netstr16, 0x01 0x01 0x01
              id = 4  FileTransferId:    uint32 0, uint32 fileSize, uint32 txid
              id = 5  FileTransferChunk: uint32 0, uint32 offset, uint32 size, data
              id = 8  Unknown0 (sent once after subscribe)
              id = 9  ServiceDisconnect

netstr16 = uint32 byte-length + UTF-16BE characters.
"""

from dataclasses import dataclass, field
import asyncio
import logging
import struct

from . import Token
from .MessageClasses import StageLinQServiceAnnouncement
from .DataClasses import StageLinQServiceAnnouncementData
from .EngineServices import ServiceHandle

logger = logging.getLogger("PyStageLinQ")

MAGIC = b"fltx"

# Client -> device command codes (second uint32 of the frame, first is 0)
CMD_STAT = 0x7D1
CMD_SOURCES = 0x7D2
CMD_TRANSFER_ID = 0x7D4
CMD_CHUNK_RANGE = 0x7D5
CMD_COMPLETE = 0x7D6

# Device -> client message ids (when code == 0)
MSG_FILESTAT = 0x1
MSG_END_OF_MESSAGE = 0x2
MSG_SOURCE_LOCATIONS = 0x3
MSG_TRANSFER_ID = 0x4
MSG_CHUNK = 0x5
MSG_UNKNOWN0 = 0x8
MSG_SERVICE_DISCONNECT = 0x9

TIMECODE_MARKER = 0x7D2

# Assumed chunk size until measured from the wire (the firmware picks the real
# one; Engine OS 5.x uses larger than this). Only used to compute chunk counts
# for a read starting at byte 0, where chunk 0 is chunk 0 at any chunk size.
DEFAULT_CHUNK_SIZE = 4096

DOWNLOAD_TIMEOUT = 60.0


def write_netstr16(s: str) -> bytes:
    data = s.encode("utf-16-be")
    return struct.pack(">I", len(data)) + data


def read_netstr16(buf: bytes, offset: int) -> tuple[str, int]:
    length = struct.unpack(">I", buf[offset : offset + 4])[0]
    end = offset + 4 + length
    return buf[offset + 4 : end].decode("utf-16-be"), end


def encode_frame(code: int, msg: int, body: bytes = b"") -> bytes:
    payload = MAGIC + struct.pack(">II", code, msg) + body
    return struct.pack(">I", len(payload)) + payload


@dataclass
class FileStat:
    size: int


@dataclass
class SourceLocations:
    sources: list = field(default_factory=list)


@dataclass
class TransferId:
    size: int
    txid: int


@dataclass
class FileChunk:
    offset: int
    data: bytes


def decode_frame(payload: bytes):
    """Decode one length-prefixed payload (without the 4-byte length).

    Returns ("timecode", int), ("message", id, decoded) or raises ValueError.
    """
    if len(payload) < 12 or payload[:4] != MAGIC:
        raise ValueError(f"Not a FileTransfer frame: {payload[:8].hex()}")
    code, msgid = struct.unpack(">II", payload[4:12])
    body = payload[12:]
    if code > 0:
        # Timecode heartbeat: code, 0x7d2, uint32 0
        if msgid != TIMECODE_MARKER or struct.unpack(">I", body)[0] != 0:
            raise ValueError(f"Malformed timecode frame: {payload.hex()}")
        return ("timecode", code, None)
    if msgid == MSG_FILESTAT:
        if len(body) != 53:
            raise ValueError(f"FileStat body must be 53 bytes, got {len(body)}")
        return ("message", msgid, FileStat(struct.unpack(">I", body[49:53])[0]))
    if msgid == MSG_END_OF_MESSAGE:
        return ("message", msgid, None)
    if msgid == MSG_SOURCE_LOCATIONS:
        count = struct.unpack(">I", body[:4])[0]
        offset = 4
        sources = []
        for _ in range(count):
            s, offset = read_netstr16(body, offset)
            sources.append(s)
        if body[offset : offset + 3] != b"\x01\x01\x01":
            raise ValueError("SourceLocations missing 0x010101 trailer")
        return ("message", msgid, SourceLocations(sources))
    if msgid == MSG_TRANSFER_ID:
        if len(body) != 12:
            raise ValueError(f"FileTransferId body must be 12 bytes, got {len(body)}")
        _zero, size, txid = struct.unpack(">III", body)
        return ("message", msgid, TransferId(size, txid))
    if msgid == MSG_CHUNK:
        _zero, offset, size = struct.unpack(">III", body[:12])
        data = body[12:]
        if len(data) != size:
            raise ValueError(f"Chunk declares {size} bytes but carries {len(data)}")
        return ("message", msgid, FileChunk(offset, data))
    if msgid in (MSG_UNKNOWN0, MSG_SERVICE_DISCONNECT):
        return ("message", msgid, None)
    raise ValueError(f"Unhandled FileTransfer message id {msgid:#x}")


class FileTransferSubscription:
    """Client for the FileTransfer service: list sources, stat and download files.

    One request is in flight at a time; incoming frames are queued by the read
    loop and consumed by the request waiting for them. Timecode heartbeats are
    skipped.
    """

    def __init__(self, service_handle: ServiceHandle) -> None:
        self.service_handle = service_handle
        self.reader = None
        self.writer = None
        self.ft_task = None
        # set once subscribe() has connected and sent the subscription frame,
        # so callers can await readiness instead of sleeping a fixed time
        self.ready = asyncio.Event()
        self._queue: asyncio.Queue = asyncio.Queue()
        self._device_chunk_size: int | None = None

    def get_task(self) -> asyncio.Task:
        return self.ft_task

    def close(self) -> None:
        """Close the FileTransfer connection.

        Important on real hardware: while a FileTransfer connection is open,
        the player stops pushing StateMap change notifications on its other
        service connections (verified on a PRIME 2, Engine OS JC16 5.4.0).
        Close the connection once the library database has been downloaded.
        """
        if self.ft_task is not None:
            self.ft_task.cancel()
            self.ft_task = None
        self.ready.clear()
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception:
                pass
            self.writer = None

    async def subscribe(self, own_token: Token.StageLinQToken) -> None:
        self.reader, self.writer = await asyncio.open_connection(
            self.service_handle.ip, self.service_handle.port
        )
        self.writer.write(
            StageLinQServiceAnnouncement().encode_frame(
                StageLinQServiceAnnouncementData(
                    Token=own_token,
                    Service=self.service_handle.service,
                    Port=self.writer.transport.get_extra_info("sockname")[1],
                )
            )
        )
        await self.writer.drain()
        self.ft_task = asyncio.create_task(self._read_loop())
        self.ready.set()

    async def _send(self, code: int, body: bytes = b"") -> None:
        self.writer.write(encode_frame(0, code, body))
        await self.writer.drain()

    async def _read_exactly(self, n: int) -> bytes:
        try:
            return await self.reader.readexactly(n)
        except asyncio.IncompleteReadError as e:
            raise ConnectionError(
                f"FileTransfer connection to {self.service_handle.ip} lost"
            ) from e

    async def _read_loop(self) -> None:
        try:
            while True:
                length = struct.unpack(">I", await self._read_exactly(4))[0]
                payload = await self._read_exactly(length)
                try:
                    decoded = decode_frame(payload)
                except ValueError as err:
                    logger.warning(f"Dropping undecodable FileTransfer frame: {err}")
                    continue
                await self._queue.put(decoded)
        except (ConnectionError, asyncio.IncompleteReadError) as e:
            logger.info(
                f"FileTransfer connection to {self.service_handle.ip} lost: {e}"
            )
            await self._queue.put(("closed", None, None))

    async def _wait_message(self, want_id: int, timeout: float = DOWNLOAD_TIMEOUT):
        """Wait for a device message with the given id, skipping heartbeats."""
        while True:
            kind, msgid, decoded = await asyncio.wait_for(
                self._queue.get(), timeout=timeout
            )
            if kind == "closed":
                raise ConnectionError("FileTransfer connection closed by device")
            if kind == "timecode":
                continue
            if msgid == want_id:
                return decoded

    async def get_sources(self) -> list:
        """Return the list of media sources the device offers (e.g. internal SSD)."""
        await self._send(CMD_SOURCES, struct.pack(">I", 0))
        result = await self._wait_message(MSG_SOURCE_LOCATIONS)
        return result.sources

    async def get_file_size(self, path: str) -> int:
        """Stat a file on the device; 0 means it does not exist / is streaming."""
        await self._send(CMD_STAT, write_netstr16(path))
        result = await self._wait_message(MSG_FILESTAT)
        return result.size

    async def _request_transfer_id(self, path: str) -> TransferId:
        await self._send(CMD_TRANSFER_ID, write_netstr16(path) + struct.pack(">I", 0))
        result = await self._wait_message(MSG_TRANSFER_ID)
        return result

    async def download_file(
        self, path: str, progress_callback=None
    ) -> bytes:
        """Download a whole file from the device. Returns empty bytes for
        non-existent or zero-size (streaming) files."""
        txinfo = await self._request_transfer_id(path)
        if txinfo.size == 0:
            logger.warning(f"{path} doesn't exist or is a streaming file")
            await self._send(CMD_COMPLETE)
            return b""

        out = bytearray(txinfo.size)
        received = 0
        # Chunks are addressed by device chunk index. Until the real chunk size
        # is measured we assume DEFAULT_CHUNK_SIZE: if the device uses larger
        # chunks the range over-requests (harmless, the device stops at EOF);
        # if it uses smaller chunks the transfer ends early and we re-request
        # the remaining range with the now-measured chunk size.
        while received < txinfo.size:
            chunk_size = self._device_chunk_size or DEFAULT_CHUNK_SIZE
            start_chunk = received // chunk_size
            end_chunk = (txinfo.size + chunk_size - 1) // chunk_size - 1
            await self._send(
                CMD_CHUNK_RANGE,
                struct.pack(
                    ">IIIIII", 0, txinfo.txid, 0, start_chunk, 0, end_chunk
                ),
            )
            end_of_message = False
            while not end_of_message and received < txinfo.size:
                kind, msgid, decoded = await asyncio.wait_for(
                    self._queue.get(), timeout=DOWNLOAD_TIMEOUT
                )
                if kind == "closed":
                    raise ConnectionError(
                        "FileTransfer connection closed mid-download"
                    )
                if kind == "timecode":
                    continue
                if msgid == MSG_CHUNK:
                    chunk = decoded
                    # A final chunk may overrun the declared size; clamp it.
                    end = min(chunk.offset + len(chunk.data), txinfo.size)
                    out[chunk.offset : end] = chunk.data[: end - chunk.offset]
                    received += len(chunk.data)
                    # Measure the real chunk size from a non-final chunk.
                    if (
                        self._device_chunk_size is None
                        and chunk.offset + len(chunk.data) < txinfo.size
                    ):
                        self._device_chunk_size = len(chunk.data)
                    if progress_callback is not None:
                        progress_callback(min(received, txinfo.size), txinfo.size)
                elif msgid == MSG_END_OF_MESSAGE:
                    end_of_message = True

        await self._send(CMD_COMPLETE)
        return bytes(out)
