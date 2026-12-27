"""Tests for rpc_device.device module."""

import logging
import re
from collections.abc import AsyncGenerator
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
import pytest_asyncio
from aiohttp import ClientError, DigestAuthMiddleware
from aiohttp.client import ClientSession
from aiohttp.client_exceptions import ServerDisconnectedError
from bleak.backends.device import BLEDevice

from aioshelly.common import ConnectionOptions, process_ip_or_options
from aioshelly.const import HTTP_CALL_TIMEOUT, NOTIFY_WS_CLOSED
from aioshelly.exceptions import (
    DeviceConnectionError,
    DeviceConnectionTimeoutError,
    HttpCallError,
    InvalidAuthError,
    MacAddressMismatchError,
    NotInitialized,
    RpcCallError,
)
from aioshelly.rpc_device.blerpc import BleRPC
from aioshelly.rpc_device.device import (
    MAX_ITERATIONS,
    RpcDevice,
    RpcUpdateType,
    mergedicts,
)
from aioshelly.rpc_device.models import ShellyStorageItem, ShellyWallDisplayUiConfig
from aioshelly.rpc_device.wsrpc import RPCSource, WsRPC, WsServer

from . import load_device_fixture

VIRT_COMP_STATUS = {"value": 0}
VIRT_COMP_CONFIG = {
    "id": 200,
    "name": "Test",
    "min": 0,
    "max": 100,
    "meta": {"ui": {"view": "slider", "unit": "%", "step": 1}},
}
VIRT_COMP_ATTRS = {"role": "current_humidity"}
WEBSOCKET_URL = "ws://10.10.10.10:8123/api/shelly/ws"
STORAGE_VIDEO_ITEM: ShellyStorageItem = {
    "media_id": "video-1",
    "type": "video",
    "ts": 1789907507.382,
    "duration": 20,
    "size": 5287042,
    "trigger": {
        "component": "camerazone:200",
        "event": "motion_detected",
        "ts": 1789907507,
    },
    "url": "/storage/video-1/4db27786/MOV_20260920_123147381.mp4",
    "thumbnail_url": "/storage/video-1/71cec2ae/IMG_20260920_123147381.jpg",
}
STORAGE_IMAGE_ITEM: ShellyStorageItem = {
    "media_id": "image-1",
    "type": "image",
    "ts": 1789907362.923,
    "size": 812345,
    "url": "/storage/image-1/1c18d873/IMG_20260920_122922923.jpg",
}


def _storage_page(
    items: list[ShellyStorageItem], total: int, offset: int = 0, rev: int = 1
) -> dict[str, Any]:
    """Build a 'Storage.List' response page."""
    return {"total": total, "offset": offset, "rev": rev, "items": items}


@pytest_asyncio.fixture
async def blu_gateway_device_info() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for BLU Gateway Gen3 device info."""
    yield await load_device_fixture("shellyblugatewaygen3", "Shelly.GetDeviceInfo")


@pytest_asyncio.fixture
async def blu_gateway_config() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for BLU Gateway Gen3 config."""
    yield await load_device_fixture("shellyblugatewaygen3", "Shelly.GetConfig")


@pytest_asyncio.fixture
async def blu_gateway_status() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for BLU Gateway Gen3 status."""
    yield await load_device_fixture("shellyblugatewaygen3", "Shelly.GetStatus")


@pytest_asyncio.fixture
async def blu_gateway_components() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for BLU Gateway Gen3 components."""
    yield await load_device_fixture("shellyblugatewaygen3", "Shelly.GetComponents")


@pytest_asyncio.fixture
async def blu_gateway_remote_config() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for BLU Gateway Gen3 remote config."""
    yield await load_device_fixture("shellyblugatewaygen3", "BluTrv.GetRemoteConfig")


@pytest_asyncio.fixture
async def blu_gateway_remote_status() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for BLU Gateway Gen3 remote status."""
    yield await load_device_fixture("shellyblugatewaygen3", "BluTrv.GetRemoteStatus")


@pytest_asyncio.fixture
async def mini_1_g4_device_info() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Mini 1 Gen4 device info."""
    yield await load_device_fixture("shellymini1gen4", "Shelly.GetDeviceInfo")


@pytest_asyncio.fixture
async def mini_1_g4_config() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Mini 1 Gen4 config."""
    yield await load_device_fixture("shellymini1gen4", "Shelly.GetConfig")


@pytest_asyncio.fixture
async def mini_1_g4_status() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Mini 1 Gen4 status."""
    yield await load_device_fixture("shellymini1gen4", "Shelly.GetStatus")


@pytest_asyncio.fixture
async def mini_1_g4_components() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Mini 1 Gen4 components."""
    yield await load_device_fixture("shellymini1gen4", "Shelly.GetComponents")


@pytest_asyncio.fixture
async def plus_ht_device_info() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Plus H&T device info."""
    yield await load_device_fixture("shellyplusht", "Shelly.GetDeviceInfo")


@pytest_asyncio.fixture
async def plus_ht_config() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Plus H&T config."""
    yield await load_device_fixture("shellyplusht", "Shelly.GetConfig")


@pytest_asyncio.fixture
async def plus_ht_wakeup_status() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Plus H&T status from wakeup NotifyFullStatus."""
    yield await load_device_fixture("shellyplusht", "NotifyFullStatus")


@pytest_asyncio.fixture
async def shelly2pmg3_status() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Shelly 2PM Gen3 status."""
    yield await load_device_fixture("shelly2pmg3", "Shelly.GetStatus")


@pytest_asyncio.fixture
async def shelly2pmg3_cover_status() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Shelly 2PM Gen3 cover status."""
    yield await load_device_fixture("shelly2pmg3", "Cover.GetStatus")


@pytest_asyncio.fixture
async def st1820_list_methods() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for ST1820 list methods."""
    yield await load_device_fixture("st1820", "Shelly.ListMethods")


@pytest_asyncio.fixture
async def shelly2pmg3_list_methods() -> AsyncGenerator[dict[str, Any], None]:
    """Fixture for Shelly 2PM Gen3 list methods."""
    yield await load_device_fixture("shelly2pmg3", "Shelly.ListMethods")


def test_mergedicts() -> None:
    """Test the recursive dict merge."""
    dest = {"a": 1, "b": {"c": 2, "d": 3}}
    source = {"b": {"c": 4, "e": 5}}
    mergedicts(dest, source)
    assert dest == {"a": 1, "b": {"c": 4, "d": 3, "e": 5}}


def test_mergedicts_to_none() -> None:
    """Test merge a dict to a None."""
    # transition is None in dest
    dest = {
        "ts": 1740607224.75,
        "light:0": {
            "id": 0,
            "brightness": 0,
            "output": False,
            "source": "transition",
            "transition": None,
        },
        "sensor:0": {"id": 0, "temperature": 0},
    }
    # transition is dict in source
    source = {
        "ts": 1740607225.26,
        "light:0": {
            "id": 0,
            "brightness": 0,
            "output": False,
            "source": "HTTP_in",
            "transition": {
                "duration": 0.5,
                "started_at": 1740607225.26,
                "target": {"brightness": 0, "output": False},
            },
        },
    }

    mergedicts(dest, source)

    assert dest == {
        "ts": 1740607225.26,
        "light:0": {
            "id": 0,
            "brightness": 0,
            "output": False,
            "source": "HTTP_in",
            "transition": {
                "duration": 0.5,
                "started_at": 1740607225.26,
                "target": {"brightness": 0, "output": False},
            },
        },
        "sensor:0": {"id": 0, "temperature": 0},
    }


@pytest.mark.asyncio
async def test_parse_dynamic_components(rpc_device: RpcDevice) -> None:
    """Test RPC device _parse_dynamic_components() method."""
    rpc_device._status = {"ble": {}}
    rpc_device._config = {"ble": {"enable": True}}

    rpc_device._parse_dynamic_components(
        {
            "components": [
                {
                    "key": "number:200",
                    "status": VIRT_COMP_STATUS,
                    "config": VIRT_COMP_CONFIG,
                }
            ]
        }
    )

    assert rpc_device._status["number:200"] == VIRT_COMP_STATUS
    assert rpc_device._config["number:200"] == VIRT_COMP_CONFIG


@pytest.mark.asyncio
async def test_parse_dynamic_components_with_attrs(rpc_device: RpcDevice) -> None:
    """Test RPC device _parse_dynamic_components() method with attrs."""
    rpc_device._status = {"ble": {}}
    rpc_device._config = {"ble": {"enable": True}}

    rpc_device._parse_dynamic_components(
        {
            "components": [
                {
                    "key": "number:200",
                    "status": VIRT_COMP_STATUS,
                    "config": VIRT_COMP_CONFIG,
                    "attrs": VIRT_COMP_ATTRS,
                }
            ]
        }
    )

    assert rpc_device._status["number:200"] == VIRT_COMP_STATUS
    assert rpc_device._config["number:200"] == {**VIRT_COMP_CONFIG, **VIRT_COMP_ATTRS}


@pytest.mark.asyncio
async def test_parse_dynamic_components_not_initialized(rpc_device: RpcDevice) -> None:
    """Test RPC device _parse_dynamic_components method with not initialized device."""
    with pytest.raises(NotInitialized):
        rpc_device._parse_dynamic_components({"lorem": "ipsum"})


@pytest.mark.asyncio
async def test_retrieve_blutrv_components_not_initialized(
    rpc_device: RpcDevice,
) -> None:
    """Test _retrieve_blutrv_components method with not initialized device."""
    rpc_device._shelly = {"model": "S3GW-1DBT001"}

    with pytest.raises(NotInitialized):
        await rpc_device._retrieve_blutrv_components({"lorem": "ipsum"})


@pytest.mark.parametrize(
    ("firmware", "expected"),
    [
        ("20250203-144328/1.5.0-beta2-gbf89ed5", True),
        ("20231209-144328/1.0.0-gbf89ed5", False),
        ("lorem-ipsum", False),
    ],
)
@pytest.mark.asyncio
async def test_supports_dynamic_components(
    rpc_device: RpcDevice, firmware: str, expected: bool
) -> None:
    """Test _supports_dynamic_components method with not initialized device."""
    rpc_device._shelly = {"model": "Some Model", "fw_id": firmware}

    assert rpc_device._supports_dynamic_components() is expected


@pytest.mark.asyncio
async def test_supports_dynamic_components_sleeping_device(
    rpc_device: RpcDevice,
) -> None:
    """Test _supports_dynamic_components method with a sleeping device."""
    rpc_device._shelly = {
        "model": "Some Model",
        "fw_id": "20250203-144328/1.5.0-beta2-gbf89ed5",
    }
    rpc_device._status = {"sys": {"wakeup_period": 60}}

    assert rpc_device._supports_dynamic_components() is False


