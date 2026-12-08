import pytest
import PyStageLinQ.PyStageLinQ
from PyStageLinQ.ErrorCodes import *
from unittest.mock import AsyncMock, Mock, MagicMock

import random
import asyncio
import time
import warnings

name = "unittest"


@pytest.fixture()
def dummy_ip():
    return ".".join(map(str, (random.randint(0, 255) for _ in range(4))))


@pytest.fixture()
def dummy_port():
    return random.randint(1, 65535)


@pytest.fixture()
def dummy_socket():
    return MagicMock()


@pytest.fixture()
def dummy_PyStageLinQ_network_interface():
    return MagicMock()


@pytest.fixture()
def dummy_pystagelinq(dummy_ip, monkeypatch, dummy_PyStageLinQ_network_interface):
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ,
        "PyStageLinQ_network_interface",
        dummy_PyStageLinQ_network_interface,
    )
    return PyStageLinQ.PyStageLinQ.PyStageLinQ(None, name=name, ip=dummy_ip)


@pytest.fixture(autouse=True)
def ensure_cleanup(dummy_socket):
    """Ensure that everything is cleaned up between tests."""
    yield

    # Force garbage collection to trigger __del__ if necessary
    import gc

    gc.collect()


def test_init_values(dummy_pystagelinq, dummy_ip, dummy_PyStageLinQ_network_interface):
    assert dummy_pystagelinq.REQUESTSERVICEPORT == 0
    assert dummy_pystagelinq._loopcondition is True
    assert dummy_pystagelinq.name == name
    assert dummy_pystagelinq.OwnToken.get_token() != 0
    assert dummy_pystagelinq.discovery_info.Token is dummy_pystagelinq.OwnToken
    assert dummy_pystagelinq.discovery_info.DeviceName == name
    assert dummy_pystagelinq.discovery_info.ConnectionType == "DISCOVERER_HOWDY_"
    assert dummy_pystagelinq.discovery_info.SwName == "Python"
    assert dummy_pystagelinq.discovery_info.SwVersion == "0.0.1"
    assert (
        dummy_pystagelinq.discovery_info.ReqServicePort
        == dummy_pystagelinq.REQUESTSERVICEPORT
    )

    assert (
        type(dummy_pystagelinq.device_list) is PyStageLinQ.PyStageLinQ.Device.DeviceList
    )
    dummy_PyStageLinQ_network_interface.assert_called_once_with(dummy_ip)

    assert dummy_pystagelinq.tasks == set()

    assert dummy_pystagelinq.active_services == []

    assert dummy_pystagelinq.new_device_found_callback is None


def test_start_standalone(dummy_pystagelinq, monkeypatch):
    run_mock = Mock()
    start_stagelinq_mock = Mock()

    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "run", run_mock)
    monkeypatch.setattr(dummy_pystagelinq, "_start_stagelinq", start_stagelinq_mock)

    dummy_pystagelinq.start_standalone()

    start_stagelinq_mock.assert_called_once_with(standalone=True)
    run_mock.assert_called_once_with(start_stagelinq_mock(standalone=True))


@pytest.mark.asyncio
async def test_start(dummy_pystagelinq, monkeypatch):
    started = asyncio.Event()

    async def fake_start(standalone=False):
        started.set()

    monkeypatch.setattr(dummy_pystagelinq, "_start_stagelinq", fake_start)

    task = dummy_pystagelinq.start()

    assert task in dummy_pystagelinq.tasks
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()


def test_internal_stop(dummy_pystagelinq, monkeypatch):
    network_interface_mock = Mock()
    dummy_discovery = PyStageLinQ.PyStageLinQ.StageLinQDiscovery()

    monkeypatch.setattr(dummy_pystagelinq, "network_interface", network_interface_mock)

    dummy_pystagelinq._stop()

    network_interface_mock.send_discovery_frame.assert_called_once_with(
        dummy_discovery.encode_frame(
            PyStageLinQ.PyStageLinQ.StageLinQDiscoveryData(
                Token=dummy_pystagelinq.OwnToken,
                DeviceName=dummy_pystagelinq.name,
                ConnectionType="DISCOVERER_EXIT_",
                SwName="Python",
                SwVersion="0.0.1",
                ReqServicePort=dummy_pystagelinq.REQUESTSERVICEPORT,
            )
        )
    )


def test_announce_self(dummy_pystagelinq, monkeypatch):
    network_interface_mock = Mock()
    dummy_discovery = PyStageLinQ.PyStageLinQ.StageLinQDiscovery()

    monkeypatch.setattr(dummy_pystagelinq, "network_interface", network_interface_mock)

    dummy_pystagelinq._announce_self()

    network_interface_mock.send_discovery_frame.assert_called_once_with(
        dummy_discovery.encode_frame(dummy_pystagelinq.discovery_info)
    )


