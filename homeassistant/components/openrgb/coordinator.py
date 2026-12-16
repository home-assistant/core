"""DataUpdateCoordinator for OpenRGB."""

import asyncio
from collections import defaultdict
import logging
from typing import override

from openrgb import OpenRGBClient
from openrgb.orgb import Device

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONNECTION_ERRORS,
    DEFAULT_CLIENT_NAME,
    DOMAIN,
    SCAN_INTERVAL,
    UID_SEPARATOR,
)

_LOGGER = logging.getLogger(__name__)

type OpenRGBConfigEntry = ConfigEntry[OpenRGBCoordinator]


def normalize_serial(serial: str | None) -> str:
    """Return a normalized serial string, or empty string when absent.

    Devices that cannot report a serial may return whitespace padding, and
    "none" is the placeholder written for a serial the device did not report.
    """
    normalized = (serial or "").strip()
    return "" if normalized == "none" else normalized


def stable_location(location: str, index: int = 0) -> str:
    """Return the location with any unstable part replaced.

    Some locations hold the path the device is currently reached through, which
    the system reassigns when the device reconnects and on every reboot. A HID or
    USB location is entirely such a path, for example "HID: /dev/hidraw14", so it
    is replaced with a bus-prefixed constant carrying an index ("hid_0",
    "hid_1", ...). An I2C location is "I2C: <bus>, <address>", where Linux
    renumbers the bus but the address is fixed, so only the bus is replaced
    ("i2c_0, <address>", "i2c_1, <address>", ...).

    OpenRGB applies the same reasoning when matching a saved profile to a live
    controller, ignoring a HID location outright and comparing only the text
    after the last ", " of an I2C one:
    https://gitlab.com/CalcProgrammer1/OpenRGB/-/blob/f03b3472ea6291d005fa72fb628cdf411ebe24cd/ProfileManager.cpp#L1318-1347

    When multiple otherwise identical devices report no serial and share the
    same normalized location, the caller passes a sequential index so each
    device keeps a distinct unique ID instead of collapsing onto one entity.
    """
    if location.startswith("HID: "):
        return f"hid_{index}"
    if location.startswith("USB: "):
        return f"usb_{index}"
    if location.startswith("I2C: "):
        _, separator, address = location.rpartition(", ")
        return f"i2c_{index}, {address}" if separator else location
    return location


class OpenRGBCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Class to manage fetching OpenRGB data."""

    client: OpenRGBClient

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OpenRGBConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=0.5, immediate=False
            ),
        )
        self.host = config_entry.data[CONF_HOST]
        self.port = config_entry.data[CONF_PORT]
        self.entry_id = config_entry.entry_id
        self.server_address = f"{self.host}:{self.port}"
        self.client_lock = asyncio.Lock()
        self._location_indices: dict[
            tuple[str, str, str, str, str], dict[str, int]
        ] = {}

        config_entry.async_on_unload(self.async_client_disconnect)

    @override
    async def _async_setup(self) -> None:
        """Set up the coordinator by connecting to the OpenRGB SDK server."""
        try:
            self.client = await self.hass.async_add_executor_job(
                OpenRGBClient,
                self.host,
                self.port,
                DEFAULT_CLIENT_NAME,
            )
        except CONNECTION_ERRORS as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={
                    "server_address": self.server_address,
                    "error": str(err),
                },
            ) from err

    @override
    async def _async_update_data(self) -> dict[str, Device]:
        """Fetch data from OpenRGB."""
        async with self.client_lock:
            try:
                await self.hass.async_add_executor_job(self._client_update)
            except CONNECTION_ERRORS as err:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="communication_error",
                    translation_placeholders={
                        "server_address": self.server_address,
                        "error": str(err),
                    },
                ) from err

        # Return devices indexed by their stable key
        return self._build_device_map(self.client.devices)

    def _client_update(self) -> None:
        try:
            self.client.update()
        except CONNECTION_ERRORS:
            # Try to reconnect once
            self.client.disconnect()
            self.client.connect()
            self.client.update()

    def _build_device_map(self, devices: list[Device]) -> dict[str, Device]:
        """Build a mapping of stable device keys to devices.

        Identical devices that share the same normalized location (for example,
        multiple serial-less peripherals on HID or I2C) are assigned sequential
        bus indices so each keeps a distinct unique ID. Existing raw-location to
        index assignments are preserved across refreshes so disconnecting or
        reordering one device does not shift another device onto its slot.
        """
        grouped: dict[tuple[str, str, str, str, str], list[tuple[str, Device]]] = (
            defaultdict(list)
        )

        for device in devices:
            serial = normalize_serial(device.metadata.serial)
            raw_location = device.metadata.location or "none"
            base_location = stable_location(raw_location)

            group = (
                device.type.name,
                device.metadata.vendor or "none",
                device.metadata.description or "none",
                serial or "none",
                base_location,
            )
            grouped[group].append((raw_location, device))

        device_map: dict[str, Device] = {}

        for group, items in grouped.items():
            known = self._location_indices.setdefault(group, {})
            active_indices: set[int] = set()
            unassigned: list[tuple[str, Device]] = []

            # Pass 1: preserve index for every live device whose path is already known
            for raw_location, device in items:
                if raw_location in known:
                    index = known[raw_location]
                    active_indices.add(index)
                    device_map[self._get_device_key(device, index=index)] = device
                else:
                    unassigned.append((raw_location, device))

            # Pass 2: assign remaining devices to the lowest unused live index
            next_index = 0
            for raw_location, device in unassigned:
                while next_index in active_indices:
                    next_index += 1
                index = next_index
                active_indices.add(index)
                next_index += 1

                # Replace any stale path that previously held this recycled slot
                for stale_loc, stale_idx in list(known.items()):
                    if stale_idx == index:
                        del known[stale_loc]
                known[raw_location] = index
                device_map[self._get_device_key(device, index=index)] = device

        return device_map

    def _get_device_key(self, device: Device, index: int = 0) -> str:
        """Build a stable device key.

        Note: the OpenRGB device.id is intentionally not used because it is just
        a positional index that can change when devices are added or removed.
        """
        serial = normalize_serial(device.metadata.serial)
        location = stable_location(device.metadata.location or "none", index=index)

        parts = (
            self.entry_id,
            device.type.name,
            device.metadata.vendor or "none",
            device.metadata.description or "none",
            serial or "none",
            location,
        )
        # Double pipe is readable and is unlikely to appear in metadata
        return UID_SEPARATOR.join(parts)

    async def async_client_disconnect(self, *args) -> None:
        """Disconnect the OpenRGB client."""
        if not hasattr(self, "client"):
            # If async_config_entry_first_refresh failed, client will not exist
            return

        async with self.client_lock:
            await self.hass.async_add_executor_job(self.client.disconnect)

    def get_client_protocol_version(self) -> str:
        """Get the OpenRGB client protocol version."""
        return f"{self.client.protocol_version} (Protocol)"

    def get_device_name(self, device_key: str) -> str:
        """Get device name with suffix if there are duplicates."""
        device = self.data[device_key]
        device_name = device.name

        devices_with_same_name = [
            (key, dev) for key, dev in self.data.items() if dev.name == device_name
        ]

        if len(devices_with_same_name) == 1:
            return device_name

        # Sort duplicates by device.id
        devices_with_same_name.sort(key=lambda x: x[1].id)

        # Return name with numeric suffix based on the sorted order
        for idx, (key, _) in enumerate(devices_with_same_name, start=1):
            if key == device_key:
                return f"{device_name} {idx}"

        # Should never reach here, but just in case
        return device_name  # pragma: no cover