@pytest.mark.asyncio
async def test_get_dynamic_components(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test get_dynamic_components method."""
    rpc_device.initialized = True
    rpc_device._shelly = blu_gateway_device_info
    rpc_device._config = blu_gateway_config
    rpc_device._status = blu_gateway_status
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    await rpc_device.get_dynamic_components()

    assert rpc_device.call_rpc_multiple.call_count == 3
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[1][0][0][0][0] == "BluTrv.GetRemoteConfig"
    assert call_args_list[1][0][0][0][1] == {"id": 200}
    assert call_args_list[2][0][0][0][0] == "BluTrv.GetRemoteStatus"
    assert call_args_list[2][0][0][0][1] == {"id": 200}

    assert rpc_device.config["blutrv:200"]["local_name"] == "SBTR-001AEU"
    assert rpc_device.config["blutrv:200"]["name"] == "Shelly BLU TRV [DDEEFF]"
    assert rpc_device.config["blutrv:200"]["addr"] == "aa:bb:cc:dd:ee:ff"
    assert rpc_device.config["blutrv:200"]["enable"] is True

    assert rpc_device.status["blutrv:200"]["current_C"] == 21
    assert rpc_device.status["blutrv:200"]["target_C"] == 19
    assert rpc_device.status["blutrv:200"]["pos"] == 0
    assert rpc_device.status["blutrv:200"]["rssi"] == -58
    assert rpc_device.status["blutrv:200"]["errors"] == []


@pytest.mark.asyncio
async def test_get_dynamic_components_blu_trv_boost(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test BLU TRV boost is added to the status when it is active."""
    boost = {"started_at": 1739221000, "duration": 1800}
    blu_gateway_remote_status["status"]["trv:0"]["boost"] = boost
    rpc_device.initialized = True
    rpc_device._shelly = blu_gateway_device_info
    rpc_device._config = blu_gateway_config
    rpc_device._status = blu_gateway_status
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    await rpc_device.get_dynamic_components()

    assert rpc_device.status["blutrv:200"]["boost"] == boost


@pytest.mark.asyncio
async def test_get_dynamic_components_blu_trv_no_boost(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test BLU TRV status has no boost key when boost is not active."""
    rpc_device.initialized = True
    rpc_device._shelly = blu_gateway_device_info
    rpc_device._config = blu_gateway_config
    rpc_device._status = blu_gateway_status
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    await rpc_device.get_dynamic_components()

    assert "boost" not in rpc_device.status["blutrv:200"]


@pytest.mark.asyncio
async def test_get_dynamic_components_not_supported(rpc_device: RpcDevice) -> None:
    """Test get_dynamic_components method when dynamic components are not supported."""
    rpc_device.initialized = True
    rpc_device._shelly = {"fw_id": "20231209-144328/1.0.0-gbf89ed5"}

    await rpc_device.get_dynamic_components()

    assert rpc_device._dynamic_components == []


@pytest.mark.asyncio
async def test_model_present(rpc_device: RpcDevice) -> None:
    """Test model property returns model string when present."""
    rpc_device._shelly = {"model": "SNSW-001P16EU"}

    assert rpc_device.model == "SNSW-001P16EU"


@pytest.mark.asyncio
async def test_model_missing(rpc_device: RpcDevice) -> None:
    """Test model property returns empty string when model key is absent."""
    rpc_device._shelly = {"fw_id": "20231209-144328/1.0.0-gbf89ed5"}

    assert rpc_device.model == ""


@pytest.mark.asyncio
async def test_shelly_gen1(client_session: ClientSession, ws_context: WsServer) -> None:
    """Test Shelly Gen1 device."""
    options = ConnectionOptions("10.10.10.10", device_mac="AABBCCDDEEFF")

    rpc_device = await RpcDevice.create(client_session, ws_context, options)
    rpc_device._rpc = AsyncMock(spec=WsRPC)
    rpc_device._rpc.connect.side_effect = ServerDisconnectedError

    with pytest.raises(DeviceConnectionError):
        await rpc_device.initialize()


@pytest.mark.asyncio
async def test_device_initialize_and_shutdown(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test RpcDevice initialize and shutdown methods."""
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]
    rpc_device.subscribe_updates(Mock())

    await rpc_device.initialize()

    assert rpc_device._update_listener is not None
    assert rpc_device._unsub_ws is not None
    assert rpc_device.connected is True
    assert rpc_device.firmware_supported is True
    assert rpc_device.name == "Test Name"
    assert rpc_device.hostname == "shellyblugwg3-aabbccddeeff"
    assert rpc_device.version == "1.5.0-beta2"
    assert rpc_device.gen == 3
    assert rpc_device.last_error is None
    assert rpc_device.xmod_info == {}
    assert rpc_device.requires_auth is True
    assert rpc_device.zigbee_enabled is False
    assert rpc_device.zigbee_firmware is False

    await rpc_device.shutdown()

    assert rpc_device._update_listener is None
    assert rpc_device._unsub_ws is None


@pytest.mark.parametrize("auth_en", [False, True])
@pytest.mark.asyncio
async def test_device_init_auth_matches_device_setting(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
    auth_en: bool,
) -> None:
    """Test RpcDevice initialize sets auth based on device auth_en setting."""
    blu_gateway_device_info["auth_en"] = auth_en
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    await rpc_device.initialize()

    assert rpc_device.connected is True
    assert rpc_device.requires_auth is auth_en
    assert bool(rpc_device._rpc._session.auth_data) is auth_en


@pytest.mark.asyncio
async def test_device_initialize_lock(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice initialize."""
    rpc_device._initialize_lock = Mock(locked=Mock(return_value=True))

    with pytest.raises(RuntimeError):
        await rpc_device.initialize()


@pytest.mark.asyncio
async def test_device_already_initialized(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test RpcDevice initialize."""
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]
    rpc_device._rpc = AsyncMock(spec=WsRPC)

    await rpc_device.initialize()

    assert rpc_device.initialized is True
    assert rpc_device.status is not None

    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    # call initialize() once again
    await rpc_device.initialize()

    assert rpc_device.initialized is True
    assert rpc_device.status is not None


@pytest.mark.asyncio
async def test_device_initialize_uses_wakeup_status(
    rpc_device: RpcDevice,
    plus_ht_device_info: dict[str, Any],
    plus_ht_config: dict[str, Any],
    plus_ht_wakeup_status: dict[str, Any],
) -> None:
    """Test first init of a sleeping device reuses status from wakeup event."""
    rpc_device._rpc = AsyncMock(spec=WsRPC)
    rpc_device._status = plus_ht_wakeup_status

    rpc_device.call_rpc_multiple.side_effect = [
        [plus_ht_device_info],
        [plus_ht_config],
    ]

    await rpc_device.initialize()

    # Device info and config are fetched, status is not
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert len(call_args_list) == 2
    assert call_args_list[0].args[0] == (("Shelly.GetDeviceInfo", None),)
    assert call_args_list[1].args[0] == [("Shelly.GetConfig", None)]
    assert rpc_device.shelly is plus_ht_device_info
    assert rpc_device.config is plus_ht_config
    assert rpc_device.status is plus_ht_wakeup_status


@pytest.mark.asyncio
async def test_device_reinitialize_keeps_last_known_data(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test re-initialize keeps last known status/config and refreshes status."""
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]
    rpc_device._rpc = AsyncMock(spec=WsRPC)

    await rpc_device.initialize()

    status = rpc_device.status
    config = rpc_device.config

    # Re-initialize fails, last known data is still available
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        DeviceConnectionError,
    ]

    with pytest.raises(DeviceConnectionError):
        await rpc_device.initialize()

    assert rpc_device.initialized is False
    assert rpc_device.status is status
    assert rpc_device.config is config

    # Re-initialize succeeds, status is fetched again
    rpc_device.call_rpc_multiple.reset_mock()
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    await rpc_device.initialize()

    assert rpc_device.initialized is True
    init_calls = rpc_device.call_rpc_multiple.call_args_list[1][0][0]
    assert ("Shelly.GetStatus", None) in init_calls


@pytest.mark.parametrize(
    ("exc", "result_exc", "result_str"),
    [
        (InvalidAuthError, InvalidAuthError, None),
        (RpcCallError(404, "test error"), DeviceConnectionError, "test error"),
        (ClientError, DeviceConnectionError, None),
        (DeviceConnectionError, DeviceConnectionError, None),
        (OSError, DeviceConnectionError, None),
    ],
)
@pytest.mark.asyncio
async def test_device_exception_on_init(
    client_session: ClientSession,
    ws_context: WsServer,
    blu_gateway_device_info: dict[str, Any],
    exc: Exception,
    result_exc: Exception,
    result_str: str,
) -> None:
    """Test RpcDevice initialize with an exception."""
    options = ConnectionOptions("10.10.10.10", device_mac="AABBCCDDEEFF")

    rpc_device = await RpcDevice.create(client_session, ws_context, options)
    rpc_device._rpc = AsyncMock(spec=WsRPC)
    rpc_device._rpc.calls.side_effect = [[blu_gateway_device_info], exc]

    with pytest.raises(result_exc, match=result_str):
        await rpc_device.initialize()


@pytest.mark.asyncio
async def test_device_not_initialized(rpc_device: RpcDevice) -> None:
    """Test RpcDevice not initialized."""
    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "gen")

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "shelly")

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "config")

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "status")

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "event")

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "zigbee_enabled")


@pytest.mark.asyncio
async def test_update_outbound_websocket(rpc_device: RpcDevice) -> None:
    """Test RpcDevice update_outbound_websocket method."""
    result = await rpc_device.update_outbound_websocket(WEBSOCKET_URL)

    assert result is True
    assert rpc_device.call_rpc_multiple.call_count == 3
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Ws.GetConfig"
    assert call_args_list[1][0][0][0][0] == "Ws.SetConfig"
    assert call_args_list[2][0][0][0][0] == "Shelly.Reboot"


@pytest.mark.asyncio
async def test_update_outbound_websocket_not_needed(rpc_device: RpcDevice) -> None:
    """Test RpcDevice update_outbound_websocket method."""
    rpc_device.call_rpc_multiple.side_effect = [
        [{"enable": True, "server": WEBSOCKET_URL}]
    ]

    result = await rpc_device.update_outbound_websocket(WEBSOCKET_URL)

    assert result is False
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Ws.GetConfig"


@pytest.mark.asyncio
async def test_update_outbound_websocket_restart_not_needed(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice update_outbound_websocket method."""
    rpc_device.call_rpc_multiple.side_effect = [
        [{"enable": False}],
        [{"restart_required": False}],
    ]

    result = await rpc_device.update_outbound_websocket(WEBSOCKET_URL)

    assert result is False
    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Ws.GetConfig"
    assert call_args_list[1][0][0][0][0] == "Ws.SetConfig"


@pytest.mark.asyncio
async def test_ble_getconfig(rpc_device: RpcDevice) -> None:
    """Test RpcDevice ble_getconfig method."""
    rpc_device.call_rpc_multiple.return_value = [
        {"enable": True, "rpc": {"enable": True}}
    ]

    result = await rpc_device.ble_getconfig()

    assert result == {"enable": True, "rpc": {"enable": True}}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "BLE.GetConfig"


@pytest.mark.asyncio
async def test_ble_setconfig(rpc_device: RpcDevice) -> None:
    """Test RpcDevice ble_setconfig method."""
    await rpc_device.ble_setconfig(True, True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "BLE.SetConfig"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "config": {"enable": True, "rpc": {"enable": True}}
    }


UI_CONFIG = {
    "leds": {
        "mode": "power",
        "colors": {
            "switch:0": {
                "on": {"rgb": [0.0, 100.0, 0.0], "brightness": 100.0},
                "off": {"rgb": [100.0, 0.0, 0.0], "brightness": 100.0},
            },
            "power": {"brightness": 100.0},
        },
        "night_mode": {"enable": False, "brightness": 100.0, "active_between": []},
    },
    "controls": {"switch:0": {"in_mode": "momentary"}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "rpc_method"),
    [
        ("plugs_ui_getconfig", "PLUGS_UI.GetConfig"),
        ("powerstrip_ui_getconfig", "POWERSTRIP_UI.GetConfig"),
        ("plugpm_ui_getconfig", "PLUGPM_UI.GetConfig"),
    ],
)
async def test_ui_getconfig(
    rpc_device: RpcDevice, method: str, rpc_method: str
) -> None:
    """Test RpcDevice plugs_ui, powerstrip_ui and plugpm_ui getconfig methods."""
    rpc_device.call_rpc_multiple.return_value = [UI_CONFIG]

    result = await getattr(rpc_device, method)()

    assert result == UI_CONFIG
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == rpc_method


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "rpc_method"),
    [
        ("plugs_ui_setconfig", "PLUGS_UI.SetConfig"),
        ("powerstrip_ui_setconfig", "POWERSTRIP_UI.SetConfig"),
        ("plugpm_ui_setconfig", "PLUGPM_UI.SetConfig"),
    ],
)
async def test_ui_setconfig(
    rpc_device: RpcDevice, method: str, rpc_method: str
) -> None:
    """Test RpcDevice plugs_ui, powerstrip_ui and plugpm_ui setconfig methods."""
    rpc_device.call_rpc_multiple.return_value = [{"restart_required": False}]
    config = {
        "leds": {
            "mode": "switch",
            "colors": {"switch:0": {"on": {"rgb": [0, 0, 100], "brightness": 50}}},
        }
    }

    result = await getattr(rpc_device, method)(config)

    assert result == {"restart_required": False}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == rpc_method
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"config": config}


