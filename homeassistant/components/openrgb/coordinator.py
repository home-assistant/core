"""DataUpdateCoordinator for OpenRGB."""

import asyncio
from collections import defaultdict
import logging
from typing import NotRequired, TypedDict, override

from openrgb import OpenRGBClient
from openrgb.orgb import Device

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.file import WriteError
from homeassistant.util.hass_dict import HassKey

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
    name_from_registry: NotRequired[bool]
    channel: NotRequired[int]
    conflict: NotRequired[bool]
    retired: NotRequired[bool]


type OpenRGBConfigEntry = ConfigEntry[OpenRGBCoordinator]
type SlotStorageData = dict[str, dict[str, StoredSlot]]

# Slot assignments whose write failed, kept so a reload does not restore stale paths
PENDING_SLOTS: HassKey[dict[str, SlotStorageData]] = HassKey(f"{DOMAIN}_pending_slots")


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


def _names_match(slot: StoredSlot, device_name: str) -> bool:
    """Return True if a stored slot name matches the live controller name.

    Only names seeded from the registry may have a generated numeric suffix.
    """
    saved_name = slot["name"]
    if saved_name is None or saved_name == device_name:
        return True
    if not slot.get("name_from_registry"):
        return False
    prefix = f"{device_name} "
    return saved_name.startswith(prefix) and saved_name.removeprefix(prefix).isdigit()


def _conflicting_migration_items(
    slot: StoredSlot, items: list[tuple[str, Device]]
) -> set[int]:
    """Return live items that conflict with an exact migrated name at its old path."""
    saved_name = slot["name"]
    if not slot.get("name_from_registry") or saved_name is None:
        return set()

    exact_items = {
        item_idx
        for item_idx, (_, device) in enumerate(items)
        if device.name == saved_name
    }
    suffix_items = {
        item_idx
        for item_idx, (raw_location, device) in enumerate(items)
        if raw_location == slot["location"]
        and device.name != saved_name
        and _names_match(slot, device.name)
    }
    return exact_items | suffix_items if exact_items and suffix_items else set()


def _slot_match_priority(
    slot: StoredSlot, raw_location: str, device: Device, channel: int
) -> int | None:
    """Return the matching priority for a device and stored slot."""
    exact_name = slot["name"] is not None and slot["name"] == device.name
    same_path = raw_location == slot["location"]
    if same_path and slot.get("channel") == channel and _names_match(slot, device.name):
        return -1
    if same_path and (slot["name"] is None or exact_name):
        return 0
    if exact_name:
        return 1
    if slot["name"] is not None and _names_match(slot, device.name):
        return 2 if same_path else 3
    if same_path:
        # A connected controller renamed in place, e.g. by an OpenRGB update
        return 4
    return None


def _collect_slot_matches(
    group_key: str,
    slots: dict[int, StoredSlot],
    items: list[tuple[str, Device]],
    channels: list[int],
    bound_slots: set[tuple[str, int]],
) -> list[tuple[int, bool, int, int, int]]:
    """Build ranked candidate matches between stored slots and live devices."""
    slot_names = {slot["name"] for slot in slots.values() if not slot.get("retired")}
    slot_matches: list[tuple[int, bool, int, int, int]] = []
    for slot_index, slot in sorted(slots.items()):
        if slot.get("conflict") or slot.get("retired"):
            continue
        matching_paths = (
            {loc for loc, dev in items if _names_match(slot, dev.name)}
            if slot.get("name_from_registry")
            else set()
        )
        for item_idx, (raw_location, device) in enumerate(items):
            if (
                priority := _slot_match_priority(
                    slot, raw_location, device, channels[item_idx]
                )
            ) is None or (
                priority == 4
                and (
                    (group_key, slot_index) not in bound_slots
                    or device.name in slot_names
                )
            ):
                continue

            # Prefer the saved channel when a composite controller moved
            channel_mismatch = (
                slot.get("channel", channels[item_idx]) != channels[item_idx]
            )
            # v2 kept the last controller among those sharing a legacy key
            selection_order = (
                -item_idx
                if slot.get("name_from_registry")
                and (raw_location == slot["location"] or len(matching_paths) == 1)
                and _names_match(slot, device.name)
                else item_idx
            )
            slot_matches.append(
                (
                    priority,
                    channel_mismatch,
                    slot_index,
                    selection_order,
                    item_idx,
                )
            )
    return slot_matches