@pytest.mark.asyncio
async def test_discover_stagelinq_device_bind_error(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    dummy_socket.socket.return_value.bind.side_effect = Exception()

    assert (
        await dummy_pystagelinq._discover_stagelinq_device(dummy_ip)
        == PyStageLinQError.CANNOTBINDSOCKET
    )


def test_get_loop_condition(dummy_pystagelinq):
    assert dummy_pystagelinq.get_loop_condition() is True

    dummy_pystagelinq._loopcondition = False

    assert dummy_pystagelinq.get_loop_condition() is False


@pytest.mark.asyncio
async def test_discover_stagelinq_check_initialization(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    get_loop_condition_mock = Mock(side_effect=[False])
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    stop_mock = MagicMock()
    monkeypatch.setattr(dummy_pystagelinq, "__del__", stop_mock)

    await dummy_pystagelinq._discover_stagelinq_device(dummy_ip)

    dummy_socket.socket.assert_called_once_with(
        dummy_socket.AF_INET, dummy_socket.SOCK_DGRAM
    )
    dummy_socket.socket.return_value.bind.assert_called_once_with(
        ("", dummy_pystagelinq.StageLinQ_discovery_port)
    )
    dummy_socket.socket.return_value.setblocking.assert_called_once_with(False)


@pytest.mark.asyncio
async def test_discover_stagelinq_timeout(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    select_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "select", select_mock)

    time_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "time", time_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, True, False]
    time_mock.time.side_effect = [0, 11, 12, 13]
    select_mock.select.side_effect = [[False], [False]]

    # After a discovery timeout the loop must keep listening (so a device that
    # reappears is re-discovered) instead of returning DISCOVERYTIMEOUT.
    assert await dummy_pystagelinq._discover_stagelinq_device(dummy_ip) is None

    assert select_mock.select.call_count == 2
    select_mock.select.assert_called_with(
        [dummy_socket.socket.return_value], [], [], 0
    )
    assert time_mock.time.call_count == 4
    dummy_socket.socket.return_value.close.assert_called_once_with()


@pytest.mark.asyncio
async def test_discover_stagelinq_bad_frame(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    select_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "select", select_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    decode_frame_mock = Mock()
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.StageLinQDiscovery, "decode_frame", decode_frame_mock
    )

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, False]
    select_mock.select.side_effect = [[True]]
    dummy_socket.socket.return_value.recvfrom.side_effect = [
        [None, [dummy_ip, dummy_port]]
    ]
    decode_frame_mock.side_effect = [PyStageLinQError.INVALIDFRAME]

    assert await dummy_pystagelinq._discover_stagelinq_device(dummy_ip) is None

    select_mock.select.assert_called_once_with(
        [dummy_socket.socket.return_value], [], [], 0
    )
    decode_frame_mock.assert_called_once_with(None)


@pytest.mark.asyncio
async def test_discover_stagelinq_bad_port(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    select_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "select", select_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    time_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "time", time_mock)

    class discovery_dummy:
        decode_frame = Mock(side_effect=[PyStageLinQError.STAGELINQOK])
        device_name = "Not Python"
        get = Mock()
        Port = 0

    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "StageLinQDiscovery", discovery_dummy)

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, False]
    select_mock.select.side_effect = [[True]]
    dummy_socket.socket.return_value.recvfrom.side_effect = [[None, [dummy_ip, 0]]]
    time_mock.time.side_effect = [0, 5, 11]

    assert await dummy_pystagelinq._discover_stagelinq_device(dummy_ip) is None

    assert time_mock.time.call_count == 1


@pytest.mark.asyncio
async def test_discover_stagelinq_self_name(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket, dummy_port
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    select_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "select", select_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    time_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "time", time_mock)

    class discovery_dummy:
        decode_frame = Mock(side_effect=[PyStageLinQError.STAGELINQOK])
        get = Mock()
        Port = dummy_port
        device_name = name

    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "StageLinQDiscovery", discovery_dummy)

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, False]
    select_mock.select.side_effect = [[True]]
    dummy_socket.socket.return_value.recvfrom.side_effect = [[None, [dummy_ip, 0]]]
    time_mock.time.side_effect = [0, 5, 11]

    assert await dummy_pystagelinq._discover_stagelinq_device(dummy_ip) is None

    assert time_mock.time.call_count == 1


