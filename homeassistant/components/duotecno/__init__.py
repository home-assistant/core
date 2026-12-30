"""The duotecno integration."""

from typing import Any

from duotecno.controller import PyDuotecno
from duotecno.exceptions import InvalidPassword, LoadFailure

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.SWITCH,
]

type DuotecnoConfigEntry = ConfigEntry[PyDuotecno]


async def async_setup_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Set up duotecno from a config entry."""

    controller = PyDuotecno(session=async_get_clientsession(hass))
    # Also runs when the setup below fails or is cancelled.
    entry.async_on_unload(controller.disconnect)
    try:
        await controller.connect(
            entry.data[CONF_HOST], entry.data[CONF_PORT], entry.data[CONF_PASSWORD]
        )
        # Only loading the installer's export reads the hardware address.
        if controller.gateway_id is None:
            await controller.fetch_gateway_info()
    except (OSError, InvalidPassword, LoadFailure) as err:
        raise ConfigEntryNotReady from err

    gateway_id = controller.gateway_id
    if entry.unique_id is not None and gateway_id != entry.unique_id:
        # Another gateway may answer at this address now, e.g. after a DHCP
        # change; also when it doesn't tell its hardware address.
        raise ConfigEntryNotReady(
            f"Gateway {gateway_id or 'without a hardware address'} answers at "
            f"{entry.data[CONF_HOST]}, expected {entry.unique_id}"
        )

    if entry.unique_id is None and gateway_id is not None:
        # The address was not known yet when this entry was added.
        if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, gateway_id):
            raise ConfigEntryError(f"Gateway {gateway_id} is already set up")
        hass.config_entries.async_update_entry(entry, unique_id=gateway_id)

    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1 and entry.minor_version < 2:
        # Node and unit numbers are only unique within one gateway.
        @callback
        def migrate_unique_id(entity: er.RegistryEntry) -> dict[str, Any]:
            return {"new_unique_id": f"{entry.entry_id}-{entity.unique_id}"}

        await er.async_migrate_entries(hass, entry.entry_id, migrate_unique_id)

        device_registry = dr.async_get(hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        ):
            device_registry.async_update_device(
                device.id,
                new_identifiers={
                    (DOMAIN, f"{entry.entry_id}-{identifier}")
                    for _, identifier in device.identifiers
                },
            )

        hass.config_entries.async_update_entry(entry, minor_version=2)


async def async_unload_entry(hass: HomeAssistant, entry: DuotecnoConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
