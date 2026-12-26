"""The Homevolt integration."""

import logging

from homevolt import Homevolt

from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .coordinator import HomevoltConfigEntry, HomevoltDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: HomevoltConfigEntry) -> None:
    """Set up Homevolt from a config entry."""
    host: str = entry.data[CONF_HOST]
    password: str | None = entry.data.get(CONF_PASSWORD)

    websession = async_get_clientsession(hass)
    client = Homevolt(host, password, websession=websession)

    coordinator = HomevoltDataUpdateCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    _async_migrate_ids(hass, entry, coordinator.data)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: HomevoltConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    await entry.runtime_data.client.close_connection()


@callback
def _async_migrate_ids(
    hass: HomeAssistant, entry: HomevoltConfigEntry, data: Homevolt
) -> None:
    """Move MAC based entity and device ids back to the entry unique_id.

    Newer EMS firmware reports its MAC address as ecu_id instead of the serial
    number, so "<mac>_<key>" unique ids and "<mac>_<device>" identifiers
    (including "<mac>_ems_<mac>") are rewritten to use the serial.
    """
    stable_id = entry.unique_id
    if stable_id is None:
        return
    reported_id = data.unique_id
    prefixes = {f"{stable_id}_", f"{reported_id}_"}

    def strip_prefix(value: str) -> str | None:
        for prefix in prefixes:
            if value.startswith(prefix):
                return value[len(prefix) :]
        return None

    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        new_identifiers = set()
        for domain, identifier in device.identifiers:
            if domain != DOMAIN or (rest := strip_prefix(identifier)) is None:
                new_identifiers.add((domain, identifier))
                continue
            if rest == f"ems_{reported_id}":
                rest = f"ems_{stable_id}"
            new_identifiers.add((DOMAIN, f"{stable_id}_{rest}"))
        if new_identifiers == device.identifiers:
            continue
        if other := next(
            (
                found
                for identifier in new_identifiers
                if (
                    found := device_registry.async_get_device_by_identifier(
                        identifier, entry.entry_id
                    )
                )
                and found.id != device.id
            ),
            None,
        ):
            # The original device is still there. Carry over the settings of the
            # device in use, move its entities and remove it, so this runs once.
            device_registry.async_update_device(
                other.id,
                area_id=other.area_id or device.area_id,
                disabled_by=device.disabled_by,
                labels=other.labels | device.labels,
            )
            entity_registry = er.async_get(hass)
            for entity in er.async_entries_for_device(
                entity_registry, device.id, include_disabled_entities=True
            ):
                entity_registry.async_update_entity(
                    entity.entity_id, device_id=other.id
                )
            device_registry.async_remove_device(device.id)
            continue
        device_registry.async_update_device(device.id, new_identifiers=new_identifiers)

    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (rest := strip_prefix(entity.unique_id)) is None:
            continue
        new_unique_id = f"{stable_id}_{rest}"
        if new_unique_id == entity.unique_id:
            continue
        if entity_registry.async_get_entity_id(entity.domain, DOMAIN, new_unique_id):
            # Keep the original entity, its entity_id and customizations.
            _LOGGER.debug(
                "Not migrating %s, unique_id %s already exists",
                entity.entity_id,
                new_unique_id,
            )
            continue
        entity_registry.async_update_entity(
            entity.entity_id, new_unique_id=new_unique_id
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HomevoltConfigEntry, device: dr.AnyDeviceEntry
) -> bool:
    """Allow removing devices left behind with an old MAC based identifier."""
    if entry.unique_id is None:
        return False
    prefix = f"{entry.unique_id}_"
    return not any(
        domain == DOMAIN and identifier.startswith(prefix)
        for domain, identifier in device.identifiers
    )