@pytest.mark.asyncio
async def test_discover_stagelinq_device_registered(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket, dummy_port
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    select_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "select", select_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    time_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "time", time_mock)

    class discovery_dummy:
        decode_frame = Mock(side_effect=[PyStageLinQError.STAGELINQOK])
        get = Mock()
        Port = dummy_port
        device_name = "AAAA"

    stagelinq_discovery_mock = discovery_dummy()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "StageLinQDiscovery", discovery_dummy)

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, False]
    select_mock.select.side_effect = [[True]]
    dummy_socket.socket.return_value.recvfrom.side_effect = [[None, [dummy_ip, 0]]]
    time_mock.time.side_effect = [0, 5, 11]

    dummy_pystagelinq.device_list = MagicMock()
    dummy_pystagelinq.device_list.find_registered_device.side_effect = [True]

    assert await dummy_pystagelinq._discover_stagelinq_device(dummy_ip) is None

    assert time_mock.time.call_count == 2
    dummy_pystagelinq.device_list.find_registered_device.assert_called_once_with(
        stagelinq_discovery_mock.get(), ip=dummy_ip
    )


@pytest.mark.asyncio
async def test_discover_stagelinq(
    dummy_pystagelinq, monkeypatch, dummy_ip, dummy_socket, dummy_port
):
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    select_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "select", select_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    time_mock = MagicMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "time", time_mock)

    register_device_mock = AsyncMock()
    monkeypatch.setattr(dummy_pystagelinq, "_register_new_device", register_device_mock)

    class discovery_dummy:
        decode_frame = Mock(side_effect=[PyStageLinQError.STAGELINQOK])
        get = Mock()
        Port = dummy_port
        device_name = "AAAA"

    stagelinq_discovery_mock = discovery_dummy()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "StageLinQDiscovery", discovery_dummy)

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, False]
    select_mock.select.side_effect = [[True]]
    dummy_socket.socket.return_value.recvfrom.side_effect = [[None, [dummy_ip, 0]]]
    time_mock.time.side_effect = [0, 5, 11]

    dummy_pystagelinq.device_list = MagicMock()
    dummy_pystagelinq.device_list.find_registered_device.side_effect = [False, False]

    assert await dummy_pystagelinq._discover_stagelinq_device(dummy_ip) is None

    assert time_mock.time.call_count == 3
    register_device_mock.assert_called_once()


@pytest.mark.asyncio
async def test_register_new_device(dummy_pystagelinq, monkeypatch, dummy_ip):
    class stagelinq_service_dummy:
        def __init__(self, A, B, C, D, **kwargs):
            assert A == dummy_ip
            assert B == "BBBB"
            assert C == dummy_pystagelinq.OwnToken
            assert D is None
            self.device_name = "UnitTest"

        get_tasks = AsyncMock()
        wait_for_services = AsyncMock()
        wait_for_services_stable = AsyncMock()

    service_mock = stagelinq_service_dummy(
        dummy_ip, "BBBB", dummy_pystagelinq.OwnToken, None
    )

    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ, "StageLinQService", stagelinq_service_dummy
    )

    await dummy_pystagelinq._register_new_device("BBBB", dummy_ip)

    service_mock.get_tasks.assert_called_once_with()
    service_mock.wait_for_services.assert_called_once_with(timeout=5)


@pytest.mark.asyncio
async def test_register_new_task(dummy_pystagelinq, monkeypatch, dummy_ip):
    class stagelinq_service_dummy:
        def __init__(self, A, B, C, D, **kwargs):
            assert A == dummy_ip
            assert B == "BBBB"
            assert C == dummy_pystagelinq.OwnToken
            assert D is None
            self.device_name = "UnitTest"

        get_tasks = AsyncMock()
        wait_for_services = AsyncMock()
        wait_for_services_stable = AsyncMock()

    service_mock = stagelinq_service_dummy(
        dummy_ip, "BBBB", dummy_pystagelinq.OwnToken, None
    )

    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ, "StageLinQService", stagelinq_service_dummy
    )

    dummy_task = [MagicMock(), MagicMock()]

    service_mock.get_tasks.side_effect = [dummy_task]

    await dummy_pystagelinq._register_new_device("BBBB", dummy_ip)

    service_mock.get_tasks.assert_called_once_with()
    service_mock.wait_for_services.assert_called_once_with(timeout=5)

    assert dummy_pystagelinq.tasks.difference(dummy_task) == set()