WALL_DISPLAY_UI_CONFIG = {
    "lock_type": "none",
    "disable_gestures_when_locked": False,
    "use_F": False,
    "screen_saver": {"enable": False, "timeout": 20, "priority_element": "CLOCK"},
    "brightness": {
        "auto": True,
        "level": 70,
        "min_level": 3,
        "auto_off": {"enable": False, "by_lux": True, "timeout": 0},
        "auto_dim": {"enable": True, "timeout": 5},
    },
    "relay_state_overlay": {"enable": True, "always_visible": False},
}


@pytest.mark.asyncio
async def test_wall_display_ui_getconfig(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wall_display_ui_getconfig method."""
    rpc_device.call_rpc_multiple.return_value = [WALL_DISPLAY_UI_CONFIG]

    result = await rpc_device.wall_display_ui_getconfig()

    assert result == WALL_DISPLAY_UI_CONFIG
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Ui.GetConfig"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] is None


@pytest.mark.asyncio
async def test_wall_display_ui_setconfig(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wall_display_ui_setconfig method."""
    rpc_device.call_rpc_multiple.return_value = [{"restart_required": False}]
    config: ShellyWallDisplayUiConfig = {"brightness": {"auto": False, "level": 40}}

    result = await rpc_device.wall_display_ui_setconfig(config)

    assert result == {"restart_required": False}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Ui.SetConfig"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"config": config}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "key", "rpc_method"),
    [
        ("update_plugs_ui_config", "plugs_ui", "PLUGS_UI.GetConfig"),
        ("update_powerstrip_ui_config", "powerstrip_ui", "POWERSTRIP_UI.GetConfig"),
    ],
)
async def test_update_ui_config(
    rpc_device: RpcDevice, method: str, key: str, rpc_method: str
) -> None:
    """Test RpcDevice update_plugs_ui_config and update_powerstrip_ui_config."""
    rpc_device.call_rpc_multiple.return_value = [UI_CONFIG]

    # no config, do not try to update UI config
    await getattr(rpc_device, method)()
    assert rpc_device.call_rpc_multiple.call_count == 0

    # UI config not found in config
    rpc_device._config = {"sys": {}}
    await getattr(rpc_device, method)()
    assert rpc_device.call_rpc_multiple.call_count == 0

    # UI config found in config and updated
    rpc_device._config = {"sys": {}, key: {"leds": {"mode": "switch"}}}
    await getattr(rpc_device, method)()

    assert rpc_device.config[key] == UI_CONFIG
    assert rpc_device.config["sys"] == {}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == rpc_method


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "rpc_method"),
    [
        ("switch_getconfig", "Switch.GetConfig"),
        ("cover_getconfig", "Cover.GetConfig"),
    ],
)
async def test_component_getconfig(
    rpc_device: RpcDevice, method: str, rpc_method: str
) -> None:
    """Test RpcDevice switch_getconfig and cover_getconfig methods."""
    rpc_device.call_rpc_multiple.return_value = [{"id": 1, "in_locked": True}]

    result = await getattr(rpc_device, method)(1)

    assert result == {"id": 1, "in_locked": True}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == rpc_method
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"id": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "rpc_method"),
    [
        ("switch_setconfig", "Switch.SetConfig"),
        ("cover_setconfig", "Cover.SetConfig"),
    ],
)
@pytest.mark.parametrize("restart_required", [False, True])
async def test_component_setconfig(
    rpc_device: RpcDevice, method: str, rpc_method: str, restart_required: bool
) -> None:
    """Test RpcDevice switch_setconfig and cover_setconfig methods."""
    rpc_device.call_rpc_multiple.return_value = [{"restart_required": restart_required}]

    result = await getattr(rpc_device, method)(1, {"in_locked": True})

    assert result == {"restart_required": restart_required}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == rpc_method
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "id": 1,
        "config": {"in_locked": True},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "rpc_method", "params"),
    [
        ("switch:1", "Switch.GetConfig", {"id": 1}),
        ("cover:0", "Cover.GetConfig", {"id": 0}),
        ("plugpm_ui", "PLUGPM_UI.GetConfig", None),
        ("plugs_ui", "PLUGS_UI.GetConfig", None),
        ("powerstrip_ui", "POWERSTRIP_UI.GetConfig", None),
    ],
)
async def test_update_component_config_rpc_call(
    rpc_device: RpcDevice, key: str, rpc_method: str, params: dict[str, Any] | None
) -> None:
    """Test RpcDevice update_component_config calls the component namespace."""
    rpc_device._config = {key: {}}
    rpc_device.call_rpc_multiple.return_value = [{}]

    await rpc_device.update_component_config(key)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0] == (rpc_method, params)


@pytest.mark.asyncio
async def test_update_component_config(rpc_device: RpcDevice) -> None:
    """Test RpcDevice update_component_config merges and returns changed keys."""
    rpc_device._config = {
        "sys": {"device": {"name": "Test"}},
        "switch:0": {"id": 0, "name": "Old", "in_locked": False, "extra": 1},
        "switch:1": {"id": 1, "name": "Other", "in_locked": False},
    }
    rpc_device.call_rpc_multiple.return_value = [
        {"id": 0, "name": "New", "in_locked": True, "auto_on": False}
    ]

    changed = await rpc_device.update_component_config("switch:0")

    # new keys and keys whose value changed are reported
    assert changed == {"name", "in_locked", "auto_on"}
    # existing keys not returned by the device are kept
    assert rpc_device.config["switch:0"] == {
        "id": 0,
        "name": "New",
        "in_locked": True,
        "extra": 1,
        "auto_on": False,
    }
    # other components are not touched
    assert rpc_device.config["switch:1"] == {
        "id": 1,
        "name": "Other",
        "in_locked": False,
    }
    assert rpc_device.config["sys"] == {"device": {"name": "Test"}}

    # same config again, nothing changed
    assert await rpc_device.update_component_config("switch:0") == set()


@pytest.mark.asyncio
async def test_update_component_config_not_in_config(rpc_device: RpcDevice) -> None:
    """Test RpcDevice update_component_config when the component is missing."""
    # no config, do not try to update the component config
    assert await rpc_device.update_component_config("switch:0") == set()
    assert rpc_device.call_rpc_multiple.call_count == 0

    # component not found in config
    rpc_device._config = {"sys": {}}
    assert await rpc_device.update_component_config("switch:0") == set()
    assert rpc_device.call_rpc_multiple.call_count == 0


@pytest.mark.asyncio
async def test_wifi_setconfig(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wifi_setconfig method."""
    await rpc_device.wifi_setconfig(ap_enable=False)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "WiFi.SetConfig"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "config": {"ap": {"enable": False}}
    }


@pytest.mark.asyncio
async def test_wifi_setconfig_sta(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wifi_setconfig method with STA configuration."""
    await rpc_device.wifi_setconfig(
        sta_ssid="MyNetwork",
        sta_password="MyPassword",  # noqa: S106
        sta_enable=True,
    )

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "WiFi.SetConfig"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "config": {
            "sta": {
                "ssid": "MyNetwork",
                "pass": "MyPassword",
                "enable": True,
            }
        }
    }


@pytest.mark.parametrize(
    ("kwargs", "expected_sta"),
    [
        pytest.param({"sta_enable": False}, {"enable": False}, id="enable_only"),
        pytest.param(
            {"sta_ssid": "MyNetwork", "sta_password": "MyPassword"},
            {"ssid": "MyNetwork", "pass": "MyPassword"},
            id="ssid_and_password",
        ),
    ],
)
@pytest.mark.asyncio
async def test_wifi_setconfig_sta_partial(
    rpc_device: RpcDevice, kwargs: dict[str, Any], expected_sta: dict[str, Any]
) -> None:
    """Test RpcDevice wifi_setconfig only sends the STA fields that are set."""
    await rpc_device.wifi_setconfig(**kwargs)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "config": {"sta": expected_sta}
    }


