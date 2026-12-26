"""Integrate E3/DC home power stations into Home Assistant."""

from typing import TYPE_CHECKING

from e3dc_ess_modbus import E3dcPowerStation

from homeassistant.components.modbus import ModbusDeviceInUseError, async_get_unit
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr

from .config_flow import create_modbus_params
from .const import DOMAIN, UNIT_ID, PartKind
from .coordinator import E3dcConfigEntry, E3dcDataUpdateCoordinator, E3dcPart

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: E3dcConfigEntry) -> None:
    """Set up E3/DC from a config entry."""
    try:
        unit = async_get_unit(hass, entry, create_modbus_params(entry.data), UNIT_ID)
    except ModbusDeviceInUseError as err:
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


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: E3dcConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Allow removing a power meter or additional inverter the power station no longer reports."""
    serial = entry.unique_id
    if TYPE_CHECKING:
        assert serial is not None

    def is_device_of(part: E3dcPart) -> bool:
        return (DOMAIN, part.identifier(serial)) in device_entry.identifiers

    if (DOMAIN, serial) in device_entry.identifiers or is_device_of(
        E3dcPart(kind=PartKind.INVERTER, slot=0)
    ):
        return False
    if entry.state is not ConfigEntryState.LOADED:
        return True
    coordinator = entry.runtime_data
    if any(is_device_of(part) for part in coordinator.parts):
        return False
    # Let the platforms add the part's entities again if it comes back
    for added in coordinator.added_parts:
        added.difference_update({part for part in added if is_device_of(part)})
    return True


async def async_unload_entry(hass: HomeAssistant, entry: E3dcConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