@pytest.mark.asyncio
async def test_register_callback(dummy_pystagelinq, monkeypatch, dummy_ip):
    class stagelinq_service_dummy:
        def __init__(self, A, B, C, D, **kwargs):
            assert A == dummy_ip
            assert B == "BBBB"
            assert C == dummy_pystagelinq.OwnToken
            assert D is None
            self.device_name = "UnitTest"

        get_tasks = AsyncMock()
        wait_for_services = AsyncMock()
        wait_for_services_stable = AsyncMock()
        get_services = Mock()

    service_mock = stagelinq_service_dummy(
        dummy_ip, "BBBB", dummy_pystagelinq.OwnToken, None
    )

    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ, "StageLinQService", stagelinq_service_dummy
    )

    callback_mock = Mock()
    dummy_pystagelinq.new_device_found_callback = callback_mock

    await dummy_pystagelinq._register_new_device("BBBB", dummy_ip)

    service_mock.get_tasks.assert_called_once_with()
    service_mock.wait_for_services.assert_called_once_with(timeout=5)

    service_mock.get_services.assert_called_once_with()
    callback_mock.assert_called_once_with(dummy_ip, "BBBB", service_mock.get_services())


def test_subscribe_to_statemap_wrong_service(dummy_pystagelinq, monkeypatch):
    state_map_service_dummy = PyStageLinQ.PyStageLinQ.EngineServices.ServiceHandle(
        service="AAAA", device=None, ip=None, port=None
    )

    assert (
        dummy_pystagelinq.subscribe_to_statemap(state_map_service_dummy, dict())
        == PyStageLinQError.SERVICENOTRECOGNIZED
    )


def test_subscribe_to_statemap(dummy_pystagelinq, monkeypatch, dummy_ip, dummy_port):
    state_map_service_dummy = PyStageLinQ.PyStageLinQ.EngineServices.ServiceHandle(
        service="StateMap", device="BBBB", ip=dummy_ip, port=dummy_port
    )

    create_task_mock = Mock()
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.asyncio, "create_task", create_task_mock
    )

    subscribe_to_statemap_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_subscribe_to_statemap", subscribe_to_statemap_mock
    )

    subscription_list_dummy = {"AAAA": "aaaa", "BBBB": "bbbb"}

    assert (
        dummy_pystagelinq.subscribe_to_statemap(
            state_map_service_dummy, subscription_list_dummy
        )
        == PyStageLinQError.STAGELINQOK
    )

    subscribe_to_statemap_mock.assert_called_once_with(
        state_map_service_dummy, subscription_list_dummy, None
    )


@pytest.mark.asyncio
async def test_subscripe_to_statemap(dummy_pystagelinq, monkeypatch):
    def callback_dummy():
        pass

    state_map_service_dummy = "AAAA"
    subscription_list_dummy = "BBBB"

    class state_map_subscription_dummy:
        def __init__(self, A, B, C):
            assert A == state_map_service_dummy
            assert B == subscription_list_dummy
            assert C == callback_dummy

        subscribe = AsyncMock()
        get_task = Mock()

    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.EngineServices,
        "StateMapSubscription",
        state_map_subscription_dummy,
    )

    state_map_dummy = state_map_subscription_dummy(
        state_map_service_dummy, subscription_list_dummy, callback_dummy
    )

    await dummy_pystagelinq._subscribe_to_statemap(
        state_map_service_dummy, subscription_list_dummy, callback_dummy
    )

    state_map_dummy.subscribe.assert_awaited_once_with(dummy_pystagelinq.OwnToken)
    state_map_dummy.get_task.assert_called_once_with()
    assert dummy_pystagelinq.tasks.pop() == state_map_dummy.get_task()


@pytest.mark.asyncio
async def test_start_stagelinq(dummy_pystagelinq, monkeypatch):
    create_task_mock = Mock()
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.asyncio, "create_task", create_task_mock
    )

    _periodic_announcement_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_periodic_announcement", _periodic_announcement_mock
    )

    _py_stagelinq_strapper_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_py_stagelinq_strapper", _py_stagelinq_strapper_mock
    )

    _device_watchdog_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_device_watchdog", _device_watchdog_mock
    )

    await dummy_pystagelinq._start_stagelinq()

    assert create_task_mock.call_count == 3
    create_task_mock.assert_any_call(_periodic_announcement_mock.return_value)
    create_task_mock.assert_any_call(_py_stagelinq_strapper_mock.return_value)
    create_task_mock.assert_any_call(_device_watchdog_mock.return_value)


@pytest.mark.asyncio
async def test_start_stagelinq_disc_msg_not_sent(
    dummy_pystagelinq, monkeypatch, dummy_PyStageLinQ_network_interface
):
    create_task_mock = Mock()
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.asyncio, "create_task", create_task_mock
    )

    _periodic_announcement_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_periodic_announcement", _periodic_announcement_mock
    )

    _py_stagelinq_strapper_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_py_stagelinq_strapper", _py_stagelinq_strapper_mock
    )

    dummy_pystagelinq.network_interface.send_desc_on_all_if = MagicMock(
        side_effect=[False, False, True]
    )

    await dummy_pystagelinq._start_stagelinq()

    assert dummy_pystagelinq.network_interface.send_desc_on_all_if.call_count == 3


