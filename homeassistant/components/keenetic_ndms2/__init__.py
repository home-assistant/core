"""The keenetic_ndms2 component."""

import logging

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    CONF_CONSIDER_HOME,
    CONF_INCLUDE_ARP,
    CONF_INCLUDE_ASSOCIATED,
    CONF_INTERFACES,
    CONF_TRY_HOTSPOT,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_INTERFACE,
    DOMAIN,
)
from .router import KeeneticConfigEntry, KeeneticRouter

PLATFORMS = [Platform.BINARY_SENSOR, Platform.DEVICE_TRACKER]
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: KeeneticConfigEntry) -> None:
    """Set up the component."""
    async_add_defaults(hass, entry)

    router = KeeneticRouter(hass, entry)
    await router.async_setup()

    entry.runtime_data = router

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: KeeneticConfigEntry
) -> None:
    """Unload a config entry."""
    try:
        await hass.config_entries.async_unload_platforms_or_raise(
            config_entry, PLATFORMS
        )
    finally:
        router = config_entry.runtime_data
        await router.async_teardown()

        _async_remove_untracked_devices(hass, config_entry, router)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: KeeneticConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow removing a client device while the client is not connected."""
    # Only the router has an identifier, and there are no child devices
    if not isinstance(device_entry, dr.DeviceEntry) or any(
        identifier[0] == DOMAIN for identifier in device_entry.identifiers
    ):
        return False
    if config_entry.state is not ConfigEntryState.LOADED:
        return True
    router = config_entry.runtime_data
    # After a failed poll it is unknown which clients are connected
    if not router.available:
        return False
    device_macs = {
        mac
        for connection_type, mac in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    }
    if any(dr.format_mac(mac) in device_macs for mac in router.last_devices):
        return False
    # Forget the client, so it is added again when it reconnects
    router.tracked_macs -= {
        mac for mac in router.tracked_macs if dr.format_mac(mac) in device_macs
    }
    return True


@callback
def _async_remove_untracked_devices(
    hass: HomeAssistant, config_entry: KeeneticConfigEntry, router: KeeneticRouter
) -> None:
    """Remove device_tracker entities on interfaces that are no longer tracked."""
    new_tracked_interfaces: set[str] = set(config_entry.options[CONF_INTERFACES])

    if router.tracked_interfaces - new_tracked_interfaces:
        _LOGGER.debug(
            "Cleaning device_tracker entities since some interfaces are now untracked:"
        )
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        # We keep devices currently connected to new_tracked_interfaces
        keep_devices: set[str] = {
            mac
            for mac, device in router.last_devices.items()
            if device.interface in new_tracked_interfaces
        }
        for entity_entry in ent_reg.entities.get_entries_for_config_entry_id(
            config_entry.entry_id
        ):
            if entity_entry.domain == Platform.DEVICE_TRACKER:
                mac = entity_entry.unique_id.partition("_")[0]
                if mac not in keep_devices:
                    _LOGGER.debug("Removing entity %s", entity_entry.entity_id)

                    ent_reg.async_remove(entity_entry.entity_id)
                    # The tracker attaches to a device found by MAC, which may be
                    # owned by another integration; only remove it if we own it.
                    if (
                        entity_entry.device_id
                        and (device := dev_reg.async_get(entity_entry.device_id))
                        is not None
                        and device.config_entry_id == config_entry.entry_id
                    ):
                        dev_reg.async_remove_device(device.id)

        _LOGGER.debug("Finished cleaning device_tracker entities")


def async_add_defaults(hass: HomeAssistant, entry: KeeneticConfigEntry) -> None:
    """Populate default options."""
    options = {
        CONF_CONSIDER_HOME: DEFAULT_CONSIDER_HOME,
        CONF_INTERFACES: [DEFAULT_INTERFACE],
        CONF_TRY_HOTSPOT: True,
        CONF_INCLUDE_ARP: True,
        CONF_INCLUDE_ASSOCIATED: True,
        **entry.options,
    }

    if options.keys() - entry.options.keys():
        hass.config_entries.async_update_entry(entry, options=options)
