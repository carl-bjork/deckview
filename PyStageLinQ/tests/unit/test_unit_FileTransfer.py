import asyncio
import struct

import pytest

import PyStageLinQ.FileTransfer as FT
from PyStageLinQ.FileTransfer import (
    FileTransferSubscription,
    encode_frame,
    decode_frame,
    write_netstr16,
    read_netstr16,
)
from PyStageLinQ.EngineServices import ServiceHandle
from PyStageLinQ.Token import StageLinQToken


# ------------------------------------------------------------ pure codec tests


def test_netstr16_roundtrip():
    encoded = write_netstr16("/Engine Library/p.db")
    assert encoded[:4] == struct.pack(">I", 2 * len("/Engine Library/p.db"))
    s, end = read_netstr16(encoded, 0)
    assert s == "/Engine Library/p.db"
    assert end == len(encoded)


def test_encode_frame_has_length_prefix():
    frame = encode_frame(0, FT.CMD_SOURCES, struct.pack(">I", 0))
    length = struct.unpack(">I", frame[:4])[0]
    assert length == len(frame) - 4
    assert frame[4:8] == b"fltx"
    assert struct.unpack(">II", frame[8:16]) == (0, FT.CMD_SOURCES)


def test_decode_timecode():
    payload = b"fltx" + struct.pack(">III", 0x1A, 0x7D2, 0)
    kind, code, _ = decode_frame(payload)
    assert kind == "timecode"
    assert code == 0x1A


def test_decode_source_locations():
    body = struct.pack(">I", 2) + write_netstr16("(Internal)") + write_netstr16("USB 1") + b"\x01\x01\x01"
    payload = b"fltx" + struct.pack(">II", 0, FT.MSG_SOURCE_LOCATIONS) + body
    kind, msgid, decoded = decode_frame(payload)
    assert (kind, msgid) == ("message", FT.MSG_SOURCE_LOCATIONS)
    assert decoded.sources == ["(Internal)", "USB 1"]


def test_decode_filestat_size_at_offset_49():
    body = bytearray(53)
    struct.pack_into(">I", body, 49, 1757184)
    payload = b"fltx" + struct.pack(">II", 0, FT.MSG_FILESTAT) + bytes(body)
    _, _, decoded = decode_frame(payload)
    assert decoded.size == 1757184


def test_decode_transfer_id():
    body = struct.pack(">III", 0, 4096, 7)
    payload = b"fltx" + struct.pack(">II", 0, FT.MSG_TRANSFER_ID) + body
    _, _, decoded = decode_frame(payload)
    assert decoded.size == 4096
    assert decoded.txid == 7


def test_decode_chunk():
    body = struct.pack(">III", 0, 8192, 4) + b"\xde\xad\xbe\xef"
    payload = b"fltx" + struct.pack(">II", 0, FT.MSG_CHUNK) + body
    _, _, decoded = decode_frame(payload)
    assert decoded.offset == 8192
    assert decoded.data == b"\xde\xad\xbe\xef"


def test_decode_rejects_bad_magic_and_truncated_chunk():
    with pytest.raises(ValueError):
        decode_frame(b"XXXX" + struct.pack(">II", 0, 1) + b"\x00" * 53)
    bad = b"fltx" + struct.pack(">II", 0, FT.MSG_CHUNK) + struct.pack(">III", 0, 0, 10) + b"short"
    with pytest.raises(ValueError):
        decode_frame(bad)


# ------------------------------------------------------- fake device (server)


