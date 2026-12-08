"""
(c) 2022 Jaxcie
This code is licensed under MIT license (see LICENSE for details)
"""

from __future__ import annotations
import asyncio
import logging
import time
from . import EngineServices
from .DataClasses import (
    StageLinQServiceAnnouncementData,
    StageLinQReferenceData,
    StageLinQServiceRequestService,
)
from .MessageClasses import *
from . import Token
from typing import Callable, Tuple, List, Any

logger = logging.getLogger("PyStageLinQ")


class StageLinQService:
    _loopcondition = True

    # Minimum interval between replies to other peers' reference frames, so two
    # echoing peers cannot amplify into a packet storm.
    REFERENCE_REPLY_MIN_INTERVAL = 0.2

    # TCP connect timeout for the main service connection; a device that is
    # half-up (e.g. mid-replug) can otherwise hang the connect in SYN retries.
    CONNECT_TIMEOUT_S = 10.0

    def __init__(
        self,
        ip: str,
        discovery_frame: StageLinQDiscovery,
        own_token: StageLinQToken,
        service_found_callback: Callable[[StageLinQService], None],
        service_lost_callback: Callable[[StageLinQService], None] = None,
    ) -> None:
        self.Socket = None
        self.reference_task = None
        self.reader = None
        self.writer = None
        self.Ip = ip
        self.Port = discovery_frame.get().ReqServicePort
        self.OwnToken = own_token
        self.DeviceToken = Token.StageLinQToken()
        self.service_list = []
        self.device_name = discovery_frame.device_name
        self.device_token = discovery_frame.token
        self.sw_name = discovery_frame.sw_name

        self.receive_task = asyncio.create_task(self.start_receive_data())

        self.init_complete = False
        self.services_available = False

        self.service_found_callback = service_found_callback
        self.service_lost_callback = service_lost_callback

        self.remaining_data = None

        # Liveness: refreshed on every discovery announcement from this
        # device; a device that stops announcing is considered lost even if
        # its TCP connection is still half-open (e.g. cable pulled).
        self.last_seen = time.time()
        self._lost_notified = False

        self._last_reference_reply = 0.0

        self.debug = []

    def get_services(self) -> list[EngineServices]:
        if self.services_available:
            return_list = []
            for service in self.service_list:
                return_list.append(
                    EngineServices.ServiceHandle(
                        device=self.device_name,
                        ip=self.Ip,
                        service=service[0],
                        port=service[1],
                    )
                )
            return return_list

    def get_init_complete(self) -> bool:
        return self.init_complete

    async def get_tasks(self, timeout: float = 10.0) -> [asyncio.Task, asyncio.Task]:
        """Wait for the TCP service connection to come up, then return its
        tasks. Raises RuntimeError on timeout so a half-up device (e.g. just
        after a cable replug, where the connect can hang in SYN retries) does
        not block the caller indefinitely."""
        deadline = time.monotonic() + timeout
        while self.get_init_complete() is False:
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"Timed out connecting to StageLinq device at {self.Ip}:{self.Port}"
                )
            await asyncio.sleep(0.1)
        return [self.reference_task, self.receive_task]

    def get_services_available(self) -> bool:
        return self.services_available

    async def wait_for_services(self, timeout: float = -1.0) -> None:
        timestep = 0.01
        n = 0
        while True:
            if self.get_services_available() is True:
                return
            elif timeout >= 0 and n > timeout / timestep:
                raise RuntimeError("Timeout occurred before services were received")
            n = n + 1
            await asyncio.sleep(timestep)

    async def wait_for_services_stable(
        self, stable_for: float = 0.3, timeout: float = 2.0
    ) -> None:
        """Wait until the service list has not grown for ``stable_for`` seconds.

        ``services_available`` flips on the first service announcement, but a
        device may announce its services in several bursts; this lets the
        caller collect the complete list before acting on it."""
        deadline = time.monotonic() + timeout
        last_len = -1
        last_change = time.monotonic()
        while time.monotonic() < deadline:
            n = len(self.service_list)
            if n != last_len:
                last_len = n
                last_change = time.monotonic()
            elif time.monotonic() - last_change >= stable_for:
                return
            await asyncio.sleep(0.05)

    async def send_request_frame(self) -> None:
        out_data = StageLinQRequestServices()
        service_request_message = out_data.encode_frame(
            StageLinQServiceRequestService(Token=self.OwnToken)
        )

        self.writer.write(service_request_message)
        await self.writer.drain()

    async def start_receive_data(self) -> None:
        # Send first message
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.Ip, self.Port),
                timeout=self.CONNECT_TIMEOUT_S,
            )
        except Exception as e:
            # Connect failed or hung (device half-up after a cable replug):
            # unblock get_tasks() and report the loss so the device can be
            # re-discovered when it announces again.
            logger.info(
                f"Could not connect to StageLinq device at {self.Ip}:{self.Port}: {e}"
            )
            self.init_complete = True
            self._handle_disconnect()
            return
        self.reference_task = asyncio.create_task(
            self.send_reference_message_periodically()
        )
        asyncio.create_task(self.send_request_frame())

        self.init_complete = True

        await self._receive_data_loop()

    def get_loop_condition(self) -> bool:
        return self._loopcondition

    async def _receive_data_loop(self) -> None:
        try:
            while self.get_loop_condition() is True:
                try:
                    frames = await self._receive_frames()
                except Exception as e:
                    # e.g. remote socket closed: treat as a disconnect
                    logger.info(
                        f"Receive loop for {self.Ip}:{self.Port} ended: {e}"
                    )
                    break

                if frames is False:
                    continue

                await self._handle_frames(frames)
        finally:
            self._handle_disconnect()

    def _handle_disconnect(self) -> None:
        """Clean up after the connection to the device is lost.

        Stops the periodic tasks, closes the socket, and notifies the owner so
        the device can be deregistered and re-discovered when it reappears.
        """
        self._loopcondition = False
        if self.reference_task is not None:
            self.reference_task.cancel()
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception:
                pass
        if self.service_lost_callback is not None:
            try:
                result = self.service_lost_callback(self)
                if asyncio.iscoroutine(result):
                    asyncio.ensure_future(result)
            except Exception:
                logger.exception("service_lost_callback raised an exception")

    async def _receive_frames(
        self,
    ) -> (
        bool
        | list[
            StageLinQServiceAnnouncementData
            | StageLinQReferenceData
            | StageLinQServiceRequestService
        ]
    ):
        response = await self.reader.read(1024)
        if len(response) == 0:
            # Socket closed
            raise RuntimeError(
                f"Remote socket for IP:{self.Ip} Port:{self.Port} closed!"
            )

        if self.remaining_data is not None:
            response = b"".join([self.remaining_data, response])
        frames, self.remaining_data = self.decode_multiframe(response)
        if frames is None:
            # Something went wrong during decoding, lets throw away the frame and hope it doesn't happen again
            logger.debug(f"Error while decoding the frame")
            return False
        self.last_frame = response
        return frames

    async def _handle_frames(self, frames: bytes) -> None:
        adding_services = False
        for frame in frames:
            if type(frame) is StageLinQServiceAnnouncementData:
                self.service_list.append([frame.Service, frame.Port])
                adding_services = True
                self._set_device_token(frame)

            elif type(frame) is StageLinQServiceRequestService:
                self._set_device_token(frame)

            elif type(frame) is StageLinQReferenceData:
                # Do not send a new frame if read frame is from ourselves.
                if frame.OwnToken.get_token() != self.OwnToken.get_token():
                    now = time.monotonic()
                    if (
                        now - self._last_reference_reply
                        >= self.REFERENCE_REPLY_MIN_INTERVAL
                    ):
                        self._last_reference_reply = now
                        asyncio.create_task(self.send_reference_message())

        if adding_services:
            await self._handle_new_services()

    async def _handle_new_services(self) -> None:
        self.services_available = True
        if self.service_found_callback is not None:
            await self.service_found_callback(self)

    def _set_device_token(
        self,
        data_class: StageLinQServiceAnnouncementData | StageLinQServiceRequestService,
    ) -> None:
        if (type(data_class) is StageLinQServiceAnnouncementData) or (
            type(data_class) is StageLinQServiceRequestService
        ):
            if self.DeviceToken.get_token() == 0:
                self.DeviceToken.set_token(
                    self._token_to_int(data_class.Token)
                )

    @staticmethod
    def _token_to_int(token: Any) -> int:
        """Accept a StageLinQToken object, raw bytes, or an int and return the int value."""
        if isinstance(token, Token.StageLinQToken):
            return token.get_token()
        if isinstance(token, (bytes, bytearray)):
            return int.from_bytes(token, byteorder="big")
        if isinstance(token, int):
            return token
        raise TypeError(
            f"Token must be a StageLinQToken, bytes, or int, got {type(token)}"
        )

    async def send_reference_message_periodically(self) -> None:
        while self.get_loop_condition():
            # Checking services_available is a really simple way of knowing if a link has been established, and initial
            # handshake is done
            if self.services_available:
                await self.send_reference_message()
            await asyncio.sleep(0.250)

    async def send_reference_message(self) -> None:
        reference_data = StageLinQReferenceData(
            OwnToken=self.OwnToken, DeviceToken=self.DeviceToken, Reference=0
        )
        reference_message = StageLinQReference()
        reference_message.encode_frame(reference_data)

        self.writer.write(reference_message.encode_frame(reference_data))
        await self.writer.drain()

    @staticmethod
    def decode_multiframe(
        frame: bytes,
    ) -> tuple[list[Any], None | bytes] | None:
        subframes = []
        while len(frame) >= 4:
            match (int.from_bytes(frame[0:4], byteorder="big")):
                case 0:
                    data = StageLinQServiceAnnouncement()
                case 1:
                    data = StageLinQReference()
                case 2:
                    data = StageLinQRequestServices()
                case _:
                    # invalid data, return
                    return None
            decode_status = data.decode_frame(frame)

            if decode_status != PyStageLinQError.STAGELINQOK:
                if decode_status == PyStageLinQError.INVALIDLENGTH:
                    return subframes, frame
                else:
                    return None

            subframes.append(data.get())
            frame = frame[data.get_len() :]

        return subframes, None
