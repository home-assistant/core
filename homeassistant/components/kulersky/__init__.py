"""Kuler Sky lights integration."""

import logging

from homeassistant.components.bluetooth import (
    BluetoothReachabilityIntent,
    async_address_reachability_diagnostics,
    async_ble_device_from_address,
)
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN

PLATFORMS = [Platform.LIGHT]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up Kuler Sky from a config entry."""
    address: str = entry.data[CONF_ADDRESS]
    ble_device = async_ble_device_from_address(hass, address, connectable=True)
    if not ble_device:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={
                "address": address,
                "reason": async_address_reachability_diagnostics(
                    hass, address.upper(), BluetoothReachabilityIntent.CONNECTION
                ),
            },
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Migrate old entry."""
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    # Version 1 was a single entry instance that started a bluetooth discovery
    # thread to add devices. Version 2 has one config entry per device, and
    # supports core bluetooth discovery
    if config_entry.version == 1:
        dev_reg = dr.async_get(hass)
        devices = dr.async_entries_for_config_entry(dev_reg, config_entry.entry_id)

        if len(devices) == 0:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="no_devices_registered",
            )

        first_device = devices[0]
        domain_identifiers = [i for i in first_device.identifiers if i[0] == DOMAIN]
        address = next(iter(domain_identifiers))[1]
        hass.config_entries.async_update_entry(
            config_entry,
            title=first_device.name or address,
            data={CONF_ADDRESS: address},
            unique_id=address,
            version=2,
        )

        # Create new config flows for the remaining devices
        for device in devices[1:]:
            domain_identifiers = [i for i in device.identifiers if i[0] == DOMAIN]
            address = next(iter(domain_identifiers))[1]

            hass.async_create_task(
                hass.config_entries.flow.async_init(
                    DOMAIN,
                    context={"source": SOURCE_INTEGRATION_DISCOVERY},
                    data={CONF_ADDRESS: address},
                )
            )

    _LOGGER.debug("Migration to version %s successful", config_entry.version)
