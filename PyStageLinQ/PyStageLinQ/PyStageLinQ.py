"""
(c) 2022 Jaxcie
This code is licensed under MIT license (see LICENSE for details)
"""

import select
import socket
import time
import asyncio
import logging
import platform
import psutil
import ipaddress
import os
from typing import Callable

from . import Device
from .MessageClasses import *
from .DataClasses import *
from .ErrorCodes import PyStageLinQError
from .Network import StageLinQService
from . import EngineServices
from . import FileTransfer

logger = logging.getLogger("PyStageLinQ")


@dataclass
class PyStageLinQ_interface_info:
    name: str
    id: int
    addr: int
    addr_str: str
    mask: int
    status: psutil._ntuples.snicstats
    n_disc_msg_send: int


class PyStageLinQ_network_interface:
    def __init__(self, ip=None, discovery_port=51337):
        self.target_interfaces = []
        self.discovery_port = discovery_port
        self.get_interface_from_ip(ip)

    def get_interface_from_ip(self, ip):
        if ip is None:
            ip_list = ["any"]
        elif type(ip) is str:
            ip_list = [ip]
        elif type(ip) is list:
            for entry in ip:
                if type(entry) is not str:
                    raise TypeError
            ip_list = ip
        else:
            raise TypeError
        logger.info(
            f"Found {len(psutil.net_if_stats().items())} total network interfaces, listing IPv4 interfaces:"
        )

        for interface in psutil.net_if_stats().items():
            for interface_info in psutil.net_if_addrs()[interface[0]]:
                # Only look for IPV4 binds
                if socket.AF_INET == interface_info.family:
                    logger.info(f"  - {interface[0]}: {interface_info.address}")
                    if interface_info.address in ip_list or ip_list[0] == "any":
                        self.target_interfaces.append(
                            PyStageLinQ_interface_info(
                                interface[0],
                                len(self.target_interfaces),
                                int(ipaddress.IPv4Address(interface_info.address)),
                                interface_info.address,
                                int(ipaddress.IPv4Address(interface_info.netmask)),
                                interface[1],
                                0,
                            )
                        )

        logger.info(
            f"{len(self.target_interfaces)} interfaces matched with requested interfaces and will be used by PyStageLinQ:"
        )
        for iface in self.target_interfaces:
            logger.info(f"  - {iface.name}: {iface.addr_str}")

    def send_discovery_frame(self, discovery_frame):
        for interface in self.target_interfaces:
            try:
                with socket.socket(
                    socket.AF_INET, socket.SOCK_DGRAM
                ) as discovery_socket:
                    discovery_socket.setsockopt(
                        socket.SOL_SOCKET, socket.SO_BROADCAST, 1
                    )
                    discovery_socket.bind((interface.addr_str, 0))
                    discovery_socket.sendto(
                        discovery_frame,
                        ("255.255.255.255", self.discovery_port),
                    )
                    self.target_interfaces[interface.id].n_disc_msg_send += 1
            except Exception as e:
                logger.debug(
                    f"Cannot send discovery on interface {interface.name} ({interface.addr_str}): {e}"
                )

    def determine_interface_of_remote_ip(self, ip):
        for interface in self.target_interfaces:
            if (int(ipaddress.IPv4Address(ip)) & interface.mask) == (
                interface.mask & interface.addr
            ):
                return interface

        return None

    def send_desc_on_all_if(self):
        # Check if at least one working interface has sent 3+ discovery messages
        any_working = False
        for interface in self.target_interfaces:
            # Skip interfaces that have failed (never sent any messages after multiple attempts)
            if interface.n_disc_msg_send >= 3:
                any_working = True
        return any_working


