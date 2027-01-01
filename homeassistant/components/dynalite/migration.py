"""Migration of Dynalite config entries to version 2.1.

Before, each entity had a device of its own, and unique IDs were only unique
within one Dynet network. Now each Dynet area is a child device of the network's
device, and unique IDs start with the config entry's ID.

The major version changes because an older Home Assistant would not recognise the
new unique IDs, and would add a second copy of every entity.
"""

from collections import defaultdict
import re
from typing import Any

from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .bridge import DynaliteBridge, DynaliteConfigEntry
from .const import DOMAIN, LOGGER
from .devices import (
    area_configs,
    area_identifier,
    async_create_network_device,
    async_get_unconfigured_entities,
)

_AREA = re.compile(r"^area_(\d+)_")
# The unique IDs of entities that stand for their whole area end with these
_MAIN_ENTITY_SUFFIXES = ("_room_switch", "_time_cover")


@callback
def async_migrate_to_area_devices(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> None:
    """Group entities into one device per area, and scope their unique IDs.

    Entity IDs do not change. An area reuses an existing device where it can, so
    automations that use its ID keep working. Can run again if it was interrupted.
    """
    ent_reg = er.async_get(hass)
    network = async_create_network_device(hass, entry)

    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        key = entity.unique_id.removeprefix(f"{entry.entry_id}_").removeprefix(
            f"{DOMAIN}_"
        )
        unique_id = f"{entry.entry_id}_{key}"
        if entity.unique_id != unique_id:
            ent_reg.async_update_entity(entity.entity_id, new_unique_id=unique_id)

    configs = area_configs(entry)
    # Else an area could take over the device and the settings of an entity that is
    # no longer configured. This bridge only reads the config, and never connects.
    bridge = DynaliteBridge(hass, entry)
    for entity in async_get_unconfigured_entities(hass, entry, bridge):
        _async_remove_entity(hass, entry, configs, entity)

    entities_by_area: dict[int, list[er.RegistryEntry]] = defaultdict(list)
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if (area := _area_number(entry, entity)) is not None:
            entities_by_area[area].append(entity)

    for area, entities in entities_by_area.items():
        # The entity that stands for the area comes first
        entities.sort(key=lambda entity: (not _is_main(entity), entity.unique_id))
        name = _area_name(configs, area)
        _async_migrate_area(hass, entry, network, area, name, entities)
    LOGGER.debug("Moved the entities of %s to one device per area", entry.title)


def _area_number(entry: DynaliteConfigEntry, entity: er.RegistryEntry) -> int | None:
    """Return the number of the area of an entity with a new unique ID."""
    match = _AREA.match(entity.unique_id.removeprefix(f"{entry.entry_id}_"))
    return int(match[1]) if match else None


def _area_name(configs: dict[int, dict[str, Any]], area: int) -> str:
    """Return the name of an area."""
    name: str = configs.get(area, {}).get(CONF_NAME, f"Area {area}")
    return name


@callback
def _async_remove_entity(
    hass: HomeAssistant,
    entry: DynaliteConfigEntry,
    configs: dict[int, dict[str, Any]],
    entity: er.RegistryEntry,
) -> None:
    """Remove an entity that is no longer configured.

    Home Assistant remembers the settings of the entity in case it returns, so
    what the user set on its old device moves to it first.
    """
    ent_reg = er.async_get(hass)
    area = _area_number(entry, entity)
    if (
        area is not None
        and entity.device_id
        and (device := dr.async_get(hass).async_get(entity.device_id))
    ):
        name = _area_name(configs, area)
        if changes := _carry_over(entity, device, name, name, None):
            ent_reg.async_update_entity(entity.entity_id, **changes)
    LOGGER.debug("Removing %s, which is not configured", entity.entity_id)
    ent_reg.async_remove(entity.entity_id)


def _is_main(entity: er.RegistryEntry) -> bool:
    """Return if an entity stands for its whole area."""
    return entity.unique_id.endswith(_MAIN_ENTITY_SUFFIXES)


@callback
def _async_migrate_area(
    hass: HomeAssistant,
    entry: DynaliteConfigEntry,
    network: dr.DeviceEntry,
    area: int,
    name: str,
    entities: list[er.RegistryEntry],
) -> None:
    """Move the entities of an area to its device."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    old_devices = {
        entity.entity_id: device
        for entity in entities
        if entity.device_id and (device := dev_reg.async_get(entity.device_id))
    }

    # An area only has a device already if this was interrupted before
    identifier = area_identifier(area)
    if not dev_reg.async_get_child_device_by_identifier(identifier, entry.entry_id):
        _async_reuse_device(hass, identifier, name, entities, old_devices)
    # This converts an existing device to a child device, and keeps its ID. It must
    # not be registered as a normal device first, as that prevents the conversion.
    area_device = dev_reg.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={identifier},
        name=name,
        parent_device_id=network.id,
    )
    if area_device.id not in {device.id for device in old_devices.values()}:
        # An entity that stands for the area can't have an HA area of its own, so
        # its device takes it. Else it takes the one that all the old devices share.
        ha_areas = {
            old_devices[entity.entity_id].area_id
            for entity in (entities[:1] if _is_main(entities[0]) else entities)
            if entity.entity_id in old_devices
        }
        if len(ha_areas) == 1:
            area_device = dev_reg.async_update_child_device(
                area_device.id, area_id=ha_areas.pop()
            )

    for entity in entities:
        changes: dict[str, Any] = {}
        old_device = old_devices.get(entity.entity_id)
        if old_device and old_device.id != area_device.id:
            changes = _carry_over(
                entity,
                old_device,
                name,
                area_device.name_by_user or name,
                area_device.area_id,
            )
        if entity.device_id != area_device.id:
            changes["device_id"] = area_device.id
        if changes:
            ent_reg.async_update_entity(entity.entity_id, **changes)


@callback
def _async_reuse_device(
    hass: HomeAssistant,
    identifier: tuple[str, str],
    area_name: str,
    entities: list[er.RegistryEntry],
    old_devices: dict[str, dr.AnyDeviceEntry],
) -> None:
    """Make the first entity's old device the area's device, if possible.

    What the user set for only that entity moves to it. The entity gets it before
    the device loses it, so that nothing is lost if this is interrupted.
    """
    dev_reg = dr.async_get(hass)
    for entity in entities:
        if (device := old_devices.get(entity.entity_id)) is None:
            continue
        if device.disabled and len(entities) > 1:
            # It would disable the area's other entities
            return
        entity_changes: dict[str, Any] = {}
        device_changes: dict[str, Any] = {"new_identifiers": {identifier}}
        if device.labels:
            # On the area's device, they would apply to all of its entities
            entity_changes["labels"] = entity.labels | device.labels
            device_changes["labels"] = set()
        if not _is_main(entity):
            entity_changes |= _own_names(entity, device, area_name, area_name)
            device_changes["name_by_user"] = None
        if entity_changes:
            er.async_get(hass).async_update_entity(entity.entity_id, **entity_changes)
        dev_reg.async_update_device(device.id, **device_changes)
        return


def _carry_over(
    entity: er.RegistryEntry,
    old_device: dr.AnyDeviceEntry,
    area_name: str,
    shown_area_name: str,
    ha_area_id: str | None,
) -> dict[str, Any]:
    """Return the changes that keep what the user set on an entity's old device.

    Without an HA area of its own, the entity would be in ha_area_id.
    """
    changes = _own_names(entity, old_device, area_name, shown_area_name)
    if (
        old_device.area_id != ha_area_id
        and entity.area_id is None
        and (changes.get("original_name") or changes.get("name") or entity.name)
    ):
        changes["area_id"] = old_device.area_id
    if old_device.labels - entity.labels:
        changes["labels"] = entity.labels | old_device.labels
    if old_device.disabled and entity.disabled_by is er.RegistryEntryDisabler.DEVICE:
        changes["disabled_by"] = er.RegistryEntryDisabler.USER
    return changes


def _own_names(
    entity: er.RegistryEntry,
    old_device: dr.AnyDeviceEntry,
    area_name: str,
    shown_area_name: str,
) -> dict[str, Any]:
    """Return the changes that name an entity after its old device."""
    changes: dict[str, Any] = {}
    if not _is_main(entity) and old_device.name:
        # The name the entity gets when it loads. It is needed now, because only an
        # entity with a name of its own can have an HA area of its own.
        changes["original_name"] = _entity_name(old_device.name, area_name)
    if old_device.name_by_user:
        name = _entity_name(old_device.name_by_user, shown_area_name)
        if entity.name is None:
            changes["name"] = name
        elif name not in (shown_area_name, entity.name) and not entity.name.startswith(
            f"{name} "
        ):
            # Both were shown. It has the name if this was interrupted before.
            changes["name"] = f"{name} {entity.name}"
    return changes


def _entity_name(name: str, area_name: str) -> str:
    """Return an entity's name without the name of its area."""
    return name.removeprefix(f"{area_name} ")
