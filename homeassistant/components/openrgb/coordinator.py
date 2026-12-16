"""DataUpdateCoordinator for OpenRGB."""

import asyncio
from collections import defaultdict
import logging
from typing import TypedDict, override

from openrgb import OpenRGBClient
from openrgb.orgb import Device

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.file import WriteError

from .const import (
    CONNECTION_ERRORS,
    DEFAULT_CLIENT_NAME,
    DOMAIN,
    SCAN_INTERVAL,
    UID_SEPARATOR,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


class StoredSlot(TypedDict):
    """Persisted raw path and controller name for a device slot."""

    location: str
    name: str | None


type OpenRGBConfigEntry = ConfigEntry[OpenRGBCoordinator]
type SlotStorageData = dict[str, dict[str, StoredSlot]]


def create_slot_store(hass: HomeAssistant, entry_id: str) -> Store[SlotStorageData]:
    """Return the slot-assignment store for a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def normalize_serial(serial: str | None) -> str:
    """Return a normalized serial string, or empty string when absent.

    Devices that cannot report a serial may return whitespace padding, and
    "none" is the placeholder written for a serial the device did not report.
    """
    normalized = (serial or "").strip()
    return "" if normalized == "none" else normalized


def _names_match(saved_name: str | None, device_name: str) -> bool:
    """Return True if a stored slot name matches the live controller name.

    Migration seeds names from the device registry, where get_device_name()
    may have appended a numeric suffix (e.g. "ENE DRAM 1") for controllers
    that share a raw name. Accept that suffixed form so migrated slots match
    the live controller without confusing differently named models.
    """
    if saved_name is None or saved_name == device_name:
        return True
    prefix = f"{device_name} "
    return saved_name.startswith(prefix) and saved_name.removeprefix(prefix).isdigit()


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
        self._slot_store = create_slot_store(hass, self.entry_id)
        self._location_slots: dict[str, dict[int, tuple[str, str | None]]] = {}
        self._slots_dirty = False

        config_entry.async_on_unload(self.async_client_disconnect)

    @override
    async def _async_setup(self) -> None:
        """Set up the coordinator by loading slot assignments and connecting."""
        if stored := await self._slot_store.async_load():
            self._location_slots = {
                group_key: {
                    int(slot_idx): (record["location"], record["name"])
                    for slot_idx, record in slots.items()
                }
                for group_key, slots in stored.items()
            }
        self._slots_dirty = False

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

            # Build stable keys and persist any slot updates before releasing lock
            device_map = self._build_device_map(self.client.devices)
            if self._slots_dirty:
                try:
                    await self._slot_store.async_save(
                        {
                            group_key: {
                                str(slot_idx): {"location": raw_loc, "name": name}
                                for slot_idx, (raw_loc, name) in slots.items()
                            }
                            for group_key, slots in self._location_slots.items()
                        }
                    )
                except (OSError, WriteError) as err:
                    _LOGGER.warning(
                        "Failed to persist OpenRGB slot assignments: %s", err
                    )
                else:
                    self._slots_dirty = False

            return device_map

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
        bus indices so each keeps a distinct unique ID. Remembered slot-to-path
        assignments are matched at most once per refresh and persisted so
        disconnects, duplicate raw paths, or reloads do not shift or collapse
        remaining devices. The controller name is remembered per slot as well,
        so devices that share a generic description but report different names
        never take over each other's slot when their paths change.
        """
        grouped: dict[str, list[tuple[str, Device]]] = defaultdict(list)
        serialized_counts: dict[str, int] = defaultdict(int)
        device_map: dict[str, Device] = {}

        for device in devices:
            serial = normalize_serial(device.metadata.serial)
            raw_location = device.metadata.location or "none"
            base_location = stable_location(raw_location)

            group_key = UID_SEPARATOR.join(
                (
                    device.type.name,
                    device.metadata.vendor or "none",
                    device.metadata.description or "none",
                    serial or "none",
                    base_location,
                )
            )
            if serial:
                # Serialized devices already have a stable hardware identifier;
                # bypass slot storage and name matching so controller renames
                # always keep their v2 index-0 key.
                slot_index = serialized_counts[group_key]
                serialized_counts[group_key] = slot_index + 1
                device_map[self._get_device_key(device, index=slot_index)] = device
                continue

            grouped[group_key].append((raw_location, device))

        for group_key, items in grouped.items():
            slots = self._location_slots.setdefault(group_key, {})
            matched_items: set[int] = set()
            active_slots: set[int] = set()

            # Pass 1: match each remembered slot at most once against live paths
            for slot_index, (saved_location, saved_name) in sorted(slots.items()):
                for item_idx, (raw_location, device) in enumerate(items):
                    if (
                        item_idx not in matched_items
                        and raw_location == saved_location
                        and _names_match(saved_name, device.name)
                    ):
                        matched_items.add(item_idx)
                        active_slots.add(slot_index)
                        if saved_name != device.name:
                            slots[slot_index] = (saved_location, device.name)
                            self._slots_dirty = True
                        device_map[self._get_device_key(device, index=slot_index)] = (
                            device
                        )
                        break

            # Pass 2: assign unmatched live devices to a free slot, preferring one
            # last held by a device with the same name and never taking a slot
            # remembered for a differently named device
            for item_idx, (raw_location, device) in enumerate(items):
                if item_idx in matched_items:
                    continue
                same_name = [
                    idx
                    for idx, (_, name) in slots.items()
                    if idx not in active_slots
                    and name is not None
                    and _names_match(name, device.name)
                ]
                if same_name:
                    slot_index = min(same_name)
                else:
                    slot_index = 0
                    while slot_index in active_slots or (
                        slot_index in slots and slots[slot_index][1] is not None
                    ):
                        slot_index += 1
                active_slots.add(slot_index)

                if slots.get(slot_index) != (raw_location, device.name):
                    slots[slot_index] = (raw_location, device.name)
                    self._slots_dirty = True
                device_map[self._get_device_key(device, index=slot_index)] = device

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
