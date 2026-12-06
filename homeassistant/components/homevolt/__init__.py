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
    """Move entities and devices back to ids based on the entry unique_id.

    Newer EMS firmware reports its MAC address instead of the serial number,
    which created new entities and devices with MAC based ids. It also reports
    CT clamps by hardware type (pulse_ct, virtual) with a separate function, and
    library versions that keyed sensors by type created ids such as
    "Power pulse_ct" that are now keyed by function ("Power grid").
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

    # Old hardware type based sensor keys, per CT device, mapped to the new keys.
    renamed_keys: dict[tuple[str, str], str] = {}
    for key, sensor in data.sensors.items():
        metadata = data.device_metadata.get(sensor.device_identifier)
        if metadata is None or not metadata.model or " " not in key:
            continue
        base, suffix = key.rsplit(" ", 1)
        if suffix != metadata.model:
            renamed_keys[(f"{base} {metadata.model}", sensor.device_identifier)] = key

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
        if any(
            device_registry.async_get_device_by_identifier(identifier, entry.entry_id)
            for identifier in new_identifiers
        ):
            # The original device is still there; entities move to it below.
            continue
        device_registry.async_update_device(device.id, new_identifiers=new_identifiers)

    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (rest := strip_prefix(entity.unique_id)) is None:
            continue
        device_identifier = None
        if entity.device_id and (
            entity_device := device_registry.async_get(entity.device_id)
        ):
            for domain, identifier in entity_device.identifiers:
                if domain == DOMAIN and (ident := strip_prefix(identifier)):
                    device_identifier = ident
        rest = renamed_keys.get((rest, device_identifier or ""), rest)
        new_unique_id = f"{stable_id}_{rest}"
        if new_unique_id == entity.unique_id:
            continue
        if entity_registry.async_get_entity_id(entity.domain, DOMAIN, new_unique_id):
            _LOGGER.debug(
                "Not migrating %s, unique_id %s already exists",
                entity.entity_id,
                new_unique_id,
            )
            continue
        entity_registry.async_update_entity(
            entity.entity_id, new_unique_id=new_unique_id
        )