@pytest.mark.asyncio
async def test_wifi_setconfig_ap_and_sta(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wifi_setconfig method with both AP and STA configuration."""
    await rpc_device.wifi_setconfig(
        ap_enable=False,
        sta_ssid="MyNetwork",
        sta_password="MyPassword",  # noqa: S106
        sta_enable=True,
    )

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "WiFi.SetConfig"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "config": {
            "ap": {"enable": False},
            "sta": {
                "ssid": "MyNetwork",
                "pass": "MyPassword",
                "enable": True,
            },
        }
    }


@pytest.mark.asyncio
async def test_wifi_scan(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wifi_scan method."""
    rpc_device.call_rpc_multiple.return_value = [
        {
            "results": [
                {"ssid": "Network1", "rssi": -50, "auth": 2},
                {"ssid": "Network2", "rssi": -60, "auth": 3},
            ]
        }
    ]

    result = await rpc_device.wifi_scan()

    assert result == [
        {"ssid": "Network1", "rssi": -50, "auth": 2},
        {"ssid": "Network2", "rssi": -60, "auth": 3},
    ]
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "WiFi.Scan"


@pytest.mark.asyncio
async def test_wifi_scan_empty(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wifi_scan method with empty results."""
    rpc_device.call_rpc_multiple.return_value = [{"results": []}]

    result = await rpc_device.wifi_scan()

    assert result == []


@pytest.mark.asyncio
async def test_wifi_scan_no_results_key(rpc_device: RpcDevice) -> None:
    """Test RpcDevice wifi_scan method with missing results key."""
    rpc_device.call_rpc_multiple.return_value = [{}]

    result = await rpc_device.wifi_scan()

    assert result == []


@pytest.mark.asyncio
async def test_script_stop(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_stop method."""
    await rpc_device.script_stop(12)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.Stop"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"id": 12}


@pytest.mark.asyncio
async def test_script_start(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_start method."""
    await rpc_device.script_start(11)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.Start"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"id": 11}


@pytest.mark.asyncio
async def test_script_create(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_create method."""
    await rpc_device.script_create("test_script")

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.Create"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"name": "test_script"}


@pytest.mark.asyncio
async def test_script_eval(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_eval method."""
    await rpc_device.script_eval(7, "setActive(true)")

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.Eval"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "id": 7,
        "code": "setActive(true)",
    }


@pytest.mark.asyncio
async def test_script_putcode(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_putcode method."""
    await rpc_device.script_putcode(9, "lorem ipsum")

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.PutCode"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "id": 9,
        "code": "lorem ipsum",
    }


@pytest.mark.asyncio
async def test_script_getcode(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_getcode method."""
    rpc_device.call_rpc_multiple.return_value = [{"data": "super duper script"}]

    result = await rpc_device.script_getcode(8)

    assert result == {"data": "super duper script"}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.GetCode"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"id": 8, "offset": 0}


@pytest.mark.asyncio
async def test_script_getcode_with_length(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_getcode method with explicit read length."""
    rpc_device.call_rpc_multiple.return_value = [{"data": "partial script"}]

    result = await rpc_device.script_getcode(8, offset=4, bytes_to_read=16)

    assert result == {"data": "partial script"}
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.GetCode"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "id": 8,
        "offset": 4,
        "len": 16,
    }


@pytest.mark.asyncio
async def test_methods_list(
    rpc_device: RpcDevice,
    shelly2pmg3_list_methods: dict[str, Any],
) -> None:
    """Test RpcDevice methods_list method."""
    rpc_device.call_rpc_multiple.side_effect = [
        [shelly2pmg3_list_methods],
    ]

    result = await rpc_device.methods_list()

    assert result == shelly2pmg3_list_methods["methods"]
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Shelly.ListMethods"


@pytest.mark.asyncio
async def test_script_list(rpc_device: RpcDevice) -> None:
    """Test RpcDevice script_list method."""
    rpc_device.call_rpc_multiple.return_value = [
        {
            "scripts": [
                {"id": 1, "name": "my_script", "enable": False, "running": True},
            ]
        }
    ]

    result = await rpc_device.script_list()

    assert result == [{"id": 1, "name": "my_script", "enable": False, "running": True}]
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Script.List"


@pytest.mark.asyncio
async def test_get_all_pages(rpc_device: RpcDevice) -> None:
    """Test RpcDevice get_all_pages method."""
    rpc_device.call_rpc_multiple.return_value = [
        {"total": 2, "components": [{"key": "component2"}]}
    ]

    result = await rpc_device.get_all_pages(
        {"total": 2, "components": [{"key": "component1"}]}
    )

    assert result == {
        "total": 2,
        "components": [{"key": "component1"}, {"key": "component2"}],
    }
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Shelly.GetComponents"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {
        "dynamic_only": True,
        "offset": 1,
    }


@pytest.mark.asyncio
async def test_get_all_pages_stops_on_empty_page(rpc_device: RpcDevice) -> None:
    """Test RpcDevice get_all_pages stops when the device returns an empty page."""
    rpc_device.call_rpc_multiple.return_value = [{"total": 5, "components": []}]

    result = await rpc_device.get_all_pages(
        {"total": 5, "components": [{"key": "component1"}]}
    )

    assert result == {"total": 5, "components": [{"key": "component1"}]}
    assert rpc_device.call_rpc_multiple.call_count == 1


@pytest.mark.asyncio
async def test_get_all_pages_max_iterations(rpc_device: RpcDevice) -> None:
    """Test RpcDevice get_all_pages stops after MAX_ITERATIONS pages."""
    rpc_device.call_rpc_multiple.side_effect = [
        [{"total": MAX_ITERATIONS + 10, "components": [{"key": f"component{i}"}]}]
        for i in range(1, MAX_ITERATIONS + 1)
    ]

    result = await rpc_device.get_all_pages(
        {"total": MAX_ITERATIONS + 10, "components": [{"key": "component0"}]}
    )

    assert len(result["components"]) == MAX_ITERATIONS + 1
    assert rpc_device.call_rpc_multiple.call_count == MAX_ITERATIONS


@pytest.mark.asyncio
async def test_on_notification_ws_closed(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification method when WS is closed."""
    rpc_device._update_listener = Mock()
    rpc_device.initialized = True

    rpc_device._on_notification(RPCSource.CLIENT, NOTIFY_WS_CLOSED)

    assert rpc_device._update_listener.call_count == 1
    assert rpc_device._update_listener.call_args[0][1] is RpcUpdateType.DISCONNECTED


@pytest.mark.asyncio
async def test_on_notification_notify_full_status(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification method with NotifyFullStatus."""
    rpc_device._update_listener = Mock()
    rpc_device.initialized = True

    rpc_device._on_notification(RPCSource.CLIENT, "NotifyFullStatus", {"test": True})

    assert rpc_device._update_listener.call_count == 1
    assert rpc_device._update_listener.call_args[0][1] is RpcUpdateType.STATUS
    assert rpc_device.status == {"test": True}


@pytest.mark.asyncio
async def test_on_notification_notify_status(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification method with NotifyStatus."""
    rpc_device._update_listener = Mock()
    rpc_device.initialized = True
    rpc_device._status = {"sys": {}}

    rpc_device._on_notification(RPCSource.CLIENT, "NotifyStatus", {"test": True})

    assert rpc_device._update_listener.call_count == 1
    assert rpc_device._update_listener.call_args[0][1] is RpcUpdateType.STATUS
    assert rpc_device.status == {"sys": {}, "test": True}


@pytest.mark.asyncio
async def test_on_notification_notify_event(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification method with NotifyEvent."""
    rpc_device._update_listener = Mock()
    rpc_device.initialized = True

    rpc_device._on_notification(RPCSource.CLIENT, "NotifyEvent", {"test": True})

    assert rpc_device._update_listener.call_count == 1
    assert rpc_device._update_listener.call_args[0][1] is RpcUpdateType.EVENT
    assert rpc_device.event == {"test": True}


@pytest.mark.asyncio
async def test_on_notification_battery_device_online(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification method with RpcUpdateType.ONLINE."""
    rpc_device._update_listener = Mock()

    rpc_device._on_notification(RPCSource.SERVER, "NotifyStatus", {"test": True})

    assert rpc_device._update_listener.call_count == 1
    assert rpc_device._update_listener.call_args[0][1] is RpcUpdateType.ONLINE


@pytest.mark.asyncio
async def test_on_notification_unknown_without_params(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification method with unknown method and no params."""
    rpc_device._update_listener = Mock()
    rpc_device.initialized = True

    rpc_device._on_notification(RPCSource.CLIENT, "NotifyStatus")

    assert rpc_device._update_listener.call_count == 1
    assert rpc_device._update_listener.call_args[0][1] is RpcUpdateType.UNKNOWN


@pytest.mark.asyncio
async def test_on_notification_not_initialized(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification is not forwarded before initialization."""
    rpc_device._update_listener = Mock()

    rpc_device._on_notification(RPCSource.CLIENT, "NotifyStatus", {"test": True})

    rpc_device._update_listener.assert_not_called()


@pytest.mark.asyncio
async def test_on_notification_no_listener(rpc_device: RpcDevice) -> None:
    """Test RpcDevice _on_notification without listener."""
    # no listener
    rpc_device._update_listener = Mock()
    rpc_device._update_listener.__bool__ = lambda _: False

    rpc_device._on_notification(RPCSource.SERVER, "NotifyStatus", {"test": True})

    rpc_device._update_listener.assert_not_called()

    # add listener and verify it is called
    update_listener = Mock()
    rpc_device.subscribe_updates(update_listener)

    rpc_device._on_notification(RPCSource.SERVER, "NotifyStatus", {"test": True})

    assert update_listener.call_count == 1
    assert update_listener.call_args[0][1] is RpcUpdateType.ONLINE


@pytest.mark.asyncio
async def test_device_mac_address_mismatch(
    client_session: ClientSession,
    ws_context: WsServer,
    blu_gateway_device_info: dict[str, Any],
) -> None:
    """Test RpcDevice initialize method."""
    options = ConnectionOptions("10.10.10.10", device_mac="112233445566")

    rpc_device = await RpcDevice.create(client_session, ws_context, options)
    rpc_device.call_rpc_multiple = AsyncMock()

    rpc_device.call_rpc_multiple.return_value = [blu_gateway_device_info]

    with pytest.raises(MacAddressMismatchError):
        await rpc_device.initialize()


@pytest.mark.asyncio
async def test_connect_websocket_reraises_mac_mismatch(rpc_device: RpcDevice) -> None:
    """Test _connect_websocket re-raises MacAddressMismatchError unchanged."""
    error = MacAddressMismatchError("device MAC mismatch")
    rpc_device._init_calls = AsyncMock(side_effect=error)

    with (
        patch.object(rpc_device._rpc, "connect", wraps=rpc_device._rpc.connect),
        patch.object(
            rpc_device._rpc, "disconnect", wraps=rpc_device._rpc.disconnect
        ) as disconnect_mock,
        pytest.raises(MacAddressMismatchError),
    ):
        await rpc_device._connect_websocket()

    assert rpc_device._last_error is error
    disconnect_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_device_mac_address_mixed_case(
    client_session: ClientSession,
    ws_context: WsServer,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_config: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test RpcDevice initialize method when MAC differs in string case only."""
    options = ConnectionOptions("10.10.10.10", device_mac="aabbccddeeff")

    rpc_device = await RpcDevice.create(client_session, ws_context, options)
    rpc_device.call_rpc_multiple = AsyncMock()

    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_device_info],
        [blu_gateway_config, blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]

    await rpc_device.initialize()

    assert rpc_device.initialized is True
    assert rpc_device.status is not None


@pytest.mark.asyncio
async def test_cover_update_status(
    rpc_device: RpcDevice,
    shelly2pmg3_status: dict[str, Any],
    shelly2pmg3_cover_status: dict[str, Any],
) -> None:
    """Test RpcDevice cover_update_status method."""
    rpc_device.initialized = True
    rpc_device.call_rpc_multiple.side_effect = [
        [shelly2pmg3_cover_status],
    ]

    # no status, do not try to update cover status
    await rpc_device.update_cover_status(0)
    assert rpc_device.call_rpc_multiple.call_count == 0

    rpc_device._status = shelly2pmg3_status

    # cover not found in status
    await rpc_device.update_cover_status(1)
    assert rpc_device.call_rpc_multiple.call_count == 0

    # cover found in status and updated
    assert rpc_device.status["cover:0"]["state"] == "open"
    assert rpc_device.status["cover:0"]["current_pos"] == 100

    await rpc_device.update_cover_status(0)

    assert rpc_device.status["cover:0"]["state"] == "closing"
    assert rpc_device.status["cover:0"]["current_pos"] == 51

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.GetStatus"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_poll(
    rpc_device: RpcDevice,
    blu_gateway_device_info: dict[str, Any],
    blu_gateway_status: dict[str, Any],
    blu_gateway_remote_config: dict[str, Any],
    blu_gateway_remote_status: dict[str, Any],
    blu_gateway_components: dict[str, Any],
) -> None:
    """Test RpcDevice poll method."""
    rpc_device.call_rpc_multiple.side_effect = [
        [blu_gateway_status, blu_gateway_components],
        [blu_gateway_remote_config],
        [blu_gateway_remote_status],
    ]
    rpc_device._shelly = blu_gateway_device_info
    rpc_device._status = {"lorem": "ipsum"}
    rpc_device._config = {"lorem": "ipsum"}
    rpc_device._dynamic_components = [{"key": "component1"}]

    await rpc_device.poll()

    assert rpc_device.call_rpc_multiple.call_count == 3
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Shelly.GetStatus"
    assert call_args_list[0][0][0][1][0] == "Shelly.GetComponents"
    assert call_args_list[1][0][0][0][0] == "BluTrv.GetRemoteConfig"
    assert call_args_list[2][0][0][0][0] == "BluTrv.GetRemoteStatus"


@pytest.mark.asyncio
async def test_poll_without_dynamic_components(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice poll method without dynamic components."""
    rpc_device._status = {"lorem": "ipsum"}
    rpc_device.call_rpc_multiple.return_value = [{"sys": {"uptime": 1}}]

    await rpc_device.poll()

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0] == [("Shelly.GetStatus", None)]
    assert rpc_device.status == {"lorem": "ipsum", "sys": {"uptime": 1}}


@pytest.mark.asyncio
async def test_poll_not_initialized(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice poll method before status is loaded."""
    with pytest.raises(DeviceConnectionError):
        await rpc_device.poll()

    rpc_device.call_rpc_multiple.assert_not_called()


@pytest.mark.asyncio
async def test_poll_call_error(
    rpc_device: RpcDevice,
    blu_gateway_status: dict[str, Any],
) -> None:
    """Test RpcDevice poll method when RpcCallError."""
    rpc_device._status = {"lorem": "ipsum"}
    rpc_device.call_rpc_multiple.return_value = [None]

    with pytest.raises(
        RpcCallError, match=re.escape("empty response to Shelly.GetStatus")
    ):
        await rpc_device.poll()

    rpc_device.call_rpc_multiple.return_value = [blu_gateway_status, None]
    rpc_device._dynamic_components = [{"key": "component1"}]

    with pytest.raises(
        RpcCallError, match=re.escape("empty response to Shelly.GetComponents")
    ):
        await rpc_device.poll()


@pytest.mark.asyncio
async def test_update_config(rpc_device: RpcDevice) -> None:
    """Test RpcDevice update_config method."""
    await rpc_device.update_config()

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Shelly.GetConfig"


@pytest.mark.asyncio
async def test_update_status(rpc_device: RpcDevice) -> None:
    """Test RpcDevice update_status method."""
    await rpc_device.update_status()

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Shelly.GetStatus"


@pytest.mark.asyncio
async def test_trigger_ota_update(rpc_device: RpcDevice) -> None:
    """Test RpcDevice trigger_ota_update method."""
    await rpc_device.trigger_ota_update(beta=True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Shelly.Update"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"stage": "beta"}


@pytest.mark.asyncio
async def test_trigger_add_on_ota_update(rpc_device: RpcDevice) -> None:
    """Test RpcDevice trigger_add_on_ota_update method."""
    await rpc_device.trigger_add_on_ota_update(timeout=600)

    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "AddOn.Update"
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][1] == {"timeout": 600}


@pytest.mark.asyncio
async def test_incorrect_shutdown(
    client_session: ClientSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test multiple shutdown calls at incorrect order.

    https://github.com/home-assistant-libs/aioshelly/pull/535
    """
    ws_context = WsServer()
    options = ConnectionOptions("10.10.10.10", device_mac="AABBCCDDEEFF")

    rpc_device1 = await RpcDevice.create(client_session, ws_context, options)
    rpc_device2 = await RpcDevice.create(client_session, ws_context, options)

    # shutdown for device2 remove subscription for device1 from ws_context
    await rpc_device2.shutdown()

    assert "error during shutdown: KeyError('AABBCCDDEEFF')" not in caplog.text

    await rpc_device1.shutdown()

    assert "error during shutdown: KeyError('AABBCCDDEEFF')" in caplog.text


@pytest.mark.asyncio
async def test_shutdown_ble_device(ws_context: WsServer) -> None:
    """Test shutdown of a BLE device, which has no WebSocket subscription."""
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device)
    ble_rpc = Mock(spec=BleRPC)
    rpc_device = RpcDevice(ws_context, None, options, rpc=ble_rpc)

    await rpc_device.shutdown()

    ble_rpc.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_supports_scripts(
    rpc_device: RpcDevice,
    st1820_list_methods: dict[str, Any],
    shelly2pmg3_list_methods: dict[str, Any],
) -> None:
    """Test supports_scripts method."""
    # ST1820 does not support scripts
    rpc_device.call_rpc_multiple.side_effect = [
        [st1820_list_methods],
    ]

    result = await rpc_device.supports_scripts()

    assert result is False
    assert rpc_device.call_rpc_multiple.call_count == 1
    assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "Shelly.ListMethods"

    # Shelly 2PM G3 supports scripts
    rpc_device.call_rpc_multiple.side_effect = [
        [shelly2pmg3_list_methods],
    ]

    result = await rpc_device.supports_scripts()
    assert result is True


@pytest.mark.asyncio
async def test_supports_scripts_raises_unkown_errors(rpc_device: RpcDevice) -> None:
    """Test supports_scripts raises for unknown errors."""
    message = "Missing required argument 'id'!"
    rpc_device.call_rpc_multiple.side_effect = [RpcCallError(-103, message)]

    with pytest.raises(RpcCallError, match=message):
        await rpc_device.supports_scripts()


@pytest.mark.asyncio
async def test_trigger_blu_trv_calibration(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice trigger_blu_trv_calibration() method."""
    await rpc_device.trigger_blu_trv_calibration(200)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.Calibrate",
        "params": {"id": 0},
    }
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_set_target_temperature(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_set_target_temperature() method."""
    await rpc_device.blu_trv_set_target_temperature(200, 21.5)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.SetTarget",
        "params": {"id": 0, "target_C": 21.5},
    }
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_set_external_temperature(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_set_external_temperature() method."""
    await rpc_device.blu_trv_set_external_temperature(200, 22.6)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.SetExternalTemperature",
        "params": {"id": 0, "t_C": 22.6},
    }
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_set_valve_position(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_set_valve_position() method."""
    await rpc_device.blu_trv_set_valve_position(200, 55.0)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.SetPosition",
        "params": {"id": 0, "pos": 55},
    }
    # the valve position value should be an integer
    assert isinstance(call_args_list[0][0][0][0][1]["params"]["pos"], int)
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_set_boost(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_set_boost() method."""
    await rpc_device.blu_trv_set_boost(200)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.SetBoost",
        "params": {"id": 0},
    }
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_set_boost_duration(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_set_boost() method with duration."""
    await rpc_device.blu_trv_set_boost(200, 33)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.SetBoost",
        "params": {"id": 0, "duration": 33},
    }
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_clear_boost(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_clear_boost() method."""
    await rpc_device.blu_trv_clear_boost(200)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTRV.Call"
    assert call_args_list[0][0][0][0][1] == {
        "id": 200,
        "method": "Trv.ClearBoost",
        "params": {"id": 0},
    }
    assert call_args_list[0][0][1] == 60


@pytest.mark.asyncio
async def test_blu_trv_update_firmware(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_update_firmware() method."""
    await rpc_device.blu_trv_update_firmware(200)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTrv.UpdateFirmware"
    assert call_args_list[0][0][0][0][1] == {"id": 200}


@pytest.mark.asyncio
async def test_blu_trv_check_for_updates(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice blu_trv_check_for_updates() method."""
    rpc_device.call_rpc_multiple.return_value = [{"fw_id": "v1.2.10"}]

    assert await rpc_device.blu_trv_check_for_updates() == "v1.2.10"

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "BluTrv.CheckForUpdates"


@pytest.mark.asyncio
async def test_number_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice number_set() method."""
    await rpc_device.number_set(12, 33.2)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Number.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "value": 33.2,
    }


@pytest.mark.asyncio
async def test_boolean_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice button_trigger() method."""
    await rpc_device.boolean_set(12, True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Boolean.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "value": True,
    }


@pytest.mark.asyncio
async def test_button_trigger(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice button_trigger() method."""
    await rpc_device.button_trigger(12, "single_push")

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Button.Trigger"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "event": "single_push",
    }


@pytest.mark.asyncio
async def test_climate_set_target_temperature(rpc_device: RpcDevice) -> None:
    """Test RpcDevice climate_set_target_temperature() method."""
    await rpc_device.climate_set_target_temperature(0, 22)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Thermostat.SetConfig"
    assert call_args_list[0][0][0][0][1] == {"config": {"id": 0, "target_C": 22}}


@pytest.mark.asyncio
async def test_climate_set_hvac_mode(rpc_device: RpcDevice) -> None:
    """Test RpcDevice climate_set_hvac_mode() method."""
    await rpc_device.climate_set_hvac_mode(0, "heat")

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Thermostat.SetConfig"
    assert call_args_list[0][0][0][0][1] == {"config": {"id": 0, "enable": True}}


@pytest.mark.asyncio
async def test_cover_get_status(rpc_device: RpcDevice) -> None:
    """Test RpcDevice cover_get_status() method."""
    rpc_device.call_rpc_multiple.return_value = [
        {"id": 0, "pos_control": True, "last_direction": "open", "current_pos": 61}
    ]

    result = await rpc_device.cover_get_status(0)

    assert result == {
        "id": 0,
        "pos_control": True,
        "last_direction": "open",
        "current_pos": 61,
    }
    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.GetStatus"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_cover_calibrate(rpc_device: RpcDevice) -> None:
    """Test RpcDevice cover_calibrate() method."""
    await rpc_device.cover_calibrate(0)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.Calibrate"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_cover_open(rpc_device: RpcDevice) -> None:
    """Test RpcDevice cover_open() method."""
    await rpc_device.cover_open(0)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.Open"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_cover_close(rpc_device: RpcDevice) -> None:
    """Test RpcDevice cover_close() method."""
    await rpc_device.cover_close(0)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.Close"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_cover_stop(rpc_device: RpcDevice) -> None:
    """Test RpcDevice cover_stop() method."""
    await rpc_device.cover_stop(0)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.Stop"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_cover_set_position(rpc_device: RpcDevice) -> None:
    """Test RpcDevice cover_set_position() method."""
    await rpc_device.cover_set_position(0, 55)
    await rpc_device.cover_set_position(1, slat_pos=20)
    await rpc_device.cover_set_position(0, 45, slat_pos=10)

    assert rpc_device.call_rpc_multiple.call_count == 3
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cover.GoToPosition"
    assert call_args_list[0][0][0][0][1] == {"id": 0, "pos": 55}

    assert call_args_list[1][0][0][0][0] == "Cover.GoToPosition"
    assert call_args_list[1][0][0][0][1] == {"id": 1, "slat_pos": 20}

    assert call_args_list[2][0][0][0][0] == "Cover.GoToPosition"
    assert call_args_list[2][0][0][0][1] == {"id": 0, "pos": 45, "slat_pos": 10}


@pytest.mark.asyncio
async def test_cury_boost(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice cury_boost() method."""
    await rpc_device.cury_boost(2, "left")
    await rpc_device.cury_boost(3, "right")

    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cury.Boost"
    assert call_args_list[0][0][0][0][1] == {
        "id": 2,
        "slot": "left",
    }
    assert call_args_list[1][0][0][0][0] == "Cury.Boost"
    assert call_args_list[1][0][0][0][1] == {
        "id": 3,
        "slot": "right",
    }


@pytest.mark.asyncio
async def test_cury_stop_boost(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice cury_stop_boost() method."""
    await rpc_device.cury_stop_boost(2, "left")
    await rpc_device.cury_stop_boost(3, "right")

    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cury.StopBoost"
    assert call_args_list[0][0][0][0][1] == {
        "id": 2,
        "slot": "left",
    }
    assert call_args_list[1][0][0][0][0] == "Cury.StopBoost"
    assert call_args_list[1][0][0][0][1] == {
        "id": 3,
        "slot": "right",
    }


@pytest.mark.asyncio
async def test_cury_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice cury_set() method."""
    await rpc_device.cury_set(2, "left", True)
    await rpc_device.cury_set(2, "right", intensity=75)
    await rpc_device.cury_set(2, "right", False, intensity=50)

    assert rpc_device.call_rpc_multiple.call_count == 3
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cury.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 2,
        "slot": "left",
        "on": True,
    }

    assert call_args_list[1][0][0][0][0] == "Cury.Set"
    assert call_args_list[1][0][0][0][1] == {
        "id": 2,
        "slot": "right",
        "intensity": 75,
    }

    assert call_args_list[2][0][0][0][0] == "Cury.Set"
    assert call_args_list[2][0][0][0][1] == {
        "id": 2,
        "slot": "right",
        "on": False,
        "intensity": 50,
    }


@pytest.mark.asyncio
async def test_enum_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice enum_set() method."""
    await rpc_device.enum_set(12, "option 1")

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Enum.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "value": "option 1",
    }


@pytest.mark.asyncio
async def test_text_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice text_set() method."""
    await rpc_device.text_set(12, "lorem ipsum")

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Text.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "value": "lorem ipsum",
    }


@pytest.mark.asyncio
async def test_device_gen4_zigbee(
    rpc_device: RpcDevice,
    mini_1_g4_device_info: dict[str, Any],
    mini_1_g4_config: dict[str, Any],
    mini_1_g4_status: dict[str, Any],
    mini_1_g4_components: dict[str, Any],
) -> None:
    """Test RpcDevice initialize and shutdown methods."""
    rpc_device.call_rpc_multiple.side_effect = [
        [mini_1_g4_device_info],
        [mini_1_g4_config, mini_1_g4_status, mini_1_g4_components],
    ]
    rpc_device.subscribe_updates(Mock())

    await rpc_device.initialize()

    assert rpc_device._update_listener is not None
    assert rpc_device._unsub_ws is not None
    assert rpc_device.connected is True
    assert rpc_device.firmware_supported is True
    assert rpc_device.name == "Shelly 1 Mini Gen4 [DDEEFF]"
    assert rpc_device.hostname == "shelly1minig4-aabbccddeeff"
    assert rpc_device.version == "1.5.99-g4prod1"
    assert rpc_device.gen == 4
    assert rpc_device.last_error is None
    assert rpc_device.xmod_info == {}
    assert rpc_device.requires_auth is False
    assert rpc_device.zigbee_enabled is True
    assert rpc_device.zigbee_firmware is True

    await rpc_device.shutdown()


@pytest.mark.asyncio
async def test_device_gen4_zigbee_disabled(
    rpc_device: RpcDevice,
    mini_1_g4_device_info: dict[str, Any],
    mini_1_g4_config: dict[str, Any],
    mini_1_g4_status: dict[str, Any],
    mini_1_g4_components: dict[str, Any],
) -> None:
    """Test RpcDevice with Zigbee firmware when Zigbee is disabled."""
    mini_1_g4_config["zigbee"] = {"enable": False}
    rpc_device.call_rpc_multiple.side_effect = [
        [mini_1_g4_device_info],
        [mini_1_g4_config, mini_1_g4_status, mini_1_g4_components],
    ]
    rpc_device.subscribe_updates(Mock())

    await rpc_device.initialize()

    assert rpc_device.zigbee_enabled is False
    assert rpc_device.zigbee_firmware is True

    await rpc_device.shutdown()


@pytest.mark.asyncio
async def test_zigbee_properties_not_initialized(
    rpc_device: RpcDevice,
    mini_1_g4_device_info: dict[str, Any],
) -> None:
    """Test RpcDevice not initialized when accessing zigbee properties."""
    rpc_device.initialized = True
    rpc_device._shelly = mini_1_g4_device_info

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "zigbee_enabled")

    with pytest.raises(NotInitialized):
        hasattr(rpc_device, "zigbee_firmware")


@pytest.mark.asyncio
async def test_switch_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice switch_set() method."""
    await rpc_device.switch_set(2, True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Switch.Set"
    assert call_args_list[0][0][0][0][1] == {"id": 2, "on": True}


@pytest.mark.asyncio
async def test_cb_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice cb_set() method."""
    await rpc_device.cb_set(0, False)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "CB.Set"
    assert call_args_list[0][0][0][0][1] == {"id": 0, "output": False}


@pytest.mark.asyncio
async def test_smoke_mute_alarm(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice smoke_mute_alarm() method."""
    await rpc_device.smoke_mute_alarm(12)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Smoke.Mute"
    assert call_args_list[0][0][0][0][1] == {"id": 12}


@pytest.mark.asyncio
async def test_cury_set_away_mode(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice cury_set_away_mode() method."""
    await rpc_device.cury_set_away_mode(0, True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cury.SetAwayMode"
    assert call_args_list[0][0][0][0][1] == {
        "id": 0,
        "on": True,
    }


@pytest.mark.asyncio
async def test_cury_set_mode(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice cury_set_mode() method."""
    await rpc_device.cury_set_mode(9, "living_room")

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Cury.SetMode"
    assert call_args_list[0][0][0][0][1] == {
        "id": 9,
        "mode": "living_room",
    }

    await rpc_device.cury_set_mode(9, "none")

    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[1][0][0][0][1] == {
        "id": 9,
        "mode": None,
    }


@pytest.mark.asyncio
async def test_rpc_device_init_with_ble(ws_context: WsServer) -> None:
    """Test RpcDevice initialization with BLE device."""
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device)

    ble_rpc = Mock(spec=BleRPC)
    rpc_device = RpcDevice(ws_context, None, options, rpc=ble_rpc)

    assert rpc_device._rpc is ble_rpc


@pytest.mark.asyncio
async def test_rpc_device_create_ble(
    client_session: ClientSession, ws_context: WsServer
) -> None:
    """Test RpcDevice.create with BLE device."""
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    ble_device.name = "ShellyPlus1-Test"
    options = ConnectionOptions(ble_device=ble_device, device_mac="AABBCCDDEEFF")

    # Create RPC device with BLE
    rpc_device = await RpcDevice.create(client_session, ws_context, options)

    assert rpc_device.options.ble_device is ble_device
    assert isinstance(rpc_device._rpc, BleRPC)


@pytest.mark.asyncio
async def test_rpc_device_ble_device_info_str() -> None:
    """Test _device_info_str for BLE device."""
    ws_context = Mock(spec=WsServer)
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device)

    rpc_device = RpcDevice(ws_context, None, options, rpc=Mock(spec=BleRPC))

    device_info = rpc_device._device_info_str()
    assert device_info == "BLE device AA:BB:CC:DD:EE:FF"


@pytest.mark.asyncio
async def test_rpc_device_ble_ip_address_not_available() -> None:
    """Test that ip_address property raises for BLE devices."""
    ws_context = Mock(spec=WsServer)
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device)

    rpc_device = RpcDevice(ws_context, None, options, rpc=Mock(spec=BleRPC))

    with pytest.raises(
        AttributeError, match="IP address not available for BLE devices"
    ):
        _ = rpc_device.ip_address


@pytest.mark.asyncio
async def test_rpc_device_ble_call_rpc_multiple_sequential() -> None:
    """Test call_rpc_multiple with BLE executes calls sequentially."""
    ws_context = Mock(spec=WsServer)
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device)

    mock_ble_rpc = AsyncMock(spec=BleRPC)
    mock_ble_rpc.call = AsyncMock(side_effect=[{"result": 1}, {"result": 2}])

    rpc_device = RpcDevice(ws_context, None, options, rpc=mock_ble_rpc)

    calls = [
        ("Method1", {"param1": "value1"}),
        ("Method2", {"param2": "value2"}),
    ]

    results = await rpc_device.call_rpc_multiple(calls, timeout=10)

    assert results == [{"result": 1}, {"result": 2}]
    assert mock_ble_rpc.call.call_count == 2
    mock_ble_rpc.call.assert_any_call("Method1", {"param1": "value1"}, 10)
    mock_ble_rpc.call.assert_any_call("Method2", {"param2": "value2"}, 10)


@pytest.mark.asyncio
async def test_process_ip_or_options_ble() -> None:
    """Test process_ip_or_options with BLE device."""
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device)

    result = await process_ip_or_options(options)

    assert result is options
    assert result.ble_device is ble_device
    assert result.ip_address is None


@pytest.mark.asyncio
async def test_rpc_device_create_with_string_ip(
    client_session: ClientSession, ws_context: WsServer
) -> None:
    """Test RpcDevice.create with string IP address."""
    # Pass a string IP address instead of ConnectionOptions
    rpc_device = await RpcDevice.create(client_session, ws_context, "192.168.1.100")

    assert rpc_device.options.ip_address == "192.168.1.100"
    assert isinstance(rpc_device._rpc, WsRPC)


@pytest.mark.asyncio
async def test_rpc_device_initialize_wsrpc_without_aiohttp_session() -> None:
    """Test RpcDevice.initialize with WsRPC but no aiohttp_session."""
    ws_context = Mock(spec=WsServer)
    options = ConnectionOptions("192.168.1.100")

    # Create RpcDevice with WsRPC but no aiohttp_session
    rpc_device = RpcDevice(ws_context, None, options)

    with pytest.raises(
        ValueError, match="aiohttp_session required for WebSocket transport"
    ):
        await rpc_device.initialize()


@pytest.mark.asyncio
async def test_rpc_device_initialize_ble() -> None:
    """Test RpcDevice.initialize with BLE transport."""
    device_info = await load_device_fixture(
        "shellyblugatewaygen3", "Shelly.GetDeviceInfo"
    )
    config = await load_device_fixture("shellyblugatewaygen3", "Shelly.GetConfig")
    status = await load_device_fixture("shellyblugatewaygen3", "Shelly.GetStatus")
    components = await load_device_fixture(
        "shellyblugatewaygen3", "Shelly.GetComponents"
    )
    remote_config = await load_device_fixture(
        "shellyblugatewaygen3", "BluTrv.GetRemoteConfig"
    )
    remote_status = await load_device_fixture(
        "shellyblugatewaygen3", "BluTrv.GetRemoteStatus"
    )

    ws_context = Mock(spec=WsServer)
    ble_device = MagicMock(spec=BLEDevice)
    ble_device.address = "AA:BB:CC:DD:EE:FF"
    options = ConnectionOptions(ble_device=ble_device, device_mac=device_info["mac"])

    mock_ble_rpc = AsyncMock(spec=BleRPC)
    mock_ble_rpc.connected = True
    mock_ble_rpc.connect = AsyncMock()
    mock_ble_rpc.call = AsyncMock(
        side_effect=[
            device_info,
            config,
            status,
            components,
            remote_config,
            remote_status,
        ]
    )

    rpc_device = RpcDevice(ws_context, None, options, rpc=mock_ble_rpc)

    await rpc_device.initialize()

    # Verify BLE connect was called
    assert mock_ble_rpc.connect.called
    assert rpc_device.initialized


@pytest.mark.asyncio
async def test_wall_display_set_screen(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice wall_display_set_screen() method."""
    await rpc_device.wall_display_set_screen(True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Ui.Screen.Set"
    assert call_args_list[0][0][0][0][1] == {"on": True}


@pytest.mark.parametrize(
    ("in_value", "out_value"),
    [
        ("value1", "value1"),
        ({"key1": "val1"}, '{"key1":"val1"}'),
        ([{"key1": "val1"}, {"key2": "val2"}], '[{"key1":"val1"},{"key2":"val2"}]'),
        (42.5, 42.5),
        (True, True),
        (None, None),
    ],
)
@pytest.mark.asyncio
async def test_kvs_set(
    rpc_device: RpcDevice,
    in_value: str | float | bool | dict | list | None,
    out_value: str,
) -> None:
    """Test RpcDevice kvs_set() method."""
    await rpc_device.kvs_set("key1", in_value)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "KVS.Set"
    assert call_args_list[0][0][0][0][1] == {"key": "key1", "value": out_value}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("value1", "value1"),
        ('{"key1":"val1"}', {"key1": "val1"}),
        ('[{"key1":"val1"},{"key2":"val2"}]', [{"key1": "val1"}, {"key2": "val2"}]),
        (42.5, 42.5),
        (True, True),
        (None, None),
    ],
)
@pytest.mark.asyncio
async def test_kvs_get(
    rpc_device: RpcDevice,
    value: str | float | bool | None,
    expected: str | float | bool | dict | list | None,
) -> None:
    """Test RpcDevice kvs_get() method."""
    rpc_device.call_rpc_multiple.return_value = [
        {"etag": "16mLia9TRt8lGhj9Zf5Dp6Hw==", "value": value}
    ]

    result = await rpc_device.kvs_get("key1")

    assert result == {"etag": "16mLia9TRt8lGhj9Zf5Dp6Hw==", "value": expected}

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "KVS.Get"
    assert call_args_list[0][0][0][0][1] == {"key": "key1"}


@pytest.mark.asyncio
async def test_media_play_or_pause(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_play_or_pause() method."""
    await rpc_device.media_play_or_pause()

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.MediaPlayer.PlayOrPause"


@pytest.mark.asyncio
async def test_media_stop(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_stop() method."""
    await rpc_device.media_stop()

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.MediaPlayer.Stop"


@pytest.mark.asyncio
async def test_media_next(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_next() method."""
    await rpc_device.media_next()

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.MediaPlayer.Next"


@pytest.mark.asyncio
async def test_media_previous(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_previous() method."""
    await rpc_device.media_previous()

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.MediaPlayer.Previous"


@pytest.mark.asyncio
async def test_media_set_volume(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_set_volume() method."""
    await rpc_device.media_set_volume(50)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.SetVolume"
    assert call_args_list[0][0][0][0][1] == {"volume": 50}


@pytest.mark.asyncio
async def test_media_play_media(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_play_media() method."""
    await rpc_device.media_play_media(3)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.MediaPlayer.Play"
    assert call_args_list[0][0][0][0][1] == {"id": 3}


@pytest.mark.asyncio
async def test_media_list_media(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_list_media() method."""
    rpc_device.call_rpc_multiple.return_value = [
        {
            "list": [
                {
                    "id": 11,
                    "filename": "track1.mp3",
                    "preview": "http://10.10.10.10:8021/getMediaThumb?id=11&_t=track1.mp3",
                    "track": 0,
                    "artist": "Artist 1",
                    "album": "Album 1",
                    "year": 0,
                    "duration": 138292,
                    "title": "Track One",
                    "size": 4425351,
                    "index": 0,
                    "type": "AUDIO",
                    "valid": True,
                },
                {
                    "id": 1,
                    "filename": "big_beat_loop.mp3",
                    "preview": "http://10.10.10.10:8021/getMediaThumb?id=1&_t=big_beat_loop.mp3",
                    "title": "Big Beat Loop",
                    "size": 552719,
                    "index": 0,
                    "type": "RINGTONE",
                    "valid": True,
                },
            ]
        }
    ]

    result = await rpc_device.media_list_media()

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.List"

    assert result == [
        {
            "id": 11,
            "filename": "track1.mp3",
            "preview": "http://10.10.10.10:8021/getMediaThumb?id=11&_t=track1.mp3",
            "track": 0,
            "artist": "Artist 1",
            "album": "Album 1",
            "year": 0,
            "duration": 138292,
            "title": "Track One",
            "size": 4425351,
            "index": 0,
            "type": "AUDIO",
            "valid": True,
        },
        {
            "id": 1,
            "filename": "big_beat_loop.mp3",
            "preview": "http://10.10.10.10:8021/getMediaThumb?id=1&_t=big_beat_loop.mp3",
            "title": "Big Beat Loop",
            "size": 552719,
            "index": 0,
            "type": "RINGTONE",
            "valid": True,
        },
    ]


@pytest.mark.asyncio
async def test_media_play_radio_station(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_play_radio_station() method."""
    await rpc_device.media_play_radio_station(5)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.Radio.PlayFavourite"
    assert call_args_list[0][0][0][0][1] == {"id": 5}


@pytest.mark.asyncio
async def test_media_list_radio_stations(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice media_list_radio_stations() method."""
    rpc_device.call_rpc_multiple.return_value = [
        {
            "list": [
                {
                    "country_code": "PL",
                    "icon": "https://radio1.pl/favicon.png",
                    "id": 0,
                    "name": "Radio Station 1",
                },
                {
                    "country_code": "PL",
                    "icon": "https://radio2.pl/favicon.png",
                    "id": 1,
                    "name": "Radio Station 2",
                },
            ]
        }
    ]

    result = await rpc_device.media_list_radio_stations()

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Media.Radio.ListFavourites"

    assert result == [
        {
            "country_code": "PL",
            "icon": "https://radio1.pl/favicon.png",
            "id": 0,
            "name": "Radio Station 1",
        },
        {
            "country_code": "PL",
            "icon": "https://radio2.pl/favicon.png",
            "id": 1,
            "name": "Radio Station 2",
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pages", "expected_offsets", "expected_media_ids", "expected_log"),
    [
        # single page with all items
        (
            [_storage_page([STORAGE_VIDEO_ITEM, STORAGE_IMAGE_ITEM], 2)],
            [0],
            ["video-1", "image-1"],
            False,
        ),
        # empty storage
        ([_storage_page([], 0)], [0], [], False),
        # two pages
        (
            [
                _storage_page([STORAGE_VIDEO_ITEM], 2),
                _storage_page([STORAGE_IMAGE_ITEM], 2, offset=1),
            ],
            [0, 1],
            ["video-1", "image-1"],
            False,
        ),
        # the device stops returning items before `total` is reached
        (
            [
                _storage_page([STORAGE_VIDEO_ITEM], 5),
                _storage_page([], 5, offset=1),
            ],
            [0, 1],
            ["video-1"],
            True,
        ),
        # the same item is returned on two pages after the storage changed
        (
            [
                _storage_page([STORAGE_VIDEO_ITEM], 2),
                _storage_page([STORAGE_VIDEO_ITEM], 2, offset=1, rev=2),
            ],
            [0, 1],
            ["video-1"],
            True,
        ),
    ],
)
async def test_storage_list(
    rpc_device: RpcDevice,
    pages: list[dict[str, Any]],
    expected_offsets: list[int],
    expected_media_ids: list[str],
    expected_log: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RpcDevice storage_list() method."""
    caplog.set_level(logging.DEBUG)
    rpc_device.call_rpc_multiple.side_effect = [[page] for page in pages]

    result = await rpc_device.storage_list(0)

    assert rpc_device.call_rpc_multiple.call_count == len(expected_offsets)
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    for index, offset in enumerate(expected_offsets):
        assert call_args_list[index][0][0][0][0] == "Storage.List"
        assert call_args_list[index][0][0][0][1] == {"id": 0, "offset": offset}

    assert [item["media_id"] for item in result] == expected_media_ids
    assert ("list may be incomplete" in caplog.text) is expected_log


@pytest.mark.asyncio
async def test_storage_list_contents_changed(
    rpc_device: RpcDevice,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test storage_list() does not restart when the storage changes, it only logs."""
    caplog.set_level(logging.DEBUG)
    rpc_device.call_rpc_multiple.side_effect = [
        [_storage_page([STORAGE_VIDEO_ITEM], 2)],
        # a new recording appeared while paginating
        [_storage_page([STORAGE_IMAGE_ITEM], 3, offset=1, rev=2)],
    ]

    result = await rpc_device.storage_list(0)

    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert [args[0][0][0][1]["offset"] for args in call_args_list] == [0, 1]

    assert [item["media_id"] for item in result] == ["video-1", "image-1"]
    assert "fetched 2 of 3 items (rev 1 -> 2), list may be incomplete" in caplog.text


@pytest.mark.asyncio
async def test_storage_list_iteration_cap(
    rpc_device: RpcDevice,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test storage_list() stops after MAX_STORAGE_ITERATIONS calls."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("aioshelly.rpc_device.device.MAX_STORAGE_ITERATIONS", 2)
    rpc_device.call_rpc_multiple.side_effect = [
        [
            _storage_page(
                [{**STORAGE_VIDEO_ITEM, "media_id": f"video-{n}"}], 10, offset=n
            )
        ]
        for n in range(10)
    ]

    result = await rpc_device.storage_list(0)

    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert [args[0][0][0][1]["offset"] for args in call_args_list] == [0, 1]

    assert [item["media_id"] for item in result] == ["video-0", "video-1"]
    assert "fetched 2 of 10 items (rev 1 -> 1), list may be incomplete" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("addon_type", "methods", "rpc_response", "expected", "call_count"),
    [
        pytest.param(None, [], None, {"type": None}, 1, id="not_installed"),
        pytest.param("sensor", [], None, {"type": "sensor"}, 1, id="sensor"),
        pytest.param("uart", [], None, {"type": "uart"}, 1, id="uart_no_method"),
        pytest.param(
            "uart",
            ["AddOn.GetInfo"],
            {"type": "LoRa", "version": "1.0"},
            {"type": "LoRa", "version": "1.0"},
            2,
            id="uart_success",
        ),
        pytest.param(
            "uart",
            ["AddOn.GetInfo"],
            {"code": 404, "message": "No handler for AddOn.GetInfo"},
            {"type": "uart", "code": 404, "message": "No handler for AddOn.GetInfo"},
            2,
            id="uart_error",
        ),
    ],
)
async def test_add_on_info(
    rpc_device: RpcDevice,
    addon_type: str | None,
    methods: list[str],
    rpc_response: dict[str, Any] | None,
    expected: dict[str, Any],
    call_count: int,
) -> None:
    """Test add_on_info returns correct result based on addon_type."""
    rpc_device.initialized = True
    rpc_device._config = {"sys": {"device": {"addon_type": addon_type}}}
    side_effect: list[list[dict[str, Any]]] = [[{"methods": methods}]]
    if rpc_response is not None:
        side_effect.append([rpc_response])
    rpc_device.call_rpc_multiple.side_effect = side_effect

    result = await rpc_device.add_on_info()

    assert result == expected
    assert rpc_device.call_rpc_multiple.call_count == call_count
    assert (
        rpc_device.call_rpc_multiple.call_args_list[0][0][0][0][0]
        == "Shelly.ListMethods"
    )
    if call_count > 1:
        assert rpc_device.call_rpc_multiple.call_args[0][0][0][0] == "AddOn.GetInfo"


@pytest.mark.asyncio
async def test_set_camera_privacy(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice set_camera_privacy() method."""
    await rpc_device.set_camera_privacy(12, True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Camera.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "privacy": True,
    }


@pytest.mark.asyncio
async def test_arm_camera(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice arm_camera() method."""
    await rpc_device.arm_camera(12)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Camera.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "arm": True,
    }


@pytest.mark.asyncio
async def test_disarm_camera(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice disarm_camera() method."""
    await rpc_device.disarm_camera(12)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Camera.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 12,
        "arm": False,
    }


@pytest.mark.asyncio
async def test_set_camera_rtsp(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice set_camera_rtsp() method."""
    await rpc_device.set_camera_rtsp(2, True)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Camera.SetConfig"
    assert call_args_list[0][0][0][0][1] == {
        "id": 2,
        "config": {"rtsp": {"enable": True}},
    }


@pytest.mark.asyncio
async def test_ir_emit_raw(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ir_emit_raw() method."""
    await rpc_device.ir_emit_raw(
        [4500, -4500, 560, -1690, 560, -560, 560, -40000], 38000, 3
    )

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "IR.EmitRaw"
    assert call_args_list[0][0][0][0][1] == {
        "timings": [4500, -4500, 560, -1690, 560, -560, 560, -40000],
        "freq": 38000,
        "repeats": 3,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [True, False])
async def test_ir_set_raw_receive(
    rpc_device: RpcDevice,
    value: bool,
) -> None:
    """Test RpcDevice ir_set_raw_receive() method."""
    await rpc_device.ir_set_raw_receive(value)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "IR.SetConfig"
    assert call_args_list[0][0][0][0][1] == {"config": {"raw_receive": value}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"reverse": True},
        {"reverse": False},
        {"speed": 34},
        {"palette": "forest"},
        {"intensity": 65},
        {"speed": 34, "intensity": 65},
    ],
)
async def test_ledstrip_set(
    rpc_device: RpcDevice,
    params: dict[str, Any],
) -> None:
    """Test RpcDevice ledstrip_set() method."""
    await rpc_device.ledstrip_set(0, params)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "LedStrip.Set"
    assert call_args_list[0][0][0][0][1] == {"id": 0, **params}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "rpc_method", "params"),
    [
        ("light_set", "Light.Set", {"on": True, "brightness": 50}),
        ("cct_set", "CCT.Set", {"ct": 4000, "transition_duration": 1.5}),
        ("rgb_set", "RGB.Set", {"rgb": [255, 0, 0], "effect": "rainbow"}),
        ("rgbw_set", "RGBW.Set", {"rgb": [0, 255, 0], "white": 128}),
        ("rgbcct_set", "RGBCCT.Set", {"mode": "cct", "ct": 3000, "on": False}),
    ],
)
async def test_light_component_set(
    rpc_device: RpcDevice,
    method: str,
    rpc_method: str,
    params: dict[str, Any],
) -> None:
    """Test RpcDevice light, cct, rgb, rgbw and rgbcct set methods."""
    await getattr(rpc_device, method)(1, params)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == rpc_method
    assert call_args_list[0][0][0][0][1] == {"id": 1, **params}


@pytest.mark.asyncio
async def test_ledstrip_list_effects(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ledstrip_list_effects() method."""
    effects = [
        {
            "key": "solid",
            "name": "Solid Color",
            "description": "Displays a single solid color across all LEDs",
            "controls": ["rgb"],
        },
        {
            "key": "rainbow",
            "name": "Rainbow",
            "description": "Cycles through all colors of the rainbow",
            "controls": ["speed", "reverse"],
        },
        {
            "key": "ddp",
            "name": "DDP Receiver",
            "description": "Receives pixel data via Distributed Display Protocol (UDP)",
        },
    ]
    rpc_device.call_rpc_multiple.return_value = [
        {"effects": effects, "offset": 0, "total": 3}
    ]

    result = await rpc_device.ledstrip_list_effects()

    assert result == {
        "solid": {"name": "Solid Color", "controls": ["rgb"]},
        "rainbow": {"name": "Rainbow", "controls": ["speed", "reverse"]},
        "ddp": {"name": "DDP Receiver", "controls": []},
    }
    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "LedStrip.ListAllEffects"
    assert call_args_list[0][0][0][0][1] == {"offset": 0}


@pytest.mark.asyncio
async def test_ledstrip_list_effects_paginated(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ledstrip_list_effects() method with paginated response."""
    effects = [
        {"key": "solid", "name": "Solid Color"},
        {"key": "blink", "name": "Blink"},
        {"key": "fade", "name": "Fade"},
    ]
    rpc_device.call_rpc_multiple.side_effect = [
        [{"effects": effects[:2], "offset": 0, "total": 3}],
        [{"effects": effects[2:], "offset": 2, "total": 3}],
    ]

    result = await rpc_device.ledstrip_list_effects()

    assert result == {
        "solid": {"name": "Solid Color", "controls": []},
        "blink": {"name": "Blink", "controls": []},
        "fade": {"name": "Fade", "controls": []},
    }
    assert rpc_device.call_rpc_multiple.call_count == 2
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "LedStrip.ListAllEffects"
    assert call_args_list[0][0][0][0][1] == {"offset": 0}
    assert call_args_list[1][0][0][0][0] == "LedStrip.ListAllEffects"
    assert call_args_list[1][0][0][0][1] == {"offset": 2}


@pytest.mark.asyncio
async def test_ledstrip_list_effects_max_iterations(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ledstrip_list_effects() stops after MAX_ITERATIONS pages."""
    rpc_device.call_rpc_multiple.side_effect = [
        [
            {
                "effects": [{"key": f"effect{i}", "name": f"Effect {i}"}],
                "total": MAX_ITERATIONS + 10,
            }
        ]
        for i in range(MAX_ITERATIONS)
    ]

    result = await rpc_device.ledstrip_list_effects()

    assert len(result) == MAX_ITERATIONS
    assert rpc_device.call_rpc_multiple.call_count == MAX_ITERATIONS


@pytest.mark.asyncio
async def test_ledstrip_list_palettes(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ledstrip_list_palettes() method."""
    palettes = [
        {
            "key": "rainbow",
            "name": "Rainbow",
            "colors": ["#FF0000", "#FFFF00", "#00FF00", "#00FFFF", "#FF00FF"],
        },
        {
            "key": "pastel",
            "name": "Pastel",
            "colors": ["#FFB6C1", "#C8A2FF", "#ADD8E6", "#98FB98", "#FFB6C1"],
        },
        {
            "key": "fire",
            "name": "Fire",
            "colors": ["#000000", "#C02000", "#FFA000", "#FFFF00", "#FFFFFF"],
        },
        {
            "key": "monochrome",
            "name": "Monochrome",
            "colors": ["#616161", "#EAEAEA", "#FFFFFF", "#E0E0E0", "#5B5B5B"],
            "controls": ["rgb"],
        },
    ]
    rpc_device.call_rpc_multiple.return_value = [{"palettes": palettes, "total": 4}]

    result = await rpc_device.ledstrip_list_palettes()

    assert result == {
        "rainbow": "Rainbow",
        "pastel": "Pastel",
        "fire": "Fire",
        "monochrome": "Monochrome",
    }
    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "LedStrip.ListAllPalettes"


@pytest.mark.asyncio
async def test_ledstrip_next_effect(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ledstrip_next_effect() method."""
    await rpc_device.ledstrip_next_effect(0)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "LedStrip.NextEffect"
    assert call_args_list[0][0][0][0][1] == {"id": 0}


@pytest.mark.asyncio
async def test_ircode_emit(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice ircode_emit() method."""
    await rpc_device.ircode_emit(1, repeats=3, after=1)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "IRCode.Emit"
    assert call_args_list[0][0][0][0][1] == {
        "id": 1,
        "repeats": 3,
        "after": 1,
    }


@pytest.mark.asyncio
async def test_camera_get_image(
    rpc_device: RpcDevice,
    camera_mock_response: AsyncMock,  # noqa: ARG001
) -> None:
    """Test camera_get_image returns image data with digest auth."""
    result = await rpc_device.camera_get_image(0)

    assert result == b"image_data"
    rpc_device.aiohttp_session.get.assert_called_once()

    call_args = rpc_device.aiohttp_session.get.call_args
    url = call_args.args[0]
    assert url.scheme == "http"
    assert url.host == "10.10.10.10"
    assert url.path == "/camera/0/snapshot"
    assert call_args.kwargs["timeout"].total == HTTP_CALL_TIMEOUT

    middlewares = call_args.kwargs["middlewares"]
    assert middlewares is not None
    assert len(middlewares) == 1
    assert isinstance(middlewares[0], DigestAuthMiddleware)

    rpc_device.options.username = None
    rpc_device.options.password = None
    rpc_device.aiohttp_session.get.reset_mock()
    await rpc_device.camera_get_image(0)

    assert rpc_device.aiohttp_session.get.call_args.kwargs["middlewares"] is None


@pytest.mark.asyncio
async def test_camera_get_image_unauthorized(
    rpc_device: RpcDevice, camera_mock_response: AsyncMock
) -> None:
    """Test camera_get_image raises InvalidAuthError on 401."""
    camera_mock_response.status = HTTPStatus.UNAUTHORIZED

    with pytest.raises(InvalidAuthError):
        await rpc_device.camera_get_image(0)


@pytest.mark.asyncio
async def test_camera_get_image_error_status(
    rpc_device: RpcDevice, camera_mock_response: AsyncMock
) -> None:
    """Test camera_get_image raises HttpCallError on non-OK status."""
    camera_mock_response.status = HTTPStatus.INTERNAL_SERVER_ERROR

    with pytest.raises(HttpCallError, match="HTTP 500"):
        await rpc_device.camera_get_image(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ClientError("connection failed"), DeviceConnectionError),
        (OSError("network down"), DeviceConnectionError),
        (TimeoutError("timeout"), DeviceConnectionTimeoutError),
    ],
)
async def test_camera_get_image_connection_error(
    rpc_device: RpcDevice, error: Exception, expected: type[Exception]
) -> None:
    """Test camera_get_image maps transport errors to connection errors."""
    rpc_device.aiohttp_session.get.side_effect = error

    with pytest.raises(expected):
        await rpc_device.camera_get_image(0)


@pytest.mark.asyncio
async def test_camera_get_image_read_error(
    rpc_device: RpcDevice, camera_mock_response: AsyncMock
) -> None:
    """Test camera_get_image raises DeviceConnectionError when read fails."""
    camera_mock_response.read.side_effect = ClientError("read failed")

    with pytest.raises(DeviceConnectionError):
        await rpc_device.camera_get_image(0)


@pytest.mark.asyncio
async def test_fan_set(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice fan_set() method."""
    await rpc_device.fan_set(0, "manual", on=True, speed=60)
    await rpc_device.fan_set(0, "manual", on=False)
    await rpc_device.fan_set(1, "auto")

    assert rpc_device.call_rpc_multiple.call_count == 3
    call_args_list = rpc_device.call_rpc_multiple.call_args_list

    assert call_args_list[0][0][0][0][0] == "Fan.Set"
    assert call_args_list[0][0][0][0][1] == {
        "id": 0,
        "mode": "manual",
        "on": True,
        "speed": 60,
    }

    assert call_args_list[1][0][0][0][0] == "Fan.Set"
    assert call_args_list[1][0][0][0][1] == {"id": 0, "mode": "manual", "on": False}

    assert call_args_list[2][0][0][0][0] == "Fan.Set"
    assert call_args_list[2][0][0][0][1] == {"id": 1, "mode": "auto"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("speed", "duration"), [(100, 60), (None, None), (50, None), (None, 30)]
)
async def test_fan_boost(
    rpc_device: RpcDevice, speed: int | None, duration: int | None
) -> None:
    """Test RpcDevice fan_boost() method."""
    await rpc_device.fan_boost(0, speed=speed, duration=duration)

    expected_params: dict[str, int] = {"id": 0}
    if speed is not None:
        expected_params["speed"] = speed
    if duration is not None:
        expected_params["duration"] = duration

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Fan.Boost"
    assert call_args_list[0][0][0][0][1] == expected_params


@pytest.mark.asyncio
async def test_fan_stop_boost(
    rpc_device: RpcDevice,
) -> None:
    """Test RpcDevice fan_stop_boost() method."""
    await rpc_device.fan_stop_boost(1)

    assert rpc_device.call_rpc_multiple.call_count == 1
    call_args_list = rpc_device.call_rpc_multiple.call_args_list
    assert call_args_list[0][0][0][0][0] == "Fan.StopBoost"
    assert call_args_list[0][0][0][0][1] == {"id": 1}
