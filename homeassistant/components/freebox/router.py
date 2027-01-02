"""Represent the Freebox router and its devices and sensors."""

import asyncio
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any

from aiohttp import ClientError
from freebox_api import Freepybox
from freebox_api.api.call import Call
from freebox_api.api.home import Home
from freebox_api.api.wifi import Wifi
from freebox_api.exceptions import HttpRequestError, NotOpenError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import slugify

from .const import (
    API_VERSION,
    APP_DESC,
    CONNECTION_IP_SENSORS_KEYS,
    CONNECTION_SENSORS_KEYS,
    DOMAIN,
    HOME_COMPATIBLE_CATEGORIES,
    LAN_PORT_STATS_FAILED,
    STORAGE_KEY,
    STORAGE_VERSION,
    LanPortStatsFailed,
)

_LOGGER = logging.getLogger(__name__)

type FreeboxConfigEntry = ConfigEntry[FreeboxRouter]


def is_json(json_str: str) -> bool:
    """Validate if a String is a JSON value or not."""
    try:
        json.loads(json_str)
    except (ValueError, TypeError) as err:
        _LOGGER.error(
            "Failed to parse JSON '%s', error '%s'",
            json_str,
            err,
        )
        return False
    return True


def _get_token_file(hass: HomeAssistant, host: str) -> Path:
    """Return the path of the stored application token file for a host."""
    freebox_path = Store(hass, STORAGE_VERSION, STORAGE_KEY, owner=DOMAIN).path
    return Path(f"{freebox_path}/{slugify(host)}.conf")


def lan_port_translation(
    port: dict[str, Any], translation_key: str
) -> tuple[str, dict[str, str]]:
    """Return the translation key and placeholders of a LAN port entity."""
    # The port name is not part of the documented API
    if name := port.get("name"):
        return translation_key, {"port": name}
    return f"{translation_key}_unnamed", {"port": str(port["id"])}


def _unlink_if_exists(path: Path) -> None:
    """Remove a file if it exists."""
    path.unlink(missing_ok=True)


async def get_api(hass: HomeAssistant, host: str, registration_name: str) -> Freepybox:
    """Get the Freebox API."""
    freebox_path = Store(hass, STORAGE_VERSION, STORAGE_KEY, owner=DOMAIN).path

    if not os.path.exists(freebox_path):
        await hass.async_add_executor_job(os.makedirs, freebox_path)

    token_file = _get_token_file(hass, host)

    return Freepybox(
        {**APP_DESC, "device_name": registration_name}, token_file, API_VERSION
    )


def is_invalid_token_error(error: Exception) -> bool:
    """Return whether an authorization error reports a rejected app token."""
    return bool(
        (matcher := re.search(r"\(APIResponse: (.+)\)$", str(error)))
        and is_json(json_str := matcher.group(1))
        and json.loads(json_str).get("error_code") == "invalid_token"
    )


def is_home_unsupported_error(error: HttpRequestError) -> bool:
    """Return whether the Freebox Home API reports an unavailable endpoint."""
    match = re.search(r"\(APIResponse: (.+)\)$", str(error))
    if not match:
        return False

    try:
        response = json.loads(match.group(1))
    except ValueError, TypeError:
        return False

    return (
        isinstance(response, dict)
        and response.get("error_code") == "invalid_request"
        and re.search(r"\b404\b", str(response.get("msg", ""))) is not None
    )


async def async_forget_registration(hass: HomeAssistant, host: str) -> None:
    """Remove a stored application token for a host, if any.

    The Freebox can reject an application token that Home Assistant still
    considers valid, for example after the router was replaced, factory
    reset, or the application authorization was revoked from the Freebox
    OS settings. When that happens, Home Assistant keeps retrying with the
    same rejected token forever. Removing the stored token forces a fresh
    pairing (and a new "please confirm on your Freebox" prompt) on the
    next attempt.
    """
    token_file = _get_token_file(hass, host)
    await hass.async_add_executor_job(_unlink_if_exists, token_file)


