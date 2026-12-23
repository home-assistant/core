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

from .bridge import DynaliteConfigEntry
from .const import DOMAIN, LOGGER
from .devices import area_configs, area_identifier, async_create_network_device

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

    entities_by_area: dict[int, list[er.RegistryEntry]] = defaultdict(list)
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        key = entity.unique_id.removeprefix(f"{entry.entry_id}_").removeprefix(
            f"{DOMAIN}_"
        )
        unique_id = f"{entry.entry_id}_{key}"
        if entity.unique_id != unique_id:
            ent_reg.async_update_entity(entity.entity_id, new_unique_id=unique_id)
        if match := _AREA.match(key):
            entities_by_area[int(match[1])].append(entity)

    configs = area_configs(entry)
    for area, entities in entities_by_area.items():
        # The entity that stands for the area comes first
        entities.sort(key=lambda entity: (not _is_main(entity), entity.unique_id))
        name = configs.get(area, {}).get(CONF_NAME, f"Area {area}")
        _async_migrate_area(hass, entry, network, area, name, entities)
    LOGGER.debug("Moved the entities of %s to one device per area", entry.title)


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
    had_device = (
        dev_reg.async_get_child_device_by_identifier(identifier, entry.entry_id)
        is not None
    )
    is_reused = had_device or _async_reuse_device(
        dev_reg, identifier, entities, old_devices
    )
    # This converts an existing device to a child device, and keeps its ID. It must
    # not be registered as a normal device first, as that prevents the conversion.
    area_device = dev_reg.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={identifier},
        name=name,
        parent_device_id=network.id,
    )
    if not is_reused:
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
        # What the user set on the area's device stays there, unless that device
        # was only for this entity until now
        if old_device and not (
            old_device.id == area_device.id and (had_device or _is_main(entity))
        ):
            changes = _carry_over(entity, old_device, area_device, name)
        if entity.device_id != area_device.id:
            changes["device_id"] = area_device.id
        if changes:
            ent_reg.async_update_entity(entity.entity_id, **changes)


@callback
def _async_reuse_device(
    dev_reg: dr.DeviceRegistry,
    identifier: tuple[str, str],
    entities: list[er.RegistryEntry],
    old_devices: dict[str, dr.AnyDeviceEntry],
) -> bool:
    """Make the first entity's old device the area's device, if possible."""
    for entity in entities:
        if (device := old_devices.get(entity.entity_id)) is None:
            continue
        if device.disabled and len(entities) > 1:
            # It would disable the area's other entities
            return False
        dev_reg.async_update_device(device.id, new_identifiers={identifier})
        if not _is_main(entity):
            # Its custom name was for that entity, which keeps it
            dev_reg.async_update_device(device.id, name_by_user=None)
        return True
    return False


def _carry_over(
    entity: er.RegistryEntry,
    old_device: dr.AnyDeviceEntry,
    area_device: dr.ChildDeviceEntry,
    area_name: str,
) -> dict[str, Any]:
    """Return the changes that keep what the user set on an entity's old device."""
    changes: dict[str, Any] = {}
    if not _is_main(entity) and old_device.name:
        # The name the entity gets when it loads. It is needed now, because only an
        # entity with a name of its own can have an HA area of its own.
        changes["original_name"] = _entity_name(old_device.name, area_name)
    if (
        old_device.area_id != area_device.area_id
        and entity.area_id is None
        and (changes.get("original_name") or entity.name)
    ):
        changes["area_id"] = old_device.area_id
    if old_device.name_by_user and entity.name is None:
        changes["name"] = _entity_name(
            old_device.name_by_user, area_device.name_by_user or area_name
        )
    if old_device.labels - entity.labels:
        changes["labels"] = entity.labels | old_device.labels
    if old_device.disabled and entity.disabled_by is er.RegistryEntryDisabler.DEVICE:
        changes["disabled_by"] = er.RegistryEntryDisabler.USER
    return changes


def _entity_name(name: str, area_name: str) -> str:
    """Return an entity's name without the name of its area."""
    return name.removeprefix(f"{area_name} ")