def _ambiguous_match(
    slot_matches: list[tuple[int, bool, int, int, int]],
    match: tuple[int, bool, int, int, int],
    active_slots: set[int],
    claimed_items: set[int],
) -> tuple[set[int], set[int]]:
    """Return tied slots and items when more free slots tie than live items.

    Such a cross-path match cannot establish which remembered device moved.
    """
    priority, mismatch, _, _, item_idx = match
    edges = [
        (slot_index, i)
        for p, m, slot_index, _, i in slot_matches
        if (p, m) == (priority, mismatch)
        and slot_index not in active_slots
        and i not in claimed_items
    ]
    tied_items = {item_idx}
    tied_slots: set[int] = set()
    while True:
        next_slots = {s for s, i in edges if i in tied_items}
        next_items = {i for s, i in edges if s in next_slots}
        if next_slots == tied_slots and next_items == tied_items:
            break
        tied_slots = next_slots
        tied_items = next_items
    return (
        (tied_slots, tied_items)
        if len(tied_slots) > len(tied_items)
        else (set(), set())
    )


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
        self._location_slots: dict[str, dict[int, StoredSlot]] = {}
        self._bound_slots: set[tuple[str, int]] = set()
        self._slots_dirty = False

        config_entry.async_on_unload(self.async_client_disconnect)

    @override
    async def _async_setup(self) -> None:
        """Set up the coordinator by loading slot assignments and connecting."""
        pending = self.hass.data.get(PENDING_SLOTS, {}).get(self.entry_id)
        if stored := pending or await self._slot_store.async_load():
            self._location_slots = {
                group_key: {int(slot_idx): slot for slot_idx, slot in slots.items()}
                for group_key, slots in stored.items()
            }
        self._slots_dirty = pending is not None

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
                reconnected = await self.hass.async_add_executor_job(
                    self._client_update
                )
            except CONNECTION_ERRORS as err:
                # Devices may change before the next successful update
                self._bound_slots.clear()
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="communication_error",
                    translation_placeholders={
                        "server_address": self.server_address,
                        "error": str(err),
                    },
                ) from err

            if reconnected:
                # Devices may have changed while disconnected
                self._bound_slots.clear()

            # Build stable keys and persist any slot updates before releasing lock
            persisted_slots = {
                group_key: slots.copy()
                for group_key, slots in self._location_slots.items()
            }
            was_dirty = self._slots_dirty
            device_map = self._build_device_map(self.client.devices)
            if self._slots_dirty:
                try:
                    await self._async_save_slots()
                except (OSError, WriteError) as err:
                    _LOGGER.warning(
                        "Failed to persist OpenRGB slot assignments: %s", err
                    )
                    pending_updates = {
                        group_key: {
                            slot_idx: slot
                            for slot_idx, slot in slots.items()
                            if slot_idx in persisted_slots.get(group_key, {})
                            and not slot.get("retired")
                            and slot != persisted_slots[group_key][slot_idx]
                        }
                        for group_key, slots in self._location_slots.items()
                    }
                    self._location_slots = persisted_slots
                    for group_key, updates in pending_updates.items():
                        self._location_slots.setdefault(group_key, {}).update(updates)
                    self._slots_dirty = was_dirty or any(pending_updates.values())
                    if self._slots_dirty:
                        self.hass.data.setdefault(PENDING_SLOTS, {})[self.entry_id] = (
                            self._serialize_location_slots()
                        )
                    device_map = self._build_device_map(
                        self.client.devices, persist_changes=False
                    )

            return device_map

    def _serialize_location_slots(self) -> SlotStorageData:
        """Return slot assignments in the format expected by the store."""
        return {
            group_key: {str(slot_idx): slot for slot_idx, slot in slots.items()}
            for group_key, slots in self._location_slots.items()
        }

    async def _async_save_slots(self) -> None:
        """Persist slot assignments and drop any pending copy kept for reloads."""
        await self._slot_store.async_save(self._serialize_location_slots())
        self._slots_dirty = False
        self.hass.data.get(PENDING_SLOTS, {}).pop(self.entry_id, None)

    def _slot_device_key(
        self, group_key: str, slot_index: int, slot: StoredSlot
    ) -> str:
        """Return the device key a stored slot is published under."""
        location = stable_location(slot["location"], index=slot_index)
        group_prefix, _ = group_key.rsplit(UID_SEPARATOR, 1)
        return UID_SEPARATOR.join((self.entry_id, group_prefix, location))

    async def async_retire_slots(self, device_keys: set[str]) -> bool:
        """Retire stored slots of removed devices that are not connected."""
        async with self.client_lock:
            if any(device_key in self.data for device_key in device_keys):
                return False

            previous_slots = {
                group_key: slots.copy()
                for group_key, slots in self._location_slots.items()
            }
            was_dirty = self._slots_dirty
            retired = False
            for group_key, slots in self._location_slots.items():
                for slot_index, slot in list(slots.items()):
                    if (
                        not slot.get("retired")
                        and self._slot_device_key(group_key, slot_index, slot)
                        in device_keys
                    ):
                        slots[slot_index] = {**slot, "retired": True}
                        retired = True
            if not retired:
                return True

            try:
                await self._async_save_slots()
            except (OSError, WriteError) as err:
                self._location_slots = previous_slots
                self._slots_dirty = was_dirty
                _LOGGER.warning("Failed to retire OpenRGB slot assignments: %s", err)
                return False

            return True

    def _client_update(self) -> bool:
        """Update the client, returning True if it had to reconnect."""
        try:
            self.client.update()
        except CONNECTION_ERRORS:
            # Try to reconnect once
            self.client.disconnect()
            self.client.connect()
            self.client.update()
            return True
        return False

    def _build_device_map(
        self, devices: list[Device], *, persist_changes: bool = True
    ) -> dict[str, Device]:
        """Build a mapping of stable device keys to devices.

        Identical devices that share the same normalized location (for example,
        multiple serial-less peripherals on HID or I2C) are assigned sequential
        bus indices so each keeps a distinct unique ID. Remembered slot-to-path
        assignments are matched at most once per refresh and persisted so
        disconnects, duplicate raw paths, or reloads do not shift or collapse
        remaining devices. The controller name is remembered per slot as well,
        so devices that share a generic description but report different names
        never take over each other's slot when their paths change. Controllers
        sharing a raw path are told apart by their position at that path, and a
        controller that stays connected keeps its slot if renamed in place.

        A migrated slot whose registry name matches both a suffixed controller at
        its legacy path and a controller of that exact name elsewhere is marked
        conflicting and kept unbound, while both controllers are published under
        fresh slots.
        """
        grouped: dict[str, list[tuple[str, Device]]] = defaultdict(list)
        bound_slots: set[tuple[str, int]] = set()
        device_map: dict[str, Device] = {}

        for device in devices:
            serial = normalize_serial(device.metadata.serial)
            if serial:
                # Serialized devices already have a stable hardware identifier;
                # bypass slot storage and name matching so they always preserve
                # v2's index-0 key even if the controller name changes.
                device_map[self._get_device_key(device)] = device
                continue

            raw_location = device.metadata.location or "none"
            base_location = stable_location(raw_location)

            group_key = UID_SEPARATOR.join(
                (
                    device.type.name,
                    device.metadata.vendor or "none",
                    device.metadata.description or "none",
                    "none",
                    base_location,
                )
            )
            grouped[group_key].append((raw_location, device))

        for group_key, items in grouped.items():
            slots = self._location_slots.get(group_key)
            if slots is None:
                if not persist_changes:
                    continue
                slots = self._location_slots[group_key] = {}
            if not slots and not persist_changes:
                continue
            matched_items: set[int] = set()
            unbound_items: set[int] = set()
            active_slots: set[int] = set()
            channels: list[int] = []
            path_counts: defaultdict[str, int] = defaultdict(int)
            for raw_location, _ in items:
                channels.append(path_counts[raw_location])
                path_counts[raw_location] += 1

            for slot_index, slot in slots.items():
                if (
                    persist_changes
                    and not slot.get("conflict")
                    and not slot.get("retired")
                    and _conflicting_migration_items(slot, items)
                ):
                    slots[slot_index] = {**slot, "conflict": True}
                    self._slots_dirty = True

            slot_matches = _collect_slot_matches(
                group_key,
                slots,
                items,
                channels,
                self._bound_slots,
            )

            ambiguous_slots: set[int] = set()
            # Exact names across the group take precedence over migration suffixes.
            for match in sorted(slot_matches):
                priority, _, slot_index, _, item_idx = match
                if (
                    slot_index in active_slots
                    or item_idx in matched_items
                    or (slot_index in ambiguous_slots and priority < 4)
                ):
                    continue
                if priority >= 1:
                    tied_slots, ambiguous = _ambiguous_match(
                        slot_matches, match, active_slots, matched_items
                    )
                    if ambiguous:
                        # Retire tied slots and publish under fresh ones instead of guessing
                        ambiguous_slots.update(tied_slots)
                        matched_items.update(ambiguous)
                        unbound_items.update(ambiguous)
                        continue
                raw_location, device = items[item_idx]
                slot = slots[slot_index]
                matched_items.add(item_idx)
                active_slots.add(slot_index)
                updated_slot: StoredSlot = {
                    "location": raw_location,
                    "name": device.name,
                }
                if path_counts[raw_location] > 1 or "channel" in slot:
                    updated_slot["channel"] = channels[item_idx]
                if persist_changes and updated_slot != slot:
                    slots[slot_index] = updated_slot
                    self._slots_dirty = True
                bound_slots.add((group_key, slot_index))
                device_map[self._get_device_key(device, index=slot_index)] = device

            if persist_changes:
                for slot_index in ambiguous_slots - active_slots:
                    slots[slot_index] = {**slots[slot_index], "retired": True}
                    self._slots_dirty = True

            # Assign remaining devices to the first free slot.
            for item_idx, (raw_location, device) in enumerate(items):
                if item_idx in matched_items and item_idx not in unbound_items:
                    continue
                if not persist_changes:
                    continue
                slot_index = 0
                while slot_index in active_slots or (
                    slot_index in slots
                    and (
                        slots[slot_index].get("retired")
                        or slots[slot_index]["name"] is not None
                    )
                ):
                    slot_index += 1
                new_slot: StoredSlot = {"location": raw_location, "name": device.name}
                if path_counts[raw_location] > 1:
                    new_slot["channel"] = channels[item_idx]
                if slots.get(slot_index) != new_slot:
                    slots[slot_index] = new_slot
                    self._slots_dirty = True
                active_slots.add(slot_index)
                bound_slots.add((group_key, slot_index))
                device_map[self._get_device_key(device, index=slot_index)] = device

        self._bound_slots = bound_slots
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
