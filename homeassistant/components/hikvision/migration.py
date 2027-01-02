"""Move entries with a random ID to the stable ID of their device."""

from collections import defaultdict
import logging
from typing import TYPE_CHECKING
import uuid

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.typing import Undefined

from .const import DOMAIN

if TYPE_CHECKING:
    from . import HikvisionConfigEntry

_LOGGER = logging.getLogger(__name__)

# The length of a UUID written as text
_UUID_LENGTH = 36


def is_random_id(unique_id: str | None) -> bool:
    """Return whether an ID looks like a random one made up by pyHik.

    pyHik before 0.5.1 gave a device whose own ID is too short a random UUID, a new
    one at every connection.
    """
    if unique_id is None:
        return False
    try:
        parsed = uuid.UUID(unique_id)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == unique_id


def _suffix(registered_id: str, new_id: str) -> str | None:
    """Return what follows the made-up ID in a registered one, None without one."""
    made_up, suffix = registered_id[:_UUID_LENGTH], registered_id[_UUID_LENGTH:]
    if (made_up == new_id or is_random_id(made_up)) and suffix[:1] in ("", "_"):
        return suffix
    return None


@callback
def async_migrate_random_id(
    hass: HomeAssistant, entry: HikvisionConfigEntry, new_id: str
) -> None:
    """Move an entry, its devices and its entities from random IDs to a stable one.

    Every setup registered the devices and entities again under another random ID. One
    of each is kept: the one that already has the stable ID, as it works now, or else
    the first registered, which has the original entity ID. The others never work
    again and are removed.
    """
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    if (
        other := hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, new_id)
    ) is None:
        other = next(
            (
                hass.config_entries.async_get_known_entry(entity.config_entry_id)
                for entity in entity_registry.entities.values()
                if entity.platform == DOMAIN
                and entity.config_entry_id not in (None, entry.entry_id)
                and entity.unique_id.startswith(f"{new_id}_")
            ),
            None,
        )
    if other is not None:
        _LOGGER.warning(
            "%s and %s are the same Hikvision device: remove one of them",
            entry.title,
            other.title,
        )
        return

    # Devices: one for the camera or recorder, and one for each recorder channel
    devices: defaultdict[str, list[dr.DeviceEntry]] = defaultdict(list)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        suffixes = {
            suffix
            for domain, identifier in device.identifiers
            if domain == DOMAIN
            and (suffix := _suffix(str(identifier), new_id)) is not None
        }
        if suffixes:
            devices[min(suffixes)].append(device)
    kept_devices: dict[str, dr.DeviceEntry] = {}
    kept_device_ids: dict[str, str] = {}
    for suffix, copies in devices.items():
        kept = min(
            copies,
            key=lambda device: (
                (DOMAIN, f"{new_id}{suffix}") not in device.identifiers,
                device.created_at,
            ),
        )
        kept_devices[suffix] = kept
        kept_device_ids.update({device.id: kept.id for device in copies})

    entities: defaultdict[tuple[str, str], list[er.RegistryEntry]] = defaultdict(list)
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (suffix := _suffix(entity.unique_id, new_id)) is not None:
            entities[entity.domain, suffix].append(entity)
    for (_, suffix), entity_copies in entities.items():
        kept_entity, *others = sorted(
            entity_copies,
            key=lambda entity: (
                entity.unique_id != f"{new_id}{suffix}",
                entity.created_at,
            ),
        )
        for entity in others:
            entity_registry.async_remove(entity.entity_id)
        unique_id = f"{new_id}{suffix}"
        device_id = kept_entity.device_id
        entity_registry.async_update_entity(
            kept_entity.entity_id,
            # The registry refuses an ID in use, also by the entity itself
            new_unique_id=Undefined
            if kept_entity.unique_id == unique_id
            else unique_id,
            device_id=kept_device_ids.get(device_id, device_id) if device_id else None,
        )

    # After the entities: removing a device removes the entities it still has
    for device_id, kept_id in kept_device_ids.items():
        if device_id != kept_id:
            device_registry.async_remove_device(device_id)
    for suffix, device in kept_devices.items():
        device_registry.async_update_device(
            device.id, new_identifiers={(DOMAIN, f"{new_id}{suffix}")}
        )

    hass.config_entries.async_update_entry(entry, unique_id=new_id)
