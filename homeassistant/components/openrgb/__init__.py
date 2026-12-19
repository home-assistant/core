"""The OpenRGB integration."""

from collections import defaultdict
import logging
from typing import Any

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.util.file import WriteError

from .const import DOMAIN, UID_SEPARATOR
from .coordinator import (
    OpenRGBConfigEntry,
    OpenRGBCoordinator,
    SlotStorageData,
    create_slot_store,
    normalize_serial,
    stable_location,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.LIGHT, Platform.SELECT]


def _stable_key(old_key: str) -> str | None:
    """Replace the unstable part of a device key's location; see stable_location.

    Keys that are not in the device shape, such as the SDK server device and the
    profile select entity, are left alone, as are devices that report no serial.
    Returns None when nothing changes.
    """
    # Device keys are entry_id||TYPE||vendor||description||serial||location
    parts = old_key.split(UID_SEPARATOR)
    if len(parts) != 6:
        return None

    entry_id, device_type, vendor, description, serial, location = parts

    # "none" is what the key builder writes for a value the device did not
    # report, so it means absent rather than being a usable discriminator
    serial = normalize_serial(serial)

    if serial:
        location = stable_location(location)

    new_key = UID_SEPARATOR.join(
        (entry_id, device_type, vendor, description, serial or "none", location)
    )
    return new_key if new_key != old_key else None


def _build_v3_key_map(
    keys: set[str],
    device_names: dict[str, str | None],
) -> tuple[dict[str, str], SlotStorageData]:
    """Map unambiguous legacy serial-less device keys to stable keys.

    Migration runs before connecting to the OpenRGB SDK server, so groups with
    more than one legacy key (either multiple identical serial-less devices or
    stale paths left by earlier reconnects) cannot be matched to live hardware
    safely and are left untouched rather than risking a stale key taking slot 0
    or swapping two identical devices. For unambiguous singleton groups, the
    legacy raw path and device name (when available) are also returned so slot
    0 stays bound to that hardware if additional devices appear at setup.
    """
    grouped: dict[tuple[str, str, str, str, str, str], list[tuple[str, str]]] = (
        defaultdict(list)
    )

    for old_key in keys:
        parts = old_key.split(UID_SEPARATOR)
        if len(parts) != 6:
            continue

        entry_id, device_type, vendor, description, serial, location = parts
        if normalize_serial(serial):
            continue

        base_location = stable_location(location)
        if base_location == location:
            continue

        group = (entry_id, device_type, vendor, description, "none", base_location)
        grouped[group].append((location, old_key))

    key_map: dict[str, str] = {}
    initial_slots: SlotStorageData = {}
    for (
        entry_id,
        device_type,
        vendor,
        description,
        serial,
        base_location,
    ), items in grouped.items():
        if len(items) != 1:
            _LOGGER.debug(
                "Skipping v3 migration for ambiguous serial-less group %s/%s (%d keys)",
                vendor,
                description,
                len(items),
            )
            continue

        raw_location, old_key = items[0]
        new_key = UID_SEPARATOR.join(
            (entry_id, device_type, vendor, description, serial, base_location)
        )
        if new_key != old_key:
            key_map[old_key] = new_key
            group_key = UID_SEPARATOR.join(
                (device_type, vendor, description, serial, base_location)
            )
            initial_slots[group_key] = {
                "0": {
                    "location": raw_location,
                    "name": device_names.get(old_key),
                    "name_from_registry": True,
                }
            }

    return key_map, initial_slots


async def _async_apply_key_migrations(
    hass: HomeAssistant,
    entry: OpenRGBConfigEntry,
    key_map: dict[str, str],
) -> None:
    """Apply a mapping of old->new device keys to entity and device registries."""
    entity_registry = er.async_get(hass)

    @callback
    def _migrate_entity(entity_entry: er.RegistryEntry) -> dict[str, Any] | None:
        new_key = key_map.get(entity_entry.unique_id)
        if new_key is None:
            return None
        if entity_registry.async_get_entity_id(
            entity_entry.domain, entity_entry.platform, new_key
        ):
            _LOGGER.debug(
                "Not migrating %s, the stable unique ID is already in use",
                entity_entry.entity_id,
            )
            return None
        return {"new_unique_id": new_key}

    await er.async_migrate_entries(hass, entry.entry_id, _migrate_entity)

    device_registry = dr.async_get(hass)
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        new_identifiers = set(device_entry.identifiers)

        for domain, identifier in device_entry.identifiers:
            if domain != DOMAIN:
                continue
            new_key = key_map.get(identifier)
            if new_key is None:
                continue
            if device_registry.async_get_device_by_identifier(
                (DOMAIN, new_key), entry.entry_id
            ):
                _LOGGER.debug(
                    "Not migrating device %s, the stable identifier is already in use",
                    device_entry.id,
                )
                continue
            new_identifiers -= {(domain, identifier)}
            new_identifiers |= {(DOMAIN, new_key)}

        if new_identifiers != device_entry.identifiers:
            device_registry.async_update_device(
                device_entry.id, new_identifiers=new_identifiers
            )