@pytest.mark.asyncio
async def test_start_stagelinq_standalone(dummy_pystagelinq, monkeypatch):
    create_task_mock = Mock()
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.asyncio, "create_task", create_task_mock
    )

    _periodic_announcement_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_periodic_announcement", _periodic_announcement_mock
    )

    _py_stagelinq_strapper_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_py_stagelinq_strapper", _py_stagelinq_strapper_mock
    )

    _device_watchdog_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_device_watchdog", _device_watchdog_mock
    )

    wait_for_exit_mock = AsyncMock()
    monkeypatch.setattr(dummy_pystagelinq, "_wait_for_exit", wait_for_exit_mock)

    await dummy_pystagelinq._start_stagelinq(standalone=True)

    assert create_task_mock.call_count == 3
    create_task_mock.assert_any_call(_periodic_announcement_mock.return_value)
    create_task_mock.assert_any_call(_py_stagelinq_strapper_mock.return_value)
    create_task_mock.assert_any_call(_device_watchdog_mock.return_value)
    wait_for_exit_mock.assert_called_once_with()


@pytest.mark.asyncio
async def test_wait_for_exit_no_tasks(dummy_pystagelinq, monkeypatch):
    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    get_loop_condition_mock.side_effect = [True, False]

    await dummy_pystagelinq._wait_for_exit()


@pytest.mark.asyncio
async def test_wait_for_exit_no_tasks(dummy_pystagelinq, monkeypatch):
    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    get_loop_condition_mock.side_effect = [True, False]

    await dummy_pystagelinq._wait_for_exit()

    sleep_mock.assert_called_with(1)
    assert get_loop_condition_mock.call_count == 2


@pytest.mark.asyncio
async def test_wait_for_exit_task_not_done(dummy_pystagelinq, monkeypatch):
    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    tasks_mock = MagicMock()
    monkeypatch.setattr(dummy_pystagelinq, "tasks", tasks_mock)

    task_mock = MagicMock()

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    tasks_mock.copy.side_effect = [[task_mock]]
    get_loop_condition_mock.side_effect = [True, False]
    task_mock.done.side_effect = [False]

    await dummy_pystagelinq._wait_for_exit()

    sleep_mock.assert_called_with(1)
    assert get_loop_condition_mock.call_count == 2
    tasks_mock.copy.assert_called_once_with()
    task_mock.done.assert_called_once_with()


@pytest.mark.asyncio
async def test_wait_for_exit_task_done(dummy_pystagelinq, monkeypatch):
    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    tasks_mock = MagicMock()
    monkeypatch.setattr(dummy_pystagelinq, "tasks", tasks_mock)

    task_mock = MagicMock()

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    tasks_mock.copy.side_effect = [[task_mock], []]
    get_loop_condition_mock.side_effect = [True, False]
    task_mock.done.side_effect = [True]
    task_mock.exception.side_effect = [None]

    await dummy_pystagelinq._wait_for_exit()

    assert get_loop_condition_mock.call_count == 1
    tasks_mock.copy.assert_called_once_with()
    task_mock.done.assert_called_once_with()
    task_mock.exception.assert_called_once_with()


@pytest.mark.asyncio
async def test_wait_for_exit_task_exception(
    dummy_pystagelinq, monkeypatch, dummy_socket
):
    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    tasks_mock = MagicMock()
    monkeypatch.setattr(dummy_pystagelinq, "tasks", tasks_mock)

    task_mock = MagicMock()

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", dummy_socket)

    tasks_mock.copy.side_effect = [[task_mock], []]
    get_loop_condition_mock.side_effect = [True, False]
    task_mock.done.side_effect = [True]
    # An error as obscure as possible is picket to avoid false positives.
    task_mock.exception.return_value = NotImplementedError
    task_mock.get_coro.return_value = "error task"

    with pytest.raises(NotImplementedError) as exception:
        await dummy_pystagelinq._wait_for_exit()

    assert get_loop_condition_mock.call_count == 1
    assert tasks_mock.copy.call_count == 2
    task_mock.done.assert_called_once_with()
    assert task_mock.exception.call_count == 3
    assert exception.type is NotImplementedError


