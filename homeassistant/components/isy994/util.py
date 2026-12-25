"""ISY utils."""

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import DOMAIN, LOGGER
from .models import IsyConfigEntry


def _current_device_identifiers(entry: IsyConfigEntry) -> set[tuple[str, str]]:
    """Return the identifiers of every device the ISY currently provides."""
    isy_data = entry.runtime_data
    identifiers = {(DOMAIN, isy_data.uuid)}
    for device_info in isy_data.devices.values():
        if isinstance(device_info.identifiers, set):
            identifiers.update(device_info.identifiers)
    return identifiers


@callback
def _async_cleanup_registry_entries(hass: HomeAssistant, entry: IsyConfigEntry) -> None:
    """Remove extra entities and devices that are no longer part of the integration."""
    _async_cleanup_entities(hass, entry)
    _async_cleanup_devices(hass, entry)


@callback
def _async_cleanup_devices(hass: HomeAssistant, entry: IsyConfigEntry) -> None:
    """Remove devices that are no longer on the ISY."""
    device_registry = dr.async_get(hass)
    current_identifiers = _current_device_identifiers(entry)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if not device.identifiers & current_identifiers:
            device_registry.async_remove_device(device.id)


@callback
def _async_cleanup_entities(hass: HomeAssistant, entry: IsyConfigEntry) -> None:
    """Remove extra entities that are no longer part of the integration."""
    entity_registry = er.async_get(hass)
    isy_data = entry.runtime_data

    existing_entries = er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    )
    entities = {
        (entity.domain, entity.unique_id): entity.entity_id
        for entity in existing_entries
    }

    extra_entities = set(entities.keys()).difference(isy_data.unique_ids)
    if not extra_entities:
        return

    for entity in extra_entities:
        if entity_registry.async_is_registered(entities[entity]):
            entity_registry.async_remove(entities[entity])

    LOGGER.debug(
        ("Cleaning up ISY entities: removed %s extra entities for config entry %s"),
        len(extra_entities),
        entry.entry_id,
    )