async def get_hosts_list_if_supported(
    fbx_api: Freepybox,
) -> tuple[bool, list[dict[str, Any]]]:
    """Hosts list is not supported when freebox is configured in bridge mode."""
    supports_hosts: bool = True
    fbx_devices: list[dict[str, Any]] = []
    try:
        fbx_interfaces = await fbx_api.lan.get_interfaces() or []
        for interface in fbx_interfaces:
            fbx_devices.extend(
                await fbx_api.lan.get_hosts_list(interface["name"]) or []
            )
    except HttpRequestError as err:
        if (
            (matcher := re.search(r"Request failed \(APIResponse: (.+)\)", str(err)))
            and is_json(json_str := matcher.group(1))
            and (json_resp := json.loads(json_str)).get("error_code") == "nodev"
        ):
            # No need to retry, Host list not available
            supports_hosts = False
            _LOGGER.debug(
                "Host list is not available using bridge mode (%s)",
                json_resp.get("msg"),
            )

        else:
            raise

    return supports_hosts, fbx_devices


class FreeboxRouter:
    """Representation of a Freebox router."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: FreeboxConfigEntry,
        api: Freepybox,
        freebox_config: Mapping[str, Any],
    ) -> None:
        """Initialize a Freebox router."""
        self.hass = hass
        self.config_entry = entry
        self._host = entry.data[CONF_HOST]
        self._port = entry.data[CONF_PORT]

        self._api: Freepybox = api
        self.name: str = freebox_config["model_info"]["pretty_name"]
        self.model_id: str = freebox_config["model_info"]["name"]
        self.mac: str = freebox_config["mac"]
        self._sw_v: str = freebox_config["firmware_version"]
        self._hw_v: str | None = freebox_config.get("board_name")
        self._attrs: dict[str, Any] = {}

        self.supports_hosts = True
        self.devices: dict[str, dict[str, Any]] = {}
        self.disks: dict[int, dict[str, Any]] = {}
        self.supports_raid = True
        self.raids: dict[int, dict[str, Any]] = {}
        self.lan_ports: dict[int, dict[str, Any]] = {}
        # Wi-Fi networks (BSS) keyed by BSSID
        self.wifi_networks: dict[str, dict[str, Any]] = {}
        # Enabled traffic sensors per port, stats are only fetched for these ports
        self.lan_ports_stats_listeners: Counter[int] = Counter()
        self.sensors_temperature: dict[str, int] = {}
        self.sensors_temperature_names: dict[str, str] = {}
        self.sensors_fan: dict[str, int] = {}
        self.sensors_fan_names: dict[str, str] = {}
        self.sensors_connection: dict[str, float | str | None] = {}
        self.call_list: list[dict[str, Any]] = []
        self.home_granted = True
        self.home_devices: dict[str, Any] = {}
        self.listeners: list[Callable[[], None]] = []
        self.available = True

    @callback
    def async_set_available(self, available: bool) -> None:
        """Set whether the Freebox answers and refresh the polled entities."""
        self.available = available
        async_dispatcher_send(self.hass, self.signal_device_update)
        async_dispatcher_send(self.hass, self.signal_sensor_update)

    async def update_all(self, now: datetime | None = None) -> None:
        """Update all Freebox platforms."""
        await self.update_device_trackers()
        await self.update_sensors()
        await self.update_home_devices()

    async def update_device_trackers(self) -> None:
        """Update Freebox devices."""
        new_device = False

        fbx_devices: list[dict[str, Any]] = []

        # Access to Host list not available in bridge mode,
        # API return error_code 'nodev'
        if self.supports_hosts:
            self.supports_hosts, fbx_devices = await get_hosts_list_if_supported(
                self._api
            )

        # Adds the Freebox itself
        fbx_devices.append(
            {
                "primary_name": self.name,
                "l2ident": {"id": self.mac},
                "vendor_name": "Freebox SAS",
                "host_type": "router",
                "active": True,
                "attrs": self._attrs,
            }
        )

        for fbx_device in fbx_devices:
            device_mac = fbx_device["l2ident"]["id"]

            if self.devices.get(device_mac) is None:
                new_device = True

            self.devices[device_mac] = fbx_device

        async_dispatcher_send(self.hass, self.signal_device_update)

        if new_device:
            async_dispatcher_send(self.hass, self.signal_device_new)

    async def update_sensors(self) -> None:
        """Update Freebox sensors."""

        # System sensors
        syst_datas: dict[str, Any] = await self._api.system.get_config()

        # According to the doc `syst_datas["sensors"]` is
        # temperature sensors in celsius degree.
        # Name and id of sensors may vary under Freebox devices.
        for sensor in syst_datas["sensors"]:
            sensor_id = sensor["id"]
            self.sensors_temperature[sensor_id] = sensor.get("value")
            self.sensors_temperature_names[sensor_id] = sensor["name"]

        # Fan speed sensors (rpm). Name and id may vary under Freebox devices.
        for fan in syst_datas.get("fans", []):
            fan_id = fan["id"]
            self.sensors_fan[fan_id] = fan.get("value")
            self.sensors_fan_names[fan_id] = fan["name"]

        # Connection sensors
        connection_datas: dict[str, Any] = await self._api.connection.get_status()
        for sensor_key in CONNECTION_SENSORS_KEYS:
            self.sensors_connection[sensor_key] = connection_datas[sensor_key]
        for sensor_key in CONNECTION_IP_SENSORS_KEYS:
            self.sensors_connection[sensor_key] = connection_datas.get(sensor_key)

        self._attrs = {
            "IPv4": connection_datas.get("ipv4"),
            "IPv6": connection_datas.get("ipv6"),
            "connection_type": connection_datas["media"],
            "uptime": datetime.fromtimestamp(
                round(time.time()) - syst_datas["uptime_val"]
            ),
            "firmware_version": self._sw_v,
            "serial": syst_datas["serial"],
        }

        self.call_list = await self._api.call.get_calls_log()

        await self._update_disks_sensors()
        await self._update_raids_sensors()
        await self._update_lan_ports_sensors()
        await self._update_wifi_sensors()

        async_dispatcher_send(self.hass, self.signal_sensor_update)

    async def _update_disks_sensors(self) -> None:
        """Update Freebox disks."""
        # None at first request
        fbx_disks: list[dict[str, Any]] = await self._api.storage.get_disks() or []

        # Rebuilt from scratch so that disks that disappeared are dropped
        disks: dict[int, dict[str, Any]] = {}
        for fbx_disk in fbx_disks:
            disk: dict[str, Any] = {**fbx_disk}
            disk_part: dict[int, dict[str, Any]] = {}
            for fbx_disk_part in fbx_disk["partitions"]:
                disk_part[fbx_disk_part["id"]] = fbx_disk_part
            disk["partitions"] = disk_part
            disks[fbx_disk["id"]] = disk
        self.disks = disks

    async def _update_raids_sensors(self) -> None:
        """Update Freebox raids."""
        # None at first request
        if not self.supports_raid:
            return

        try:
            fbx_raids: list[dict[str, Any]] = await self._api.storage.get_raids() or []
        except HttpRequestError:
            self.supports_raid = False
            _LOGGER.warning(
                "Router %s API does not support RAID",
                self.name,
            )
            return

        for fbx_raid in fbx_raids:
            self.raids[fbx_raid["id"]] = fbx_raid

    async def _update_lan_ports_sensors(self) -> None:
        """Update Freebox LAN ports status and traffic."""
        fbx_ports: list[dict[str, Any]] = await self._api.switch.get_status() or []
        stats_port_ids = [
            port["id"]
            for port in fbx_ports
            if self.lan_ports_stats_listeners[port["id"]]
        ]
        stats = dict(
            zip(
                stats_port_ids,
                await asyncio.gather(
                    *(self._get_lan_port_stats(i) for i in stats_port_ids)
                ),
                strict=True,
            )
        )
        for fbx_port in fbx_ports:
            port_id = fbx_port["id"]
            self.lan_ports[port_id] = {**fbx_port, "stats": stats.get(port_id)}

    async def _get_lan_port_stats(
        self, port_id: int
    ) -> dict[str, Any] | LanPortStatsFailed:
        """Return the stats of a LAN port, or LAN_PORT_STATS_FAILED."""
        try:
            return await self._api.switch.get_port_stats(port_id)
        except (HttpRequestError, ClientError, TimeoutError) as err:
            _LOGGER.debug("Failed to get the stats of LAN port %s: %r", port_id, err)
            return LAN_PORT_STATS_FAILED

    async def _update_wifi_sensors(self) -> None:
        """Update the number of clients of each Wi-Fi network."""
        try:
            fbx_bss: list[dict[str, Any]] = await self._api.wifi.get_bss() or []
        except (HttpRequestError, ClientError, TimeoutError) as err:
            _LOGGER.debug("Failed to get the Wi-Fi networks: %r", err)
            self.wifi_networks = {}
            return

        # The response also holds the Wi-Fi keys, only keep what the sensors need
        self.wifi_networks = {
            bss["id"]: {
                "ssid": bss["config"]["ssid"],
                "band": bss["status"].get("band"),
                "sta_count": bss["status"].get("sta_count"),
            }
            for bss in fbx_bss
        }

    async def update_home_devices(self) -> None:
        """Update Home devices (alarm, light, sensor, switch, remote ...)."""
        if not self.home_granted:
            return

        try:
            home_nodes: list[Any] = await self.home.get_home_nodes() or []
        except HttpRequestError as err:
            self.home_granted = False
            if is_home_unsupported_error(err):
                _LOGGER.debug("Freebox Home API endpoint is unavailable: %s", err)
            else:
                _LOGGER.warning("Freebox Home API request failed: %s", err)
            return

        new_device = False
        for home_node in home_nodes:
            if home_node["category"] in HOME_COMPATIBLE_CATEGORIES:
                if self.home_devices.get(home_node["id"]) is None:
                    new_device = True
                self.home_devices[home_node["id"]] = home_node

        async_dispatcher_send(self.hass, self.signal_home_device_update)

        if new_device:
            async_dispatcher_send(self.hass, self.signal_home_device_new)

    async def reboot(self) -> None:
        """Reboot the Freebox."""
        await self._api.system.reboot()

    async def close(self) -> None:
        """Close the connection."""
        with suppress(NotOpenError):
            await self._api.close()

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device information."""
        return DeviceInfo(
            configuration_url=f"https://{self._host}:{self._port}/",
            connections={(CONNECTION_NETWORK_MAC, self.mac)},
            identifiers={(DOMAIN, self.mac)},
            manufacturer="Freebox SAS",
            name=self.name,
            model=self.name,
            model_id=self.model_id,
            sw_version=self._sw_v,
            hw_version=self._hw_v,
        )

    @property
    def signal_device_new(self) -> str:
        """Event specific per Freebox entry to signal new device."""
        return f"{DOMAIN}-{self._host}-device-new"

    @property
    def signal_home_device_new(self) -> str:
        """Event specific per Freebox entry to signal new home device."""
        return f"{DOMAIN}-{self._host}-home-device-new"

    @property
    def signal_device_update(self) -> str:
        """Event specific per Freebox entry to signal updates in devices."""
        return f"{DOMAIN}-{self._host}-device-update"

    @property
    def signal_sensor_update(self) -> str:
        """Event specific per Freebox entry to signal updates in sensors."""
        return f"{DOMAIN}-{self._host}-sensor-update"

    @property
    def signal_home_device_update(self) -> str:
        """Event specific per Freebox entry to signal update in home devices."""
        return f"{DOMAIN}-{self._host}-home-device-update"

    @property
    def sensors(self) -> dict[str, Any]:
        """Return sensors."""
        return {
            **self.sensors_temperature,
            **self.sensors_fan,
            **self.sensors_connection,
        }

    @property
    def call(self) -> Call:
        """Return the call."""
        return self._api.call

    @property
    def wifi(self) -> Wifi:
        """Return the wifi."""
        return self._api.wifi

    @property
    def home(self) -> Home:
        """Return the home."""
        return self._api.home