@pytest.mark.asyncio
async def test_stop_all_tasks(dummy_pystagelinq, monkeypatch):
    tasks_mock = MagicMock()
    monkeypatch.setattr(dummy_pystagelinq, "tasks", tasks_mock)

    task_mock = MagicMock()
    tasks_mock.copy.side_effect = [[task_mock]]

    dummy_pystagelinq._stop_all_tasks()

    tasks_mock.copy.assert_called_once_with()
    task_mock.cancel.assert_called_once_with()


@pytest.mark.asyncio
async def test_periodic_announcement(dummy_pystagelinq, monkeypatch):
    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )
    get_loop_condition_mock.side_effect = [True, False]

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    announce_self_mock = Mock()
    monkeypatch.setattr(dummy_pystagelinq, "_announce_self", announce_self_mock)

    await dummy_pystagelinq._periodic_announcement()

    assert get_loop_condition_mock.call_count == 2
    announce_self_mock.assert_called_once_with()
    sleep_mock.assert_called_once_with(0.5)


@pytest.mark.asyncio
async def test_py_stagelinq_strapper(dummy_pystagelinq, monkeypatch):
    discover_device_mock = AsyncMock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_discover_stagelinq_device", discover_device_mock
    )
    monkeypatch.setattr(
        dummy_pystagelinq.network_interface,
        "target_interfaces",
        [PyStageLinQ.PyStageLinQ.PyStageLinQ_interface_info("", 0, 0, "", 0, "", 0)],
    )

    await dummy_pystagelinq._py_stagelinq_strapper()

    discover_device_mock.assert_called_once_with("", timeout=2, device_name="")


@pytest.mark.asyncio
async def test_py_stagelinq_strapper_loop_condition_false(
    dummy_pystagelinq, monkeypatch
):
    get_loop_condition_mock = Mock(side_effect=[False])
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )
    discover_device_mock = AsyncMock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_discover_stagelinq_device", discover_device_mock
    )
    monkeypatch.setattr(
        dummy_pystagelinq.network_interface,
        "target_interfaces",
        [PyStageLinQ.PyStageLinQ.PyStageLinQ_interface_info("", 0, 0, "", 0, "", 0)],
    )

    await dummy_pystagelinq._py_stagelinq_strapper()

    discover_device_mock.assert_called_once_with("", timeout=2, device_name="")


@pytest.mark.asyncio
async def test_py_stagelinq_strapper_task_exception(
    dummy_pystagelinq, monkeypatch, dummy_ip
):

    asyncio_create_task_mock = MagicMock()

    asyncio_create_task_mock.return_value = asyncio_create_task_mock

    asyncio_create_task_mock.done.return_value = True
    asyncio_create_task_mock.exception.return_value = RuntimeError

    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ.asyncio, "create_task", asyncio_create_task_mock
    )

    get_loop_condition_mock = Mock()
    monkeypatch.setattr(
        dummy_pystagelinq, "get_loop_condition", get_loop_condition_mock
    )

    sleep_mock = AsyncMock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "sleep", sleep_mock)

    discover_device_mock = MagicMock()
    monkeypatch.setattr(
        dummy_pystagelinq, "_discover_stagelinq_device", discover_device_mock
    )
    monkeypatch.setattr(
        dummy_pystagelinq.network_interface,
        "target_interfaces",
        [PyStageLinQ.PyStageLinQ.PyStageLinQ_interface_info("", 0, 0, "", 0, "", 0)],
    )

    get_loop_condition_mock.side_effect = [True, False]

    with pytest.raises(RuntimeError) as exception:
        await dummy_pystagelinq._py_stagelinq_strapper()
    assert get_loop_condition_mock.call_count == 1

    assert exception.type is RuntimeError


def test_stop(dummy_pystagelinq, monkeypatch):
    stop_mock = Mock()

    monkeypatch.setattr(dummy_pystagelinq, "_stop", stop_mock)

    dummy_pystagelinq.stop()

    stop_mock.assert_called_once_with()


def test__stop_fail_to_send(dummy_pystagelinq, monkeypatch):
    send_discovery_frame_mock = Mock(side_effect=Exception())

    monkeypatch.setattr(
        dummy_pystagelinq.network_interface,
        "send_discovery_frame",
        send_discovery_frame_mock,
    )

    with pytest.raises(Exception) as exception:
        dummy_pystagelinq._stop()

    assert exception.type is Exception


def test___del__(dummy_pystagelinq, monkeypatch):
    stop_mock = MagicMock()
    stop_all_tasks_mock = MagicMock()

    monkeypatch.setattr(dummy_pystagelinq, "_stop", stop_mock)
    monkeypatch.setattr(dummy_pystagelinq, "_stop_all_tasks", stop_all_tasks_mock)

    dummy_pystagelinq.__del__()

    stop_mock.assert_called_once_with()
    stop_all_tasks_mock.assert_called_once_with()