async def async_migrate_entry(hass: HomeAssistant, entry: OpenRGBConfigEntry) -> None:
    """Migrate an old config entry.

    Version 1 embedded the location in every device key verbatim, including the
    connection paths and I2C bus numbers that the system reassigns on reconnect
    and on every reboot. Version 2 replaced unstable locations for devices with
    a serial, and version 3 extends the same indexed replacement to devices
    without a serial; see stable_location.
    """
    _LOGGER.debug("Migrating configuration from version %s", entry.version)

    if entry.version == 1:
        entity_registry = er.async_get(hass)
        device_registry = dr.async_get(hass)

        v1_keys: set[str] = {
            entity_entry.unique_id
            for entity_entry in er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            )
        }
        for device_entry in dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        ):
            for domain, identifier in device_entry.identifiers:
                if domain == DOMAIN:
                    v1_keys.add(identifier)

        v1_map = {
            old_key: new_key
            for old_key in v1_keys
            if (new_key := _stable_key(old_key)) is not None
        }
        await _async_apply_key_migrations(hass, entry, v1_map)
        hass.config_entries.async_update_entry(entry, version=2)

    if entry.version == 2:
        entity_registry = er.async_get(hass)
        device_registry = dr.async_get(hass)

        v2_keys: set[str] = {
            entity_entry.unique_id
            for entity_entry in er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            )
        }
        device_names: dict[str, str | None] = {}
        for device_entry in dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        ):
            for domain, identifier in device_entry.identifiers:
                if domain == DOMAIN:
                    v2_keys.add(identifier)
                    device_names[identifier] = device_entry.name

        v2_map, initial_slots = _build_v3_key_map(v2_keys, device_names)
        if initial_slots:
            slot_store = create_slot_store(hass, entry.entry_id)
            try:
                existing_slots = await slot_store.async_load() or {}
                await slot_store.async_save(existing_slots | initial_slots)
            except (OSError, WriteError) as err:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="migration_storage_error",
                ) from err
        await _async_apply_key_migrations(hass, entry, v2_map)
        hass.config_entries.async_update_entry(entry, version=3)

    _LOGGER.debug("Migration to configuration version %s successful", entry.version)


def _setup_server_device_registry(
    hass: HomeAssistant, entry: OpenRGBConfigEntry, coordinator: OpenRGBCoordinator
):
    """Set up device registry for the OpenRGB SDK server."""
    device_registry = dr.async_get(hass)

    # Create the parent OpenRGB SDK server device
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        model="OpenRGB SDK Server",
        manufacturer="OpenRGB",
        sw_version=coordinator.get_client_protocol_version(),
        entry_type=dr.DeviceEntryType.SERVICE,
    )


async def async_setup_entry(hass: HomeAssistant, entry: OpenRGBConfigEntry) -> None:
    """Set up OpenRGB from a config entry."""
    coordinator = OpenRGBCoordinator(hass, entry)

    await coordinator.async_config_entry_first_refresh()

    # The server device must be created first as other devices are children of it
    _setup_server_device_registry(hass, entry, coordinator)

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: OpenRGBConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: OpenRGBConfigEntry) -> None:
    """Remove persistent slot storage when a config entry is deleted."""
    await create_slot_store(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: OpenRGBConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allows removal of device if it is no longer connected."""
    coordinator = entry.runtime_data

    for domain, identifier in device_entry.identifiers:
        if domain != DOMAIN:
            continue

        # Block removal of the OpenRGB SDK Server device
        if identifier == entry.entry_id:
            return False

        # Block removal of the OpenRGB device if it is still connected
        if identifier in coordinator.data:
            return False

        if (
            removed := await coordinator.async_remove_conflicted_slot(identifier)
        ) is not None:
            if not removed:
                return False

    # Device is not connected or is not an OpenRGB device, allow removal
    return True