class PyStageLinQ:
    """
    The main object for PyStageLinQ. Use this object to first initialize and then start PyStageLinq

    :param new_device_found_callback: This callback is used to report back to the application when a StageLinQ
    device has been detected on the network. It is then up to the application to determine what device has been
    and how if it wants to connect to it.

    :param name: This is the name which PyStageLinQ will announce itself with on the StageLinQ protocol. If not
    set it defaults to "Hello StageLinQ World".

    :param ip: This is the ip of the interface you want to bind the sockets to, e.g. your local ethernet IP. If set to
    None all interfaces will be used.

    """

    REQUESTSERVICEPORT = 0  # If set to anything but 0 other StageLinQ devices will try to request services at said port
    StageLinQ_discovery_port = 51337

    # A registered device that sends no discovery announcement for this many
    # seconds is considered lost. A physically disconnected device (cable
    # pulled) leaves its TCP connections half-open, which does not reliably
    # raise a socket error, but its periodic UDP announcements do stop.
    DEVICE_LOST_TIMEOUT_S = 5.0
    WATCHDOG_INTERVAL_S = 1.0

    _loopcondition = True

    def __init__(
        self,
        new_device_found_callback: Callable[
            [str, StageLinQDiscovery, EngineServices.ServiceHandle], None
        ],
        name: str = "Hello StageLinQ World",
        ip=None,
        device_lost_callback: Callable[[str], None] = None,
        bind_device: str | None = None,
    ):
        self.name = name
        self.OwnToken = StageLinQToken()
        self.OwnToken.generate_token()
        self.discovery_info = StageLinQDiscoveryData(
            Token=self.OwnToken,
            DeviceName=self.name,
            ConnectionType=ConnectionTypes.HOWDY,
            SwName="Python",
            SwVersion="0.0.1",
            ReqServicePort=self.REQUESTSERVICEPORT,
        )

        self.device_list = Device.DeviceList()

        self.network_interface = PyStageLinQ_network_interface(ip)

        self.tasks = set()

        self.discovery_sockets = []

        self.active_services = []

        self.new_device_found_callback = new_device_found_callback
        self.device_lost_callback = device_lost_callback
        # Serializes device registration across the per-interface discovery
        # loops so concurrent announcements of the same device register once.
        self._registration_lock = asyncio.Lock()
        # Optional network interface name (e.g. "eth0", "lo") that discovery
        # sockets are bound to via SO_BINDTODEVICE, so only announcements
        # arriving on that interface are processed.
        self.bind_device = bind_device

        logger.debug(f"Initialized!")

    def start_standalone(self):
        """
        Function for starting PyStageLinq in standalone mode. In this mode this function will not return, but
        instead start asyncio and que up tasks. This function shall be called once the PyStageLinQ object has been
        initialized.
        """
        logger.debug(f"Starting in standalone mode.")
        asyncio.run(self._start_stagelinq(standalone=True))

    def start(self):
        """
        Function for starting PyStageLinq as part of a bigger asyncio program. The function will start the required
        tasks and then return to its caller. It is then up to the called to make sure that the asyncio tasks gets
        time to execute. This function shall be called once the PyStageLinQ object has been initialized.
        """
        logger.debug(f"Starting in asyncio mode.")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()
        task = loop.create_task(self._start_stagelinq())
        self.tasks.add(task)
        return task

    def _stop(self):
        logger.info(f"Stop requested, trying graceful shutdown")
        discovery = StageLinQDiscovery()
        discovery_info = self.discovery_info
        discovery_info.ConnectionType = ConnectionTypes.EXIT
        discovery_frame = discovery.encode_frame(discovery_info)

        self.network_interface.send_discovery_frame(discovery_frame)
        logger.info(f"Gracefully shutdown complete")

    def _announce_self(self):
        discovery = StageLinQDiscovery()
        discovery_frame = discovery.encode_frame(self.discovery_info)
        self.network_interface.send_discovery_frame(discovery_frame)

    def get_loop_condition(self) -> bool:
        return self._loopcondition

    async def _discover_stagelinq_device(self, host_ip, timeout=10, device_name=None):
        """
        This function is used to find StageLinQ device announcements.
        """

        logger.info(f"Trying to discover StageLinQ devices.")

        # Local Constants
        discover_buffer_size = 8192

        # Create socket
        discover_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Allow several discovery sockets (one per interface) to share the
        # discovery port; each is pinned to its interface via SO_BINDTODEVICE.
        discover_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        bind_dev = self.bind_device or device_name
        if bind_dev:
            try:
                discover_socket.setsockopt(
                    socket.SOL_SOCKET,
                    socket.SO_BINDTODEVICE,
                    bind_dev.encode() + b"\0",
                )
            except OSError as e:
                logger.debug(
                    f"Cannot bind discovery socket to device {bind_dev}: {e}"
                )
        self.discovery_sockets.append(discover_socket)

        bind_ip = "" if os.name == "posix" else host_ip

        try:
            try:
                discover_socket.bind(
                    (bind_ip, self.StageLinQ_discovery_port)
                )  # bind socket to broadcast
            except Exception as e:
                # Cannot bind to socket, check if IP is correct and link is up
                logger.debug(
                    f"Cannot bind to IP socket: {host_ip} on port {self.StageLinQ_discovery_port}"
                )
                return PyStageLinQError.CANNOTBINDSOCKET
            discover_socket.setblocking(False)

            loop_timeout = time.time() + timeout

            logger.debug(
                f"Socket bound to IP {host_ip} and Port {self.StageLinQ_discovery_port} successfully. Starting to look for "
                f"discovery frames"
            )

            while self.get_loop_condition():
                data_available = select.select([discover_socket], [], [], 0)
                if data_available[0]:
                    data, addr = discover_socket.recvfrom(discover_buffer_size)
                    device_ip = addr[0]
                    discovery_frame = StageLinQDiscovery()

                    if PyStageLinQError.STAGELINQOK != discovery_frame.decode_frame(data):
                        # something went wrong
                        continue

                    if self.name == discovery_frame.device_name:
                        # Ourselves, ignore message
                        continue

                    if 0 == discovery_frame.Port:
                        # If port is 0 there are no services to request, and for our use an invalid device
                        continue

                    # External Device present, setting new timeout
                    loop_timeout = time.time() + timeout

                    # Check if we have already registered this device, and if so ignore it for now
                    device_registered = self.device_list.find_registered_device(
                        discovery_frame.get(), ip=device_ip
                    )
                    if device_registered is True:
                        # Re-announcement from a known device: refresh its
                        # liveness timestamp so the watchdog does not
                        # consider it lost while it is still announcing.
                        self.device_list.touch_device(discovery_frame.get(), ip=device_ip)
                        continue

                    logger.info(f"Found new StageLinq device at IP {device_ip}")
                    # Several interface loops can observe the same announcement
                    # concurrently; serialize registration so the device is
                    # registered exactly once. A registration failure must not
                    # kill this loop: the device re-announces periodically and
                    # the next announcement retries.
                    async with self._registration_lock:
                        if self.device_list.find_registered_device(
                            discovery_frame.get(), ip=device_ip
                        ) is True:
                            self.device_list.touch_device(discovery_frame.get(), ip=device_ip)
                            continue
                        try:
                            await self._register_new_device(discovery_frame, device_ip)
                        except Exception as e:
                            logger.warning(
                                f"Registering device at {device_ip} failed: {e}. "
                                f"Will retry on its next announcement."
                            )

                if time.time() > loop_timeout:
                    # No devices found within timeout. Keep listening so that a
                    # device that reappears (reboot, network hiccup) is re-discovered.
                    logger.info(
                        f"No discovery frames found on {host_ip} last {timeout} seconds."
                    )
                    loop_timeout = time.time() + timeout
                await asyncio.sleep(0.1)
        finally:
            if discover_socket in self.discovery_sockets:
                self.discovery_sockets.remove(discover_socket)
            discover_socket.close()

    async def _register_new_device(self, discovery_frame, ip):
        stagelinq_device = StageLinQService(
            ip,
            discovery_frame,
            self.OwnToken,
            None,
            service_lost_callback=self._on_service_lost,
        )
        service_tasks = await stagelinq_device.get_tasks()
        for task in service_tasks:
            self.tasks.add(task)
        self.device_list.register_device(stagelinq_device)
        stagelinq_device.last_seen = time.time()
        logging.debug(f"Device found! Name: {stagelinq_device.device_name}")
        try:
            await stagelinq_device.wait_for_services(timeout=5)
        except RuntimeError:
            # Device did not announce its services in time (e.g. still
            # bringing its network stack up after a cable replug).
            # Deregister and wind down; its next discovery announcement
            # triggers a fresh registration attempt.
            logger.warning(
                f"Device at {ip} did not announce services in time, "
                f"will retry on next announcement."
            )
            self.device_list.deregister_device(stagelinq_device)
            stagelinq_device._lost_notified = True  # suppress the loss callback
            stagelinq_device._loopcondition = False
            if stagelinq_device.writer is not None:
                try:
                    stagelinq_device.writer.close()
                except Exception:
                    pass
            return
        # Service announcements can arrive in several bursts; wait until the
        # list has been stable briefly so the callback sees all services.
        await stagelinq_device.wait_for_services_stable(stable_for=0.3, timeout=2.0)
        if self.new_device_found_callback is not None:
            self.new_device_found_callback(
                ip, discovery_frame, stagelinq_device.get_services()
            )

    def subscribe_to_statemap(
        self,
        state_map_service: EngineServices.ServiceHandle,
        subscription_list: dict,
        data_available_callback: Callable[[list[StageLinQStateMapData]], None] = None,
    ) -> None:
        """
        This function is used to subscribe to a statemap service provided by a StageLinQ device.
                :param state_map_service: This parameter is used to determine if
                :param subscription_list: list of serivces that the application wants to subscribe to
                :param data_available_callback: Callback for when data is available from StageLinQ device
        """
        if state_map_service.service != "StateMap":
            logger.warning(f'{state_map_service.service} is not of type "Statemap"')
            return PyStageLinQError.SERVICENOTRECOGNIZED

        # Defer task creation to avoid blocking the calling function
        asyncio.create_task(
            self._subscribe_to_statemap(
                state_map_service, subscription_list, data_available_callback
            )
        )
        return PyStageLinQError.STAGELINQOK

    async def _subscribe_to_statemap(
        self, state_map_service, subscription_list, data_available_callback
    ):
        state_map = EngineServices.StateMapSubscription(
            state_map_service, subscription_list, data_available_callback
        )
        await state_map.subscribe(self.OwnToken)

        self.tasks.add(state_map.get_task())
        logger.debug(f"Subscription to StateMap successful.")

    def subscribe_to_beatinfo(
        self,
        beat_info_service: EngineServices.ServiceHandle,
        data_available_callback: Callable[[EngineServices.BeatInfoData], None] = None,
    ) -> None:
        """
        Subscribe to the BeatInfo service provided by a StageLinQ device.
        :param beat_info_service: handle of the BeatInfo service
        :param data_available_callback: callback invoked with each decoded BeatInfoData frame
        """
        if beat_info_service.service != "BeatInfo":
            logger.warning(f'{beat_info_service.service} is not of type "BeatInfo"')
            return PyStageLinQError.SERVICENOTRECOGNIZED

        # Defer task creation to avoid blocking the calling function
        asyncio.create_task(
            self._subscribe_to_beatinfo(beat_info_service, data_available_callback)
        )
        return PyStageLinQError.STAGELINQOK

    async def _subscribe_to_beatinfo(self, beat_info_service, data_available_callback):
        beat_info = EngineServices.beatinfoSubscription(
            beat_info_service, data_available_callback
        )
        await beat_info.subscribe(self.OwnToken)

        self.tasks.add(beat_info.get_task())
        logger.debug("Subscription to BeatInfo successful, sending start flag.")

        await beat_info.start()

    def subscribe_to_filetransfer(
        self,
        file_transfer_service: EngineServices.ServiceHandle,
    ) -> FileTransfer.FileTransferSubscription:
        """
        Connect to the FileTransfer service provided by a StageLinQ device.
        :param file_transfer_service: handle of the FileTransfer service
        :return: the FileTransferSubscription, ready for get_sources()/download_file()
        """
        if file_transfer_service.service != "FileTransfer":
            logger.warning(
                f'{file_transfer_service.service} is not of type "FileTransfer"'
            )
            return PyStageLinQError.SERVICENOTRECOGNIZED

        ft = FileTransfer.FileTransferSubscription(file_transfer_service)
        asyncio.create_task(ft.subscribe(self.OwnToken))
        return ft

    async def _start_stagelinq(self, standalone=False):
        # Start the initial tasks of the library
        self.tasks.add(asyncio.create_task(self._periodic_announcement()))

        # wait for discovery message to be send on all interfaces
        while not self.network_interface.send_desc_on_all_if():
            await asyncio.sleep(0.1)

        self.tasks.add(asyncio.create_task(self._py_stagelinq_strapper()))
        self.tasks.add(asyncio.create_task(self._device_watchdog()))

        if standalone:
            await self._wait_for_exit()

    async def _wait_for_exit(self):
        while self.get_loop_condition():
            for task in self.tasks.copy():
                if task.done():
                    if task.exception() is not None:
                        logger.warning(
                            f"Exception: {task.exception()} occured in task: {task.get_coro()}, stopping "
                            f"PyStageLinQ."
                        )
                        logger.debug(f"Stacktrace to error: {task.print_stack()}")
                        self.stop()
                        raise task.exception()
                    return
            await asyncio.sleep(1)

    def _stop_all_tasks(self):
        logger.info(f"Stop all PyStageLinQ AsyncIO tasks requested")
        for task in self.tasks.copy():
            task.cancel()

    async def _periodic_announcement(self):
        while self.get_loop_condition():
            self._announce_self()
            await asyncio.sleep(0.5)

    async def _py_stagelinq_strapper(self):
        strapper_tasks = set()
        logger.info(
            f"Looking for discovery frames on {len(self.network_interface.target_interfaces)} IP addresses:"
        )

        for interface in self.network_interface.target_interfaces:
            logger.info(f"{interface.addr_str}")
            strapper_tasks.add(
                asyncio.create_task(
                    self._discover_stagelinq_device(
                        interface.addr_str, timeout=2, device_name=interface.name
                    )
                )
            )

        while self.get_loop_condition():
            all_tasks_done = True
            for task in strapper_tasks.copy():
                all_tasks_done = all_tasks_done and task.done()
                if task.done():
                    if task.exception() is not None:
                        raise task.exception()

            if all_tasks_done:
                logger.debug("Timeout occurred on all interfaces.")
                return
            await asyncio.sleep(1)

    def _check_stale_devices(self) -> None:
        """Mark registered devices as lost when their discovery announcements
        have stopped arriving (e.g. cable pulled). The half-open TCP service
        connection is closed so its receive loop winds down too."""
        for service in self.device_list.stale_devices(self.DEVICE_LOST_TIMEOUT_S):
            logger.info(
                f"No discovery announcements from {service.device_name} at {service.Ip} "
                f"for over {self.DEVICE_LOST_TIMEOUT_S}s, considering device lost."
            )
            service._loopcondition = False
            if getattr(service, "writer", None) is not None:
                try:
                    service.writer.close()
                except Exception:
                    pass
            self._on_service_lost(service)

    async def _device_watchdog(self) -> None:
        while self.get_loop_condition():
            self._check_stale_devices()
            await asyncio.sleep(self.WATCHDOG_INTERVAL_S)

    def _on_service_lost(self, service: StageLinQService) -> None:
        """Called when the connection to a device is lost: deregister it so that
        its next discovery announcement registers it again (reconnect).

        Idempotent: the watchdog and a late socket error can both detect the
        same loss, but the callback must fire only once per registration."""
        if getattr(service, "_lost_notified", False) is True:
            return
        service._lost_notified = True
        if not self.device_list.deregister_device(service):
            return  # never registered (e.g. failed connect): nothing to report
        logger.info(
            f"Lost connection to StageLinq device {service.device_name} at {service.Ip}. "
            f"It will be re-discovered if it reappears."
        )
        if self.device_lost_callback is not None:
            self.device_lost_callback(service.Ip)

    def stop(self):
        self._loopcondition = False
        self._stop_all_tasks()
        for sock in self.discovery_sockets.copy():
            try:
                sock.close()
            except Exception:
                pass
        self.discovery_sockets.clear()
        self._stop()

    def __del__(self):
        self._stop_all_tasks()
        self._stop()
