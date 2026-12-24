"""Shelly Gen2 RPC based device."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from contextlib import suppress
from enum import Enum, auto
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

from aiohttp import ClientSession, ClientTimeout, DigestAuthMiddleware
from yarl import URL

from ..common import (
    ConnectionOptions,
    IpOrOptionsType,
    is_firmware_supported,
    process_ip_or_options,
    use_ssl,
)
from ..const import (
    BLU_TRV_IDENTIFIER,
    BLU_TRV_MODEL_ID,
    BLU_TRV_TIMEOUT,
    BLU_TRV_UPDATE_FIRMWARE_TIMEOUT,
    CONNECT_ERRORS,
    DEVICE_INIT_TIMEOUT,
    DEVICE_IO_TIMEOUT,
    DEVICE_POLL_TIMEOUT,
    FIRMWARE_PATTERN,
    GEN4,
    HTTP_CALL_TIMEOUT,
    NOTIFY_WS_CLOSED,
    VIRTUAL_COMPONENTS_MIN_FIRMWARE,
)
from ..exceptions import (
    DeviceConnectionError,
    DeviceConnectionTimeoutError,
    HttpCallError,
    InvalidAuthError,
    MacAddressMismatchError,
    NotInitialized,
    RpcCallError,
    ShellyError,
)
from ..json import JSONDecodeError, json_dumps, json_loads
from .blerpc import BleRPC
from .models import (
    ShellyBLEConfig,
    ShellyBLESetConfig,
    ShellyCoverConfig,
    ShellyCoverSetConfig,
    ShellyLedStripEffect,
    ShellyMedia,
    ShellyRadioStation,
    ShellyScript,
    ShellyScriptCode,
    ShellyStorageItem,
    ShellySwitchConfig,
    ShellySwitchSetConfig,
    ShellyUiConfig,
    ShellyUiSetConfig,
    ShellyWallDisplayUiConfig,
    ShellyWiFiNetwork,
    ShellyWiFiSetConfig,
    ShellyWsConfig,
    ShellyWsSetConfig,
)
from .wsrpc import RPCSource, WsRPC, WsServer

MAX_ITERATIONS = 128
MAX_STORAGE_ITERATIONS = 20

SCRIPT_SUPPORT_METHODS = {
    "Script.List",
    "Script.GetCode",
    "Script.PutCode",
    "Script.Create",
    "Script.Start",
    "Script.Stop",
}

# RPC namespaces that don't follow the capitalized component name convention
# (for example "switch" -> "Switch"). Namespaces with internal capitals
# (for example "EM1Data") must be added here as well.
RPC_CONFIG_NAMESPACE_OVERRIDES = {
    "plugpm_ui": "PLUGPM_UI",
    "plugs_ui": "PLUGS_UI",
    "powerstrip_ui": "POWERSTRIP_UI",
}

_LOGGER = logging.getLogger(__name__)


def mergedicts(dest: dict, source: dict) -> None:
    """Deep dicts merge.

    The destination dict is updated with the source dict.
    """
    for k, v in source.items():
        if k in dest and type(v) is dict:  # - only accepts `dict` type
            if (target := dest[k]) is None:
                target = dest[k] = {}
            mergedicts(target, v)
        else:
            dest[k] = v


class RpcUpdateType(Enum):
    """RPC Update type."""

    EVENT = auto()
    STATUS = auto()
    INITIALIZED = auto()
    DISCONNECTED = auto()
    UNKNOWN = auto()
    ONLINE = auto()


class RpcDevice:
    """Shelly RPC device representation."""

    def __init__(
        self,
        ws_context: WsServer | None,
        aiohttp_session: ClientSession | None,
        options: ConnectionOptions,
        rpc: WsRPC | BleRPC | None = None,
    ) -> None:
        """Device init."""
        self.aiohttp_session: ClientSession | None = aiohttp_session
        self.options: ConnectionOptions = options
        self._shelly: dict[str, Any] | None = None
        self._status: dict[str, Any] | None = None
        self._event: dict[str, Any] | None = None
        self._config: dict[str, Any] | None = None
        self._dynamic_components: list[dict[str, Any]] = []

        # Create or use provided RPC client
        if rpc is not None:
            self._rpc: WsRPC | BleRPC = rpc
        elif options.ip_address is not None:
            # WebSocket transport
            self._rpc = WsRPC(
                options.ip_address,
                self._on_notification,
                port=options.port,
                verify_ssl=options.verify_ssl,
            )
        else:
            # BLE transport (guaranteed non-None by ConnectionOptions)
            if TYPE_CHECKING:
                assert options.ble_device is not None
            self._rpc = BleRPC(options.ble_device)

        # Subscribe to WebSocket updates if using WsRPC
        self._unsub_ws: Callable | None = None
        if isinstance(self._rpc, WsRPC) and ws_context is not None:
            # options.ip_address is guaranteed non-None if we have WsRPC
            if TYPE_CHECKING:
                assert options.ip_address is not None
            sub_id = options.ip_address
            if options.device_mac:
                sub_id = options.device_mac
            self._unsub_ws = ws_context.subscribe_updates(
                sub_id, partial(self._rpc.handle_frame, RPCSource.SERVER)
            )

        self._update_listener: Callable | None = None
        self._initialize_lock = asyncio.Lock()
        self.initialized: bool = False
        self._initializing: bool = False
        self._last_error: ShellyError | None = None

    @classmethod
    async def create(
        cls: type[RpcDevice],
        aiohttp_session: ClientSession | None,
        ws_context: WsServer | None,
        ip_or_options: IpOrOptionsType,
    ) -> RpcDevice:
        """Device creation."""
        if isinstance(ip_or_options, ConnectionOptions):
            options = ip_or_options
        else:
            options = await process_ip_or_options(ip_or_options)

        if options.ip_address is not None:
            _LOGGER.debug(
                "host %s:%s: RPC device create (WebSocket), MAC: %s",
                options.ip_address,
                options.port,
                options.device_mac,
            )
        else:
            _LOGGER.debug(
                "device %s: RPC device create (BLE), MAC: %s",
                options.ble_device.address if options.ble_device else None,
                options.device_mac,
            )

        return cls(ws_context, aiohttp_session, options)

    def _on_notification(
        self, source: RPCSource, method: str, params: dict[str, Any] | None = None
    ) -> None:
        """Received status notification from device.

        If source is RPCSource.SERVER than the Shelly
        device connected back to the library and sent
        us the message

        If source is RPCSource.CLIENT than the library
        connected to the Shelly device and received
        the message
        """
        if not self._update_listener:
            return

        update_type = RpcUpdateType.UNKNOWN
        if params is not None:
            if method == "NotifyFullStatus":
                self._status = params
                update_type = RpcUpdateType.STATUS
            elif method == "NotifyStatus" and self._status is not None:
                mergedicts(self._status, params)
                update_type = RpcUpdateType.STATUS
            elif method == "NotifyEvent":
                self._event = params
                update_type = RpcUpdateType.EVENT
        elif method == NOTIFY_WS_CLOSED:
            update_type = RpcUpdateType.DISCONNECTED

        # Battery operated device, inform listener that device is online
        if (
            source is RPCSource.SERVER
            and not self.initialized
            and not self._initializing
        ):
            self._update_listener(self, RpcUpdateType.ONLINE)
            return

        # If the device isn't initialized, avoid sending updates
        # as it may be in the process of initializing.
        if self.initialized:
            self._update_listener(self, update_type)

    @property
    def ip_address(self) -> str:
        """Device ip address."""
        if self.options.ip_address is None:
            raise AttributeError("IP address not available for BLE devices")
        return self.options.ip_address

    @property
    def port(self) -> int:
        """Device port."""
        return self.options.port

    def _device_info_str(self) -> str:
        """Return device info string for logging."""
        if self.options.ble_device:
            return f"BLE device {self.options.ble_device.address}"
        return f"host {self.options.ip_address}:{self.options.port}"

    async def initialize(self) -> None:
        """Device initialization."""
        _LOGGER.debug("%s: RPC device initialize", self._device_info_str())
        if self._initialize_lock.locked():
            raise RuntimeError("Already initializing")

        async with self._initialize_lock:
            self._initializing = True
            # Keep the last known status/config until fresh data is fetched
            self.initialized = False

            try:
                await self._connect_websocket()
            finally:
                self._initializing = False
                if self._update_listener and self.initialized:
                    self._update_listener(self, RpcUpdateType.INITIALIZED)

    async def _connect_websocket(self) -> None:
        """Connect device websocket."""
        device_info = self._device_info_str()
        try:
            # Use DEVICE_INIT_TIMEOUT for connection (BLE needs longer for scanning)
            async with asyncio.timeout(DEVICE_INIT_TIMEOUT):
                if isinstance(self._rpc, WsRPC):
                    if self.aiohttp_session is None:
                        raise ValueError(
                            "aiohttp_session required for WebSocket transport"
                        )
                    await self._rpc.connect(self.aiohttp_session)
                else:
                    await self._rpc.connect()
            await self._init_calls()
        except InvalidAuthError as err:
            self._last_error = InvalidAuthError(err)
            _LOGGER.debug("%s: error: %r", device_info, self._last_error)
            await self._rpc.disconnect()
            raise
        except MacAddressMismatchError as err:
            self._last_error = err
            _LOGGER.debug("%s: error: %r", device_info, err)
            await self._rpc.disconnect()
            raise
        except (*CONNECT_ERRORS, RpcCallError) as err:
            self._last_error = DeviceConnectionError(err)
            _LOGGER.debug("%s: error: %r", device_info, self._last_error)
            await self._rpc.disconnect()
            raise self._last_error from err
        else:
            _LOGGER.debug("%s: RPC device init finished", device_info)
            self.initialized = True

    async def shutdown(self) -> None:
        """Shutdown device and remove the listener.

        This method will unsubscribe the update listener and disconnect the websocket.

        """
        _LOGGER.debug("%s: RPC device shutdown", self._device_info_str())
        self._update_listener = None
        await self._disconnect_websocket()

    async def _disconnect_websocket(self) -> None:
        """Disconnect websocket."""
        if self._unsub_ws:
            try:
                self._unsub_ws()
            except KeyError as err:
                _LOGGER.error(
                    "host %s:%s error during shutdown: %r",
                    self.ip_address,
                    self.port,
                    err,
                )
            self._unsub_ws = None

        await self._rpc.disconnect()

    def subscribe_updates(self, update_listener: Callable) -> None:
        """Subscribe to device status updates."""
        self._update_listener = update_listener

    async def trigger_ota_update(self, beta: bool = False) -> None:
        """Trigger an ota update."""
        params = {"stage": "beta"} if beta else {"stage": "stable"}
        await self.call_rpc("Shelly.Update", params)

    async def trigger_add_on_ota_update(self, timeout: int = 600) -> None:
        """Trigger an add-on ota update."""
        params = {"timeout": timeout}
        # Device replies al least after 20s
        await self.call_rpc("AddOn.Update", params, timeout=25)

    async def trigger_reboot(self, delay_ms: int = 1000) -> None:
        """Trigger a device reboot."""
        await self.call_rpc("Shelly.Reboot", {"delay_ms": delay_ms})

    async def trigger_blu_trv_calibration(self, trv_id: int) -> None:
        """Trigger calibration for BLU TRV."""
        params = {
            "id": trv_id,
            "method": "Trv.Calibrate",
            "params": {"id": 0},
        }
        await self.call_rpc("BluTRV.Call", params=params, timeout=BLU_TRV_TIMEOUT)

    async def blu_trv_set_target_temperature(
        self, trv_id: int, temperature: float
    ) -> None:
        """Set the target temperatire for BLU TRV."""
        params = {
            "id": trv_id,
            "method": "Trv.SetTarget",
            "params": {"id": 0, "target_C": temperature},
        }
        await self.call_rpc("BluTRV.Call", params=params, timeout=BLU_TRV_TIMEOUT)

    async def blu_trv_set_external_temperature(
        self, trv_id: int, temperature: float
    ) -> None:
        """Set the external temperatire for BLU TRV."""
        params = {
            "id": trv_id,
            "method": "Trv.SetExternalTemperature",
            "params": {"id": 0, "t_C": temperature},
        }
        await self.call_rpc("BluTRV.Call", params=params, timeout=BLU_TRV_TIMEOUT)

    async def blu_trv_set_valve_position(self, trv_id: int, position: float) -> None:
        """Set the valve position for BLU TRV."""
        params = {
            "id": trv_id,
            "method": "Trv.SetPosition",
            "params": {"id": 0, "pos": int(position)},
        }
        await self.call_rpc("BluTRV.Call", params=params, timeout=BLU_TRV_TIMEOUT)

    async def blu_trv_set_boost(self, trv_id: int, duration: int | None = None) -> None:
        """Start boost mode for BLU TRV."""
        params: dict[str, Any] = {
            "id": trv_id,
            "method": "Trv.SetBoost",
        }
        params["params"] = (
            {"id": 0} if duration is None else {"id": 0, "duration": duration}
        )
        await self.call_rpc("BluTRV.Call", params=params, timeout=BLU_TRV_TIMEOUT)

    async def blu_trv_clear_boost(self, trv_id: int) -> None:
        """Clear boost mode for BLU TRV."""
        params = {
            "id": trv_id,
            "method": "Trv.ClearBoost",
            "params": {"id": 0},
        }
        await self.call_rpc("BluTRV.Call", params=params, timeout=BLU_TRV_TIMEOUT)

    async def blu_trv_update_firmware(self, trv_id: int) -> None:
        """Update firmware for BLU TRV."""
        await self.call_rpc(
            "BluTrv.UpdateFirmware",
            params={"id": trv_id},
            timeout=BLU_TRV_UPDATE_FIRMWARE_TIMEOUT,
        )

    async def blu_trv_check_for_updates(self) -> str:
        """Check for BLU TRV firmware updates."""
        result = await self.call_rpc("BluTrv.CheckForUpdates")

        return cast(str, result["fw_id"])

    async def boolean_set(self, id_: int, value: bool) -> None:
        """Set the value for the boolean component."""
        params = {
            "id": id_,
            "value": value,
        }
        await self.call_rpc("Boolean.Set", params=params)

    async def button_trigger(self, id_: int, event: str) -> None:
        """Trigger the button component."""
        params = {
            "id": id_,
            "event": event,
        }
        await self.call_rpc("Button.Trigger", params=params)

    async def climate_set_target_temperature(
        self, id_: int, temperature: float
    ) -> None:
        """Set climate target temperature."""
        params = {
            "config": {
                "id": id_,
                "target_C": temperature,
            }
        }
        await self.call_rpc("Thermostat.SetConfig", params=params)

    async def climate_set_hvac_mode(self, id_: int, hvac_mode: str) -> None:
        """Set climate hvac mode."""
        mode = hvac_mode in ("cool", "heat")
        params = {
            "config": {
                "id": id_,
                "enable": mode,
            }
        }
        await self.call_rpc("Thermostat.SetConfig", params=params)

    async def cover_get_status(self, id_: int) -> dict[str, Any]:
        """Get cover status."""
        return await self.call_rpc("Cover.GetStatus", {"id": id_})

    async def cover_calibrate(self, id_: int) -> None:
        """Calibrate cover."""
        await self.call_rpc("Cover.Calibrate", {"id": id_})

    async def cover_open(self, id_: int) -> None:
        """Open cover."""
        await self.call_rpc("Cover.Open", {"id": id_})

    async def cover_close(self, id_: int) -> None:
        """Close cover."""
        await self.call_rpc("Cover.Close", {"id": id_})

    async def cover_stop(self, id_: int) -> None:
        """Stop cover."""
        await self.call_rpc("Cover.Stop", {"id": id_})

    async def cover_set_position(
        self,
        id_: int,
        pos: int | None = None,
        slat_pos: int | None = None,
    ) -> None:
        """Set cover position."""
        params = {"id": id_}
        if pos is not None:
            params["pos"] = pos
        if slat_pos is not None:
            params["slat_pos"] = slat_pos
        await self.call_rpc("Cover.GoToPosition", params=params)

    async def cury_boost(
        self,
        id_: int,
        slot: str,
    ) -> None:
        """Start boost mode for Cury."""
        params = {
            "id": id_,
            "slot": slot,
        }
        await self.call_rpc("Cury.Boost", params=params)

    async def cury_stop_boost(
        self,
        id_: int,
        slot: str,
    ) -> None:
        """Stop boost mode for Cury."""
        params = {
            "id": id_,
            "slot": slot,
        }
        await self.call_rpc("Cury.StopBoost", params=params)

    async def cury_set(
        self,
        id_: int,
        slot: str,
        value: bool | None = None,
        intensity: int | None = None,
    ) -> None:
        """Set parameters for cury component."""
        params = {
            "id": id_,
            "slot": slot,
        }
        if value is not None:
            params["on"] = value
        if intensity is not None:
            params["intensity"] = intensity
        await self.call_rpc("Cury.Set", params=params)

    async def cury_set_away_mode(
        self,
        id_: int,
        value: bool,
    ) -> None:
        """Set away mode for Cury."""
        params = {
            "id": id_,
            "on": value,
        }
        await self.call_rpc("Cury.SetAwayMode", params=params)

    async def cury_set_mode(
        self,
        id_: int,
        value: str,
    ) -> None:
        """Set mode for Cury."""
        params: dict[str, Any] = {"id": id_}
        params["mode"] = None if value == "none" else value
        await self.call_rpc("Cury.SetMode", params=params)

    async def enum_set(self, id_: int, value: str) -> None:
        """Set the value for the enum component."""
        params = {
            "id": id_,
            "value": value,
        }
        await self.call_rpc("Enum.Set", params=params)

    async def ledstrip_set(self, id_: int, params: dict[str, Any]) -> None:
        """Set parameters for the LED strip component."""
        await self.call_rpc("LedStrip.Set", params={"id": id_, **params})

    async def ledstrip_list_effects(self) -> dict[str, ShellyLedStripEffect]:
        """Get LED strip effects as a dict keyed by the effect key."""
        effects: dict[str, ShellyLedStripEffect] = {}
        offset = 0
        counter = 0

        while counter < MAX_ITERATIONS:
            counter += 1
            page = await self.call_rpc("LedStrip.ListAllEffects", {"offset": offset})
            for effect in page["effects"]:
                effects[effect["key"]] = {
                    "name": effect["name"],
                    "controls": effect.get("controls", []),
                }
            offset += len(page["effects"])
            if offset >= page["total"] or not page["effects"]:
                break

        return effects

    async def ledstrip_list_palettes(self) -> dict[str, str]:
        """Get LED strip palette names as a dict keyed by the palette key."""
        result = await self.call_rpc("LedStrip.ListAllPalettes")
        return {palette["key"]: palette["name"] for palette in result["palettes"]}

    async def ledstrip_next_effect(self, id_: int) -> None:
        """Switch the LED strip component to the next effect."""
        await self.call_rpc("LedStrip.NextEffect", {"id": id_})

    async def light_set(self, id_: int, params: dict[str, Any]) -> None:
        """Set parameters for the Light component."""
        await self.call_rpc("Light.Set", params={"id": id_, **params})

    async def cct_set(self, id_: int, params: dict[str, Any]) -> None:
        """Set parameters for the CCT component."""
        await self.call_rpc("CCT.Set", params={"id": id_, **params})

    async def rgb_set(self, id_: int, params: dict[str, Any]) -> None:
        """Set parameters for the RGB component."""
        await self.call_rpc("RGB.Set", params={"id": id_, **params})

    async def rgbw_set(self, id_: int, params: dict[str, Any]) -> None:
        """Set parameters for the RGBW component."""
        await self.call_rpc("RGBW.Set", params={"id": id_, **params})

    async def rgbcct_set(self, id_: int, params: dict[str, Any]) -> None:
        """Set parameters for the RGBCCT component."""
        await self.call_rpc("RGBCCT.Set", params={"id": id_, **params})

    async def number_set(self, id_: int, value: float) -> None:
        """Set the value for the number component."""
        params = {
            "id": id_,
            "value": value,
        }
        await self.call_rpc("Number.Set", params=params)

    async def smoke_mute_alarm(self, id_: int) -> None:
        """Mute smoke alarm."""
        await self.call_rpc("Smoke.Mute", params={"id": id_})

    async def switch_set(self, id_: int, value: bool) -> None:
        """Set the value for the switch component."""
        params = {
            "id": id_,
            "on": value,
        }
        await self.call_rpc("Switch.Set", params=params)

    async def cb_set(self, id_: int, output: bool) -> None:
        """Set the output for the CB (circuit breaker) component."""
        params = {
            "id": id_,
            "output": output,
        }
        await self.call_rpc("CB.Set", params=params)

    async def text_set(self, id_: int, value: str) -> None:
        """Set the value for the text component."""
        params = {
            "id": id_,
            "value": value,
        }
        await self.call_rpc("Text.Set", params=params)

    async def update_status(self) -> None:
        """Get device status from 'Shelly.GetStatus'."""
        self._status = await self.call_rpc("Shelly.GetStatus")

    async def update_config(self) -> None:
        """Get device config from 'Shelly.GetConfig'."""
        self._config = await self.call_rpc("Shelly.GetConfig")

    async def update_cover_status(self, id_: int) -> None:
        """Update cover status.

        This method will update only the status of the specified cover
        component in the device status if it exists in the current status.
        """
        key = f"cover:{id_}"
        if self._status is None or key not in self._status:
            return

        cover_status = await self.cover_get_status(id_)
        self._status[key].update(cover_status)

    async def wall_display_set_screen(self, value: bool) -> None:
        """Set Wall Display screen on/off."""
        params = {"on": value}
        await self.call_rpc("Ui.Screen.Set", params)

    async def fan_set(
        self,
        id_: int,
        mode: str,
        on: bool | None = None,
        speed: int | None = None,
    ) -> None:
        """Set parameters for the Fan component.

        `mode` is "manual" or "auto".
        `on` required for "manual" mode, should not be set for "auto" mode.
        """
        params: dict[str, Any] = {"id": id_, "mode": mode}
        if on is not None:
            params["on"] = on
        if speed is not None:
            params["speed"] = speed
        await self.call_rpc("Fan.Set", params=params)

    async def fan_boost(
        self,
        id_: int,
        speed: int | None = None,
        duration: int | None = None,
    ) -> None:
        """Start boost mode for the Fan component."""
        params: dict[str, Any] = {"id": id_}

        if speed is not None:
            params["speed"] = speed
        if duration is not None:
            params["duration"] = duration

        await self.call_rpc("Fan.Boost", params=params)

    async def fan_stop_boost(self, id_: int) -> None:
        """Stop boost mode for the Fan component."""
        await self.call_rpc("Fan.StopBoost", params={"id": id_})

    async def kvs_get(self, key: str) -> dict[str, Any]:
        """Get value from KVS."""
        params = {"key": key}
        response = await self.call_rpc("KVS.Get", params)

        with suppress(JSONDecodeError):
            response["value"] = json_loads(response["value"])

        return response

    async def kvs_set(
        self, key: str, value: str | float | bool | dict | list | None
    ) -> None:
        """Set value in KVS."""
        val = json_dumps(value) if isinstance(value, (dict, list)) else value
        params = {"key": key, "value": val}
        await self.call_rpc("KVS.Set", params)

    async def media_play_or_pause(self) -> None:
        """Send play or pause command."""
        await self.call_rpc("Media.MediaPlayer.PlayOrPause")

    async def media_stop(self) -> None:
        """Send stop command."""
        await self.call_rpc("Media.MediaPlayer.Stop")

    async def media_next(self) -> None:
        """Send next command."""
        await self.call_rpc("Media.MediaPlayer.Next")

    async def media_previous(self) -> None:
        """Send previous command."""
        await self.call_rpc("Media.MediaPlayer.Previous")

    async def media_set_volume(self, volume: int) -> None:
        """Set media volume."""
        params = {"volume": volume}
        await self.call_rpc("Media.SetVolume", params)

    async def media_play_media(self, media_id: int) -> None:
        """Play media by ID."""
        params = {"id": media_id}
        await self.call_rpc("Media.MediaPlayer.Play", params)

    async def media_list_media(self) -> list[ShellyMedia]:
        """List media."""
        result = await self.call_rpc("Media.List")
        media: list[ShellyMedia] = result["list"]
        return media

    async def media_play_radio_station(self, media_id: int) -> None:
        """Play favourite radio station by ID."""
        params = {"id": media_id}
        await self.call_rpc("Media.Radio.PlayFavourite", params)

    async def media_list_radio_stations(self) -> list[ShellyRadioStation]:
        """List favourite radio stations."""
        result = await self.call_rpc("Media.Radio.ListFavourites")
        stations: list[ShellyRadioStation] = result["list"]
        return stations

    async def storage_list(self, storage_id: int) -> list[ShellyStorageItem]:
        """Get media items from the storage component."""
        # Items can shift between pages when the camera records or deletes a clip,
        # so the same item may come back twice; keep the first occurrence.
        items: dict[str, ShellyStorageItem] = {}
        first_page = await self.call_rpc(
            "Storage.List", {"id": storage_id, "offset": 0}
        )
        page = first_page
        # Offset and stop condition use the raw count: the device counts its own
        # positions, duplicates included.
        received = len(page["items"])
        items.update((item["media_id"], item) for item in page["items"])

        # Each page is fetched once; an empty page means the device returned fewer
        # items than promised.
        # The cap bounds the RPC calls on cards holding thousands of clips.
        calls = 1
        while (
            page["items"]
            and received < first_page["total"]
            and calls < MAX_STORAGE_ITERATIONS
        ):
            page = await self.call_rpc(
                "Storage.List", {"id": storage_id, "offset": received}
            )
            calls += 1
            received += len(page["items"])
            items.update((item["media_id"], item) for item in page["items"])

        if page["rev"] != first_page["rev"] or len(items) != page["total"]:
            _LOGGER.debug(
                "Storage %s: fetched %s of %s items (rev %s -> %s), "
                "list may be incomplete",
                storage_id,
                len(items),
                page["total"],
                first_page["rev"],
                page["rev"],
            )

        return list(items.values())

    async def camera_get_image(self, camera_id: int) -> bytes:
        """Return a still image from the camera's HTTP snapshot endpoint."""
        if TYPE_CHECKING:
            assert self.aiohttp_session

        middlewares: tuple[DigestAuthMiddleware] | None = None
        if self.options.username and self.options.password:
            middlewares = (
                DigestAuthMiddleware(self.options.username, self.options.password),
            )

        try:
            async with self.aiohttp_session.get(
                URL.build(
                    scheme="https" if use_ssl(self.port) else "http",
                    host=self.ip_address,
                    port=self.port,
                    path=f"/camera/{camera_id}/snapshot",
                ),
                timeout=ClientTimeout(total=HTTP_CALL_TIMEOUT),
                middlewares=middlewares,
                ssl=self.options.verify_ssl,
            ) as resp:
                if resp.status == HTTPStatus.UNAUTHORIZED:
                    raise InvalidAuthError(resp.status)
                if resp.status != HTTPStatus.OK:
                    raise HttpCallError(
                        resp.status, f"Snapshot endpoint returned HTTP {resp.status}"
                    )
                return await resp.read()
        except TimeoutError as err:
            raise DeviceConnectionTimeoutError(err) from err
        except CONNECT_ERRORS as err:
            raise DeviceConnectionError(err) from err

    async def arm_camera(self, id_: int) -> None:
        """Arm camera."""
        await self.call_rpc("Camera.Set", {"id": id_, "arm": True})

    async def disarm_camera(self, id_: int) -> None:
        """Disarm camera."""
        await self.call_rpc("Camera.Set", {"id": id_, "arm": False})

    async def set_camera_privacy(self, id_: int, value: bool) -> None:
        """Set camera privacy."""
        params = {"id": id_, "privacy": value}
        await self.call_rpc("Camera.Set", params)

    async def set_camera_rtsp(self, id_: int, value: bool) -> None:
        """Enable or disable RTSP streams."""
        params = {"id": id_, "config": {"rtsp": {"enable": value}}}
        await self.call_rpc("Camera.SetConfig", params)

    async def ir_emit_raw(
        self, timings: list[int], freq: int = 38000, repeats: int = 0
    ) -> None:
        """Emit raw IR data."""
        params = {"timings": timings, "freq": freq, "repeats": repeats}
        await self.call_rpc("IR.EmitRaw", params)

    async def ir_set_raw_receive(self, value: bool) -> None:
        """Enable or disable raw IR receiving."""
        params = {"config": {"raw_receive": value}}
        await self.call_rpc("IR.SetConfig", params)

    async def ircode_emit(self, _id: int, repeats: int = 1, after: int = 0) -> None:
        """Emit IR code by ID."""
        await self.call_rpc(
            "IRCode.Emit", {"id": _id, "repeats": repeats, "after": after}
        )

    async def poll(self) -> None:
        """Poll device for calls that do not receive push updates."""
        if self._status is None:
            raise DeviceConnectionError("Device status not loaded yet")
        calls: list[tuple[str, dict[str, Any] | None]] = [("Shelly.GetStatus", None)]
        if has_dynamic := bool(self._dynamic_components):
            # Only poll dynamic components if we have them
            calls.append(("Shelly.GetComponents", {"dynamic_only": True}))
        results = await self.call_rpc_multiple(calls, DEVICE_POLL_TIMEOUT)
        if (status := results[0]) is None:
            raise RpcCallError(0, "empty response to Shelly.GetStatus")
        self._status.update(status)
        if has_dynamic:
            if (dynamic := results[1]) is None:
                raise RpcCallError(0, "empty response to Shelly.GetComponents")
            self._parse_dynamic_components(dynamic)
            await self._retrieve_blutrv_components(dynamic)

    async def _init_calls(self) -> None:
        """Make calls needed to initialize the device."""
        # Shelly.GetDeviceInfo is the only RPC call that does not
        # require auth, so we must do a separate call here to get
        # the auth_domain/id so we can enable auth for the rest of the calls
        self._shelly = await self.call_rpc("Shelly.GetDeviceInfo")
        # Auth only supported on WebSocket transport
        if (
            self.requires_auth
            and self.options.username
            and self.options.password
            and isinstance(self._rpc, WsRPC)
        ):
            self._rpc.set_auth_data(
                self.shelly.get("auth_domain") or self.shelly["id"],
                self.options.username,
                self.options.password,
            )

        mac = self.shelly["mac"]
        device_mac = self.options.device_mac
        if device_mac and device_mac.lower() != mac.lower():
            raise MacAddressMismatchError(f"Input MAC: {device_mac}, Shelly MAC: {mac}")

        calls: list[tuple[str, dict[str, Any] | None]] = [("Shelly.GetConfig", None)]
        # First initialize may already have status from wakeup event,
        # if device was initialized before we need to fetch new status
        if fetch_status := self._config is not None or self._status is None:
            calls.append(("Shelly.GetStatus", None))
        if fetch_dynamic := self._supports_dynamic_components():
            calls.append(("Shelly.GetComponents", {"dynamic_only": True}))
        results = await self.call_rpc_multiple(calls, DEVICE_INIT_TIMEOUT)
        self._config = results.pop(0)
        if fetch_status:
            self._status = results.pop(0)
        if fetch_dynamic:
            all_pages = await self.get_all_pages(results.pop(0))
            self._parse_dynamic_components(all_pages)
            await self._retrieve_blutrv_components(all_pages)

    async def get_all_pages(self, first_page: dict[str, Any]) -> dict[str, Any]:
        """Get all pages of paginated response to GetComponents."""
        total = first_page["total"]
        counter = 0
        while len(first_page["components"]) < total and counter < MAX_ITERATIONS:
            counter += 1
            offset = len(first_page["components"])
            next_page = await self.call_rpc(
                "Shelly.GetComponents", {"dynamic_only": True, "offset": offset}
            )
            if not next_page["components"]:
                break
            first_page["components"].extend(next_page["components"])
        return first_page

    async def methods_list(self) -> list[str]:
        """Get a list of supported methods from 'Shelly.ListMethods'."""
        result = await self.call_rpc("Shelly.ListMethods")
        return result["methods"]

    async def script_list(self) -> list[ShellyScript]:
        """Get a list of scripts from 'Script.List'."""
        data = await self.call_rpc("Script.List")
        scripts: list[ShellyScript] = data["scripts"]
        return scripts

    async def script_getcode(
        self, script_id: int, offset: int = 0, bytes_to_read: int | None = None
    ) -> ShellyScriptCode:
        """Get script code from 'Script.GetCode'.

        offset: The offset in bytes to start reading from.
        bytes_to_read: The number of bytes to read from the script.
        If None, read the whole script.
        """
        params = {"id": script_id, "offset": offset}
        if bytes_to_read is not None:
            params["len"] = bytes_to_read
        return cast(ShellyScriptCode, await self.call_rpc("Script.GetCode", params))

    async def script_putcode(self, script_id: int, code: str) -> None:
        """Set script code from 'Script.PutCode'."""
        await self.call_rpc("Script.PutCode", {"id": script_id, "code": code})

    async def script_create(self, name: str) -> None:
        """Create a script using 'Script.Create'."""
        await self.call_rpc("Script.Create", {"name": name})

    async def script_start(self, script_id: int) -> None:
        """Start a script using 'Script.Start'."""
        await self.call_rpc("Script.Start", {"id": script_id})

    async def script_stop(self, script_id: int) -> None:
        """Stop a script using 'Script.Stop'."""
        await self.call_rpc("Script.Stop", {"id": script_id})

    async def script_eval(self, script_id: int, code: str) -> Any:
        """Evaluate code in a running script using 'Script.Eval'."""
        return await self.call_rpc("Script.Eval", {"id": script_id, "code": code})

    async def ble_setconfig(self, enable: bool, enable_rpc: bool) -> ShellyBLESetConfig:
        """Enable or disable ble with BLE.SetConfig."""
        return cast(
            ShellyBLESetConfig,
            await self.call_rpc(
                "BLE.SetConfig",
                {"config": {"enable": enable, "rpc": {"enable": enable_rpc}}},
            ),
        )

    async def ble_getconfig(self) -> ShellyBLEConfig:
        """Get the BLE config with BLE.GetConfig."""
        return cast(ShellyBLEConfig, await self.call_rpc("BLE.GetConfig"))

    async def wifi_setconfig(
        self,
        *,
        ap_enable: bool | None = None,
        sta_ssid: str | None = None,
        sta_password: str | None = None,
        sta_enable: bool | None = None,
    ) -> ShellyWiFiSetConfig:
        """Configure WiFi settings with WiFi.SetConfig.

        Args:
            ap_enable: Whether to enable the WiFi AP
            sta_ssid: WiFi station SSID to connect to
            sta_password: WiFi station password
            sta_enable: Whether to enable the WiFi station

        Returns:
            Response dict, may contain "restart_required": bool

        """
        config: dict[str, Any] = {}
        if ap_enable is not None:
            config["ap"] = {"enable": ap_enable}
        if sta_ssid is not None or sta_password is not None or sta_enable is not None:
            sta_config: dict[str, Any] = {}
            if sta_ssid is not None:
                sta_config["ssid"] = sta_ssid
            if sta_password is not None:
                sta_config["pass"] = sta_password
            if sta_enable is not None:
                sta_config["enable"] = sta_enable
            config["sta"] = sta_config

        return cast(
            ShellyWiFiSetConfig,
            await self.call_rpc("WiFi.SetConfig", {"config": config}),
        )

    async def wifi_scan(self, timeout: float = 30) -> list[ShellyWiFiNetwork]:
        """Scan for WiFi networks using WiFi.Scan.

        Args:
            timeout: Scan timeout in seconds (default 30s, scan takes up to 20s)

        Returns:
            List of WiFi networks with ssid, rssi, auth fields

        Raises:
            DeviceConnectionError: If connection to device fails
            RpcCallError: If RPC call fails

        """
        scan_result = await self.call_rpc("WiFi.Scan", timeout=timeout)
        results: list[ShellyWiFiNetwork] = scan_result.get("results", [])
        return results

    async def ws_setconfig(
        self, enable: bool, server: str, ssl_ca: str = "*"
    ) -> ShellyWsSetConfig:
        """Set the outbound websocket config."""
        return cast(
            ShellyWsSetConfig,
            await self.call_rpc(
                "Ws.SetConfig",
                {"config": {"enable": enable, "server": server, "ssl_ca": ssl_ca}},
            ),
        )

    async def ws_getconfig(self) -> ShellyWsConfig:
        """Get the outbound websocket config."""
        return cast(ShellyWsConfig, await self.call_rpc("Ws.GetConfig"))

    async def plugs_ui_setconfig(self, config: ShellyUiConfig) -> ShellyUiSetConfig:
        """Set the plug UI (LEDs and controls) config with PLUGS_UI.SetConfig.

        The device merges the given config, so only changed keys must be passed.
        """
        return cast(
            ShellyUiSetConfig,
            await self.call_rpc("PLUGS_UI.SetConfig", {"config": config}),
        )

    async def plugs_ui_getconfig(self) -> ShellyUiConfig:
        """Get the plug UI (LEDs and controls) config with PLUGS_UI.GetConfig."""
        return cast(ShellyUiConfig, await self.call_rpc("PLUGS_UI.GetConfig"))

    async def powerstrip_ui_setconfig(
        self, config: ShellyUiConfig
    ) -> ShellyUiSetConfig:
        """Set the power strip UI config with POWERSTRIP_UI.SetConfig.

        The device merges the given config, so only changed keys must be passed.
        """
        return cast(
            ShellyUiSetConfig,
            await self.call_rpc("POWERSTRIP_UI.SetConfig", {"config": config}),
        )

    async def powerstrip_ui_getconfig(self) -> ShellyUiConfig:
        """Get the power strip UI config with POWERSTRIP_UI.GetConfig."""
        return cast(ShellyUiConfig, await self.call_rpc("POWERSTRIP_UI.GetConfig"))

    async def plugpm_ui_setconfig(self, config: ShellyUiConfig) -> ShellyUiSetConfig:
        """Set the Plug PM UI (LEDs) config with PLUGPM_UI.SetConfig.

        The device merges the given config, so only changed keys must be passed.
        """
        return cast(
            ShellyUiSetConfig,
            await self.call_rpc("PLUGPM_UI.SetConfig", {"config": config}),
        )

    async def plugpm_ui_getconfig(self) -> ShellyUiConfig:
        """Get the Plug PM UI (LEDs) config with PLUGPM_UI.GetConfig."""
        return cast(ShellyUiConfig, await self.call_rpc("PLUGPM_UI.GetConfig"))

    async def wall_display_ui_setconfig(
        self, config: ShellyWallDisplayUiConfig
    ) -> ShellyUiSetConfig:
        """Set the Wall Display UI config with Ui.SetConfig.

        The device merges the given config, so only changed keys must be passed.
        """
        return cast(
            ShellyUiSetConfig,
            await self.call_rpc("Ui.SetConfig", {"config": config}),
        )

    async def wall_display_ui_getconfig(self) -> ShellyWallDisplayUiConfig:
        """Get the Wall Display UI config with Ui.GetConfig."""
        return cast(ShellyWallDisplayUiConfig, await self.call_rpc("Ui.GetConfig"))

    async def update_plugs_ui_config(self) -> None:
        """Update plug UI config.

        This method will update only the plugs_ui config in the device
        config if it exists in the current config.
        """
        if self._config is None or "plugs_ui" not in self._config:
            return

        ui_config = await self.plugs_ui_getconfig()
        self._config["plugs_ui"].update(ui_config)

    async def update_powerstrip_ui_config(self) -> None:
        """Update power strip UI config.

        This method will update only the powerstrip_ui config in the device
        config if it exists in the current config.
        """
        if self._config is None or "powerstrip_ui" not in self._config:
            return

        ui_config = await self.powerstrip_ui_getconfig()
        self._config["powerstrip_ui"].update(ui_config)

    async def switch_setconfig(
        self, id_: int, config: ShellySwitchConfig
    ) -> ShellySwitchSetConfig:
        """Set the switch component config with Switch.SetConfig.

        The device merges the given config, so only changed keys must be passed.
        """
        return cast(
            ShellySwitchSetConfig,
            await self.call_rpc("Switch.SetConfig", {"id": id_, "config": config}),
        )

    async def switch_getconfig(self, id_: int) -> ShellySwitchConfig:
        """Get the switch component config with Switch.GetConfig."""
        return cast(
            ShellySwitchConfig, await self.call_rpc("Switch.GetConfig", {"id": id_})
        )

    async def cover_setconfig(
        self, id_: int, config: ShellyCoverConfig
    ) -> ShellyCoverSetConfig:
        """Set the cover component config with Cover.SetConfig.

        The device merges the given config, so only changed keys must be passed.
        """
        return cast(
            ShellyCoverSetConfig,
            await self.call_rpc("Cover.SetConfig", {"id": id_, "config": config}),
        )

    async def cover_getconfig(self, id_: int) -> ShellyCoverConfig:
        """Get the cover component config with Cover.GetConfig."""
        return cast(
            ShellyCoverConfig, await self.call_rpc("Cover.GetConfig", {"id": id_})
        )

    async def update_component_config(self, key: str) -> set[str]:
        """Update the config of a single component.

        Fetch the config of the component (for example "switch:0" or
        "plugs_ui") with `<Namespace>.GetConfig` and merge it into the
        device config. Only this component is touched, so data merged
        into the device config from other sources (for example dynamic
        components) is kept.

        Returns the config keys whose value changed. Returns an empty set
        if the component is not in the current config.
        """
        if self._config is None or key not in self._config:
            return set()

        component, _, id_ = key.partition(":")
        namespace = RPC_CONFIG_NAMESPACE_OVERRIDES.get(
            component, component.capitalize()
        )
        config: dict[str, Any] = await self.call_rpc(
            f"{namespace}.GetConfig", {"id": int(id_)} if id_ else None
        )

        # No await below, compare and merge happen in one step so the
        # cached config can not change in between
        current = self._config[key]
        changed = {k for k, v in config.items() if current.get(k) != v}
        current.update(config)
        return changed

    async def update_outbound_websocket(self, server: str) -> bool:
        """Update the outbound websocket (if needed).

        Returns True if the device was restarted.

        Raises RpcCallError if set failed.
        """
        ws_config = await self.ws_getconfig()
        if ws_config["enable"] and ws_config["server"] == server:
            return False
        ws_enable = await self.ws_setconfig(enable=True, server=server)
        if not ws_enable["restart_required"]:
            return False
        _LOGGER.info(
            "Outbound websocket enabled, restarting device %s", self.ip_address
        )
        await self.trigger_reboot(3500)
        return True

    @property
    def requires_auth(self) -> bool:
        """Device check for authentication."""
        return bool(self.shelly["auth_en"])

    async def call_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = DEVICE_IO_TIMEOUT,
    ) -> dict[str, Any]:
        """Call RPC method."""
        return (await self.call_rpc_multiple(((method, params),), timeout))[0]

    async def call_rpc_multiple(
        self,
        calls: Iterable[tuple[str, dict[str, Any] | None]],
        timeout: float = DEVICE_IO_TIMEOUT,
    ) -> list[dict[str, Any]]:
        """Call RPC method."""
        try:
            # BleRPC only supports single calls, WsRPC supports batching
            if isinstance(self._rpc, WsRPC):
                return await self._rpc.calls(calls, timeout)

            # BLE: execute calls sequentially
            results: list[dict[str, Any]] = []
            for method, params in calls:
                result = await self._rpc.call(method, params or {}, timeout)
                results.append(result)
        except (InvalidAuthError, RpcCallError) as err:
            self._last_error = err
            raise
        except CONNECT_ERRORS as err:
            self._last_error = DeviceConnectionError(err)
            raise self._last_error from err
        else:
            return results

    @property
    def status(self) -> dict[str, Any]:
        """Get device status.

        Returns the last known status, also while re-initializing.
        """
        if self._status is None:
            raise NotInitialized

        return self._status

    @property
    def event(self) -> dict[str, Any] | None:
        """Get device event."""
        if not self.initialized:
            raise NotInitialized

        return self._event

    @property
    def config(self) -> dict[str, Any]:
        """Get device config.

        Returns the last known config, also while re-initializing.
        """
        if self._config is None:
            raise NotInitialized

        return self._config

    @property
    def shelly(self) -> dict[str, Any]:
        """Device firmware version."""
        if self._shelly is None:
            raise NotInitialized

        return self._shelly

    @property
    def gen(self) -> int:
        """Device generation: GEN2/3/4 - RPC."""
        if self._shelly is None:
            raise NotInitialized

        return cast(int, self._shelly["gen"])

    @property
    def firmware_version(self) -> str:
        """Device firmware version."""
        return cast(str, self.shelly["fw_id"])

    @property
    def version(self) -> str:
        """Device version."""
        return cast(str, self.shelly["ver"])

    @property
    def model(self) -> str:
        """Device model or empty string if not provisioned."""
        return cast(str, self.shelly.get("model", ""))

    @property
    def xmod_info(self) -> dict[str, Any]:
        """Device XMOD properties."""
        return cast(dict, self.shelly.get("jwt", {}))

    @property
    def hostname(self) -> str:
        """Device hostname."""
        return cast(str, self.shelly["id"])

    @property
    def name(self) -> str:
        """Device name."""
        return cast(str, self.config["sys"]["device"].get("name") or self.hostname)

    @property
    def connected(self) -> bool:
        """Return true if device is connected."""
        return self._rpc.connected

    @property
    def last_error(self) -> ShellyError | None:
        """Return the last error during async device init."""
        return self._last_error

    @property
    def firmware_supported(self) -> bool:
        """Return True if device firmware version is supported."""
        return is_firmware_supported(self.gen, self.model, self.firmware_version)

    @property
    def zigbee_enabled(self) -> bool:
        """Return True if Zigbee is enabled."""
        if self.gen != GEN4:
            return False

        if self._config is None:
            raise NotInitialized

        return bool(self._config.get("zigbee", {}).get("enable"))

    @property
    def zigbee_firmware(self) -> bool:
        """Return True if Zigbee firmware is active."""
        if self.gen != GEN4:
            return False

        if self._config is None:
            raise NotInitialized

        return "zigbee" in self._config

    async def add_on_info(self) -> dict[str, Any]:
        """Return add-on info."""
        add_on_type = self.config["sys"]["device"].get("addon_type")

        rpc_info: dict[str, Any] = {}
        methods = await self.methods_list()
        if "AddOn.GetInfo" in methods:
            rpc_info = await self.call_rpc("AddOn.GetInfo")

        return {"type": add_on_type, **rpc_info}

    async def get_dynamic_components(self) -> None:
        """Return a list of dynamic components."""
        if not self._supports_dynamic_components():
            return
        first_page = await self.call_rpc("Shelly.GetComponents", {"dynamic_only": True})
        all_pages = await self.get_all_pages(first_page)
        self._parse_dynamic_components(all_pages)
        await self._retrieve_blutrv_components(all_pages)

    def _supports_dynamic_components(self) -> bool:
        """Return True if device supports dynamic components."""
        if self._status is not None and self._status["sys"].get("wakeup_period", 0) > 0:
            # Sleeping devices do not support dynamic components.
            return False

        match = FIRMWARE_PATTERN.search(self.firmware_version)
        return match is not None and int(match[0]) >= VIRTUAL_COMPONENTS_MIN_FIRMWARE

    def _parse_dynamic_components(self, components: dict[str, Any]) -> None:
        """Parse dynamic components."""
        if not self._config or not self._status:
            raise NotInitialized

        self._dynamic_components = components.get("components", [])

        self._config.update(
            {
                item["key"]: {**item["config"], **item.get("attrs", {})}
                for item in self._dynamic_components
            }
        )
        self._status.update(
            {item["key"]: {**item["status"]} for item in self._dynamic_components}
        )

    async def _retrieve_blutrv_components(self, components: dict[str, Any]) -> None:
        """Retrieve BLU TRV components."""
        if not self._config or not self._status:
            raise NotInitialized

        for component in components.get("components", []):
            _key = component["key"].split(":")

            if _key[0] != BLU_TRV_IDENTIFIER:
                continue

            result = await self.call_rpc("BluTrv.GetRemoteConfig", {"id": int(_key[1])})

            cfg: dict[str, Any] = result["config"]["trv:0"]
            # addr, name and model_id must be added from Shelly.GetComponents call
            _attrs = component.get("attrs", {})
            cfg.update({"addr": component["config"]["addr"]})
            cfg.update({"name": component["config"]["name"]})
            cfg.update({"local_name": BLU_TRV_MODEL_ID.get(_attrs.get("model_id"))})
            self._config.update({component["key"]: cfg})

            status = component["status"]
            # if there are no errors, the response does not contain an errors object
            status.setdefault("errors", [])
            # the boost state is not part of the component status, it is only
            # reported by the remote status and only while the boost is active
            remote = await self.call_rpc("BluTrv.GetRemoteStatus", {"id": int(_key[1])})
            if boost := remote["status"]["trv:0"].get("boost"):
                status["boost"] = boost
            self._status.update({component["key"]: status})

    async def supports_scripts(self) -> bool:
        """Check if the device supports scripts.

        Check if SCRIPT_SUPPORT_METHODS are in the list of supported methods,
        if not then the device does not support scripts.
        """
        methods = await self.methods_list()
        return SCRIPT_SUPPORT_METHODS.issubset(methods)
