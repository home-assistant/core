"""Integrate E3/DC home power stations into Home Assistant."""

from e3dc_ess_modbus import E3dcPowerStation

from homeassistant.components.modbus import async_get_unit
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from .config_flow import create_modbus_params
from .const import DOMAIN, UNIT_ID
from .coordinator import (
    SETUP_ISSUES,
    E3dcConfigEntry,
    E3dcDataUpdateCoordinator,
    issue_id,
)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: E3dcConfigEntry) -> None:
    """Set up E3/DC from a config entry."""
    try:
        unit = async_get_unit(hass, entry, create_modbus_params(entry.data), UNIT_ID)
    except HomeAssistantError as err:
        raise ConfigEntryError(
            translation_domain=err.translation_domain,
            translation_key=err.translation_key,
            translation_placeholders=err.translation_placeholders,
        ) from err
    device = E3dcPowerStation(unit)
    entry.async_on_unload(device.close)

    coordinator = E3dcDataUpdateCoordinator(hass, entry, device)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: E3dcConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: E3dcConfigEntry) -> None:
    """Remove the entry's repair issues."""
    for key in SETUP_ISSUES:
        ir.async_delete_issue(hass, DOMAIN, issue_id(entry, key))