@pytest.mark.asyncio
async def test_start_schedules_startup_coroutine(dummy_pystagelinq, monkeypatch):
    # Repro of the asyncio-mode no-op: start() must actually schedule
    # _start_stagelinq() instead of creating a never-awaited coroutine.
    started = asyncio.Event()

    async def fake_start(standalone=False):
        started.set()

    monkeypatch.setattr(dummy_pystagelinq, "_start_stagelinq", fake_start)

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        task = dummy_pystagelinq.start()

    assert task in dummy_pystagelinq.tasks
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()


def test_on_service_lost_deregisters_device(dummy_pystagelinq):
    service = Mock()
    service.device_name = "PRIME2"
    service.Port = 1234
    dummy_pystagelinq.device_list.device_list.append(service)

    dummy_pystagelinq._on_service_lost(service)

    assert dummy_pystagelinq.device_list.device_list == []


def test_stop_cancels_tasks_and_closes_discovery_sockets(dummy_pystagelinq, monkeypatch):
    stop_mock = Mock()
    monkeypatch.setattr(dummy_pystagelinq, "_stop", stop_mock)

    task = Mock()
    dummy_pystagelinq.tasks.add(task)
    sock = Mock()
    dummy_pystagelinq.discovery_sockets.append(sock)

    dummy_pystagelinq.stop()

    assert dummy_pystagelinq.get_loop_condition() is False
    task.cancel.assert_called_once_with()
    sock.close.assert_called_once_with()
    assert dummy_pystagelinq.discovery_sockets == []
    stop_mock.assert_called_once_with()


def test_subscribe_to_beatinfo_wrong_service(dummy_pystagelinq, monkeypatch):
    import PyStageLinQ.EngineServices

    handle = PyStageLinQ.EngineServices.ServiceHandle(
        device="PRIME2", ip="1.2.3.4", service="StateMap", port=1234
    )
    assert (
        dummy_pystagelinq.subscribe_to_beatinfo(handle, None)
        == PyStageLinQError.SERVICENOTRECOGNIZED
    )


def test_subscribe_to_beatinfo(dummy_pystagelinq, monkeypatch, dummy_ip, dummy_port):
    import PyStageLinQ.EngineServices

    create_task_mock = Mock()
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ.asyncio, "create_task", create_task_mock)

    handle = PyStageLinQ.EngineServices.ServiceHandle(
        device="PRIME2", ip=dummy_ip, service="BeatInfo", port=dummy_port
    )
    assert dummy_pystagelinq.subscribe_to_beatinfo(handle, None) == PyStageLinQError.STAGELINQOK
    create_task_mock.assert_called_once()


def test_on_service_lost_calls_device_lost_callback(dummy_pystagelinq):
    lost = Mock()
    dummy_pystagelinq.device_lost_callback = lost

    service = Mock()
    service.device_name = "PRIME2"
    service.Port = 1234
    service.Ip = "10.0.0.5"
    dummy_pystagelinq.device_list.device_list.append(service)

    dummy_pystagelinq._on_service_lost(service)

    assert dummy_pystagelinq.device_list.device_list == []
    lost.assert_called_once_with("10.0.0.5")


def test_bind_device_stored(dummy_PyStageLinQ_network_interface):
    p = PyStageLinQ.PyStageLinQ.PyStageLinQ(None, name=name, bind_device="lo")
    assert p.bind_device == "lo"


def test_discovery_socket_pinned_to_bind_device(monkeypatch, dummy_PyStageLinQ_network_interface):
    import socket as real_socket
    from types import SimpleNamespace

    p = PyStageLinQ.PyStageLinQ.PyStageLinQ(None, name=name, bind_device="lo")

    mock_sock = MagicMock()
    fake_socket_ns = SimpleNamespace(
        socket=lambda *a, **k: mock_sock,
        AF_INET=real_socket.AF_INET,
        SOCK_DGRAM=real_socket.SOCK_DGRAM,
        SOL_SOCKET=real_socket.SOL_SOCKET,
        SO_REUSEADDR=real_socket.SO_REUSEADDR,
        SO_BINDTODEVICE=real_socket.SO_BINDTODEVICE,
    )
    # patch only the library module's namespace so asyncio keeps a real socket
    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "socket", fake_socket_ns)
    monkeypatch.setattr(
        PyStageLinQ.PyStageLinQ, "select",
        SimpleNamespace(select=lambda *a, **k: ([], [], [])),
    )

    async def run_once():
        task = asyncio.create_task(
            p._discover_stagelinq_device("127.0.0.1", timeout=0.05, device_name="eth9")
        )
        await asyncio.sleep(0.2)
        p._loopcondition = False
        await task

    asyncio.run(run_once())

    sockopts = [c.args for c in mock_sock.setsockopt.call_args_list]
    # explicit bind_device wins over the per-interface device name
    assert (real_socket.SOL_SOCKET, real_socket.SO_BINDTODEVICE, b"lo\0") in sockopts
    assert (real_socket.SOL_SOCKET, real_socket.SO_REUSEADDR, 1) in sockopts

