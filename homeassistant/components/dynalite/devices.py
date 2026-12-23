"""Devices for the Dynalite integration.

A config entry is one Dynet network, shown as a service device. Each Dynet area
is a child device of it, and holds the area's entities.
"""

from typing import Any

from homeassistant.components.automation import automations_with_device
from homeassistant.components.script import scripts_with_device
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .bridge import DynaliteConfigEntry
from .const import CONF_AREA, DOMAIN, LOGGER

# Device identifiers only need to be unique within a config entry
NETWORK_IDENTIFIER = (DOMAIN, "network")


def area_identifier(area: int) -> tuple[str, str]:
    """Return the device identifier of a Dynet area."""
    return (DOMAIN, f"area_{area}")


def area_configs(entry: DynaliteConfigEntry) -> dict[int, dict[str, Any]]:
    """Return the settings of the configured areas, by area number.

    Keys can be zero-padded, and an area without settings can be stored as None.
    """
    return {
        int(area): config or {}
        for area, config in (entry.data.get(CONF_AREA) or {}).items()
        if str(area).isdecimal()
    }


@callback
def async_create_network_device(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> dr.DeviceEntry:
    """Create or update the device of the network."""
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        entry_type=dr.DeviceEntryType.SERVICE,
        identifiers={NETWORK_IDENTIFIER},
        manufacturer="Dynalite",
        name=entry.title,
    )


def is_removable_device(entry: DynaliteConfigEntry, device: dr.AnyDeviceEntry) -> bool:
    """Return if the user may delete a device.

    That is an area that is no longer configured, or a device left over from the
    migration to one device per area.
    """
    if isinstance(device, dr.ChildDeviceEntry):
        return not any(
            area_identifier(area) in device.identifiers for area in area_configs(entry)
        )
    return NETWORK_IDENTIFIER not in device.identifiers


@callback
def async_remove_leftover_devices(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> None:
    """Remove devices that the migration to one device per area left empty.

    Ones that an automation or script uses are kept until the user deletes them,
    so the user can see what the automation was for. This can only run once
    automations and scripts are loaded.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if (
            NETWORK_IDENTIFIER in device.identifiers
            or er.async_entries_for_device(
                ent_reg, device.id, include_disabled_entities=True
            )
            or automations_with_device(hass, device.id)
            or scripts_with_device(hass, device.id)
        ):
            continue
        LOGGER.debug("Removing unused device %s", device.name)
        dev_reg.async_remove_device(device.id)