class FakeFileTransferDevice:
    """Minimal in-process StageLinq FileTransfer service for tests."""

    def __init__(self, files: dict):
        self.files = files  # path -> bytes
        self.server = None
        self.port = None
        self.txid = 0

    async def start(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def _send(self, writer, code, msgid, body=b""):
        writer.write(encode_frame(code, msgid, body))
        await writer.drain()

    async def _read_frame(self, reader):
        length = struct.unpack(">I", await reader.readexactly(4))[0]
        return await reader.readexactly(length)

    async def _read_announcement(self, reader):
        # Service announcement is NOT length-prefixed:
        # uint32 msgid(0) + token(16) + netstr16(service) + uint16 port
        header = await reader.readexactly(20)
        assert struct.unpack(">I", header[:4])[0] == 0
        str_len = struct.unpack(">I", await reader.readexactly(4))[0]
        service = (await reader.readexactly(str_len)).decode("utf-16-be")
        await reader.readexactly(2)  # port
        return service

    async def _handle(self, reader, writer):
        # service announcement from the client
        service = await self._read_announcement(reader)
        assert service == "FileTransfer"
        # greeting: Unknown0 + a timecode heartbeat
        await self._send(writer, 0, FT.MSG_UNKNOWN0, b"\x00\x00\x00\x02\x00\x31")
        await self._send(writer, 0x1A, FT.TIMECODE_MARKER, struct.pack(">I", 0))
        try:
            while True:
                payload = await self._read_frame(reader)
                assert payload[:4] == b"fltx"
                _code, cmd = struct.unpack(">II", payload[4:12])
                body = payload[12:]
                if cmd == FT.CMD_SOURCES:
                    names = ["(Internal)"]
                    resp = struct.pack(">I", len(names)) + b"".join(
                        write_netstr16(n) for n in names
                    ) + b"\x01\x01\x01"
                    await self._send(writer, 0, FT.MSG_SOURCE_LOCATIONS, resp)
                elif cmd == FT.CMD_STAT:
                    path, _ = read_netstr16(body, 0)
                    size = len(self.files.get(path, b""))
                    resp = bytearray(53)
                    struct.pack_into(">I", resp, 49, size)
                    await self._send(writer, 0, FT.MSG_FILESTAT, bytes(resp))
                elif cmd == FT.CMD_TRANSFER_ID:
                    path, _ = read_netstr16(body, 0)
                    data = self.files.get(path, b"")
                    self.txid += 1
                    resp = struct.pack(">III", 0, len(data), self.txid)
                    await self._send(writer, 0, FT.MSG_TRANSFER_ID, resp)
                    self._pending = (self.txid, data)
                elif cmd == FT.CMD_CHUNK_RANGE:
                    _z, txid, _z2, start, _z3, end = struct.unpack(">IIIIII", body)
                    _txid, data = self._pending
                    assert txid == _txid
                    chunk_size = 512  # deliberately small to force many chunks
                    for i in range(start, end + 1):
                        offset = i * chunk_size
                        chunk = data[offset : offset + chunk_size]
                        if not chunk:
                            break
                        resp = struct.pack(">III", 0, offset, len(chunk)) + chunk
                        await self._send(writer, 0, FT.MSG_CHUNK, resp)
                    await self._send(writer, 0, FT.MSG_END_OF_MESSAGE)
                elif cmd == FT.CMD_COMPLETE:
                    pass
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass


@pytest.fixture()
def fake_device():
    files = {
        "/(Internal)/Engine Library/Database2/m.db": bytes(range(256)) * 9,  # 2304 bytes
        "/(Internal)/Engine Library/missing.db": b"",
    }
    return FakeFileTransferDevice(files)


async def run_with_device(fake_device, coro_fn):
    await fake_device.start()
    handle = ServiceHandle("fakedevice", "127.0.0.1", "FileTransfer", fake_device.port)
    ft = FileTransferSubscription(handle)
    token = StageLinQToken()
    token.generate_token()
    await ft.subscribe(token)
    try:
        return await coro_fn(ft)
    finally:
        ft.close()
        await fake_device.stop()


@pytest.mark.asyncio
async def test_get_sources(fake_device):
    assert await run_with_device(fake_device, lambda ft: ft.get_sources()) == ["(Internal)"]


@pytest.mark.asyncio
async def test_get_file_size(fake_device):
    async def check(ft):
        assert await ft.get_file_size("/(Internal)/Engine Library/Database2/m.db") == 2304
        assert await ft.get_file_size("/(Internal)/Engine Library/missing.db") == 0

    await run_with_device(fake_device, check)


@pytest.mark.asyncio
async def test_download_file_multi_chunk(fake_device):
    async def check(ft):
        data = await ft.download_file("/(Internal)/Engine Library/Database2/m.db")
        assert data == bytes(range(256)) * 9
        # chunk size measured from a non-final chunk
        assert ft._device_chunk_size == 512

    await run_with_device(fake_device, check)


@pytest.mark.asyncio
async def test_download_missing_file_returns_empty(fake_device):
    async def check(ft):
        assert await ft.download_file("/(Internal)/Engine Library/missing.db") == b""

    await run_with_device(fake_device, check)


@pytest.mark.asyncio
async def test_close_cancels_task_and_writer(fake_device):
    async def check(ft):
        assert ft.ft_task is not None and not ft.ft_task.done()
        assert ft.writer is not None
        ft.close()
        assert ft.ft_task is None
        assert ft.writer is None

    await run_with_device(fake_device, check)


@pytest.mark.asyncio
async def test_subscribe_sets_ready_event(fake_device):
    await fake_device.start()
    handle = ServiceHandle("fakedevice", "127.0.0.1", "FileTransfer", fake_device.port)
    ft = FileTransferSubscription(handle)
    assert not ft.ready.is_set()
    token = StageLinQToken()
    token.generate_token()
    await ft.subscribe(token)
    assert ft.ready.is_set()
    ft.close()
    assert not ft.ready.is_set()
    await fake_device.stop()