def test_on_service_lost_fires_callback_only_once(dummy_pystagelinq):
    lost = Mock()
    dummy_pystagelinq.device_lost_callback = lost
    service = Mock()
    service.device_name = "PRIME2"
    service.Port = 1234
    service.Ip = "10.0.0.5"
    service._lost_notified = False
    dummy_pystagelinq.device_list.device_list.append(service)

    dummy_pystagelinq._on_service_lost(service)
    dummy_pystagelinq._on_service_lost(service)

    lost.assert_called_once_with("10.0.0.5")
    assert dummy_pystagelinq.device_list.device_list == []


def test_check_stale_devices_marks_silent_device_lost(dummy_pystagelinq):
    lost = Mock()
    dummy_pystagelinq.device_lost_callback = lost
    stale = Mock()
    stale.device_name = "PRIME2"
    stale.Port = 1234
    stale.Ip = "10.0.0.5"
    stale._lost_notified = False
    stale.last_seen = time.time() - dummy_pystagelinq.DEVICE_LOST_TIMEOUT_S - 1
    fresh = Mock()
    fresh.device_name = "SC5000"
    fresh.Port = 4321
    fresh.Ip = "10.0.0.6"
    fresh._lost_notified = False
    fresh.last_seen = time.time()
    dummy_pystagelinq.device_list.device_list.extend([stale, fresh])

    dummy_pystagelinq._check_stale_devices()

    lost.assert_called_once_with("10.0.0.5")
    assert dummy_pystagelinq.device_list.device_list == [fresh]
    assert stale._loopcondition is False
    stale.writer.close.assert_called_once_with()


def test_check_stale_devices_keeps_announcing_device(dummy_pystagelinq):
    lost = Mock()
    dummy_pystagelinq.device_lost_callback = lost
    fresh = Mock()
    fresh.device_name = "PRIME2"
    fresh.Port = 1234
    fresh.Ip = "10.0.0.5"
    fresh._lost_notified = False
    fresh.last_seen = time.time()
    dummy_pystagelinq.device_list.device_list.append(fresh)

    dummy_pystagelinq._check_stale_devices()

    lost.assert_not_called()
    assert dummy_pystagelinq.device_list.device_list == [fresh]

@pytest.mark.asyncio
async def test_register_new_device_service_timeout_deregisters_and_does_not_raise(
    dummy_pystagelinq, monkeypatch
):
    import PyStageLinQ.Network

    created = []

    class FakeService:
        def __init__(self, ip, frame, token, cb, service_lost_callback=None):
            self.Ip = ip
            self.device_name = "PRIME2"
            self.Port = 1234
            self.writer = None
            self._loopcondition = True
            self._lost_notified = False
            self.last_seen = 0.0
            created.append(self)

        async def get_tasks(self):
            return []

        async def wait_for_services(self, timeout=-1.0):
            raise RuntimeError("Timeout occurred before services were received")

        def get_services(self):
            return []

    monkeypatch.setattr(PyStageLinQ.PyStageLinQ, "StageLinQService", FakeService)
    monkeypatch.setattr(PyStageLinQ.Network, "StageLinQService", FakeService)

    cb = Mock()
    dummy_pystagelinq.new_device_found_callback = cb

    # must not raise (a raise here would kill the discovery loop task)
    await dummy_pystagelinq._register_new_device(Mock(), "10.0.0.9")

    assert dummy_pystagelinq.device_list.device_list == []
    cb.assert_not_called()
    assert created[0]._lost_notified is True  # loss callback suppressed
    assert created[0]._loopcondition is False


@pytest.mark.asyncio
async def test_wait_for_services_stable_collects_burst():
    from types import SimpleNamespace
    from PyStageLinQ.Network import StageLinQService

    ns = SimpleNamespace(service_list=[])
    wait_stable = StageLinQService.wait_for_services_stable.__get__(ns)

    async def grow():
        await asyncio.sleep(0.1)
        ns.service_list.append(["StateMap", 1])
        await asyncio.sleep(0.1)
        ns.service_list.append(["BeatInfo", 2])

    task = asyncio.create_task(grow())
    await wait_stable(stable_for=0.15, timeout=2.0)
    await task

    assert len(ns.service_list) == 2
