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
    _async_migrate_ct_keys(hass, entry, coordinator.data)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: HomevoltConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    await entry.runtime_data.client.close_connection()


@callback
def _async_migrate_ct_keys(
    hass: HomeAssistant, entry: HomevoltConfigEntry, data: Homevolt
) -> None:
    """Rename CT sensor unique ids from hardware type to function.

    Newer EMS firmware reports CT clamps as pulse_ct / virtual with a separate
    function. homevolt 0.7.0 keyed those sensors by type ("Power pulse_ct"),
    0.8.0 keys them by function ("Power grid"). Map the old keys to the new
    ones, using the entity's device to tell two clamps of one type apart. When
    the firmware omits the metadata, the model stored on the device is used.
    """
    device_registry = dr.async_get(hass)
    stored_models = {
        identifier.split("_", 1)[1]: device.model
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        if device.model
        for domain, identifier in device.identifiers
        if domain == DOMAIN and "_" in identifier
    }
    renamed_keys: dict[tuple[str, str], str] = {}
    for key, sensor in data.sensors.items():
        metadata = data.device_metadata.get(sensor.device_identifier)
        model = (metadata and metadata.model) or stored_models.get(
            sensor.device_identifier
        )
        if not model or " " not in key:
            continue
        base, suffix = key.rsplit(" ", 1)
        if suffix != model:
            renamed_keys[(f"{base} {model}", sensor.device_identifier)] = key
    if not renamed_keys:
        return

    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (
            "_" not in entity.unique_id
            or not entity.device_id
            or (device := device_registry.async_get(entity.device_id)) is None
        ):
            continue
        prefix, key = entity.unique_id.split("_", 1)
        for domain, identifier in device.identifiers:
            if domain != DOMAIN or "_" not in identifier:
                continue
            new_key = renamed_keys.get((key, identifier.split("_", 1)[1]))
            if new_key is None:
                continue
            new_unique_id = f"{prefix}_{new_key}"
            if entity_registry.async_get_entity_id(
                entity.domain, DOMAIN, new_unique_id
            ):
                _LOGGER.debug(
                    "Not migrating %s, unique_id %s already exists",
                    entity.entity_id,
                    new_unique_id,
                )
                break
            entity_registry.async_update_entity(
                entity.entity_id, new_unique_id=new_unique_id
            )
            break
