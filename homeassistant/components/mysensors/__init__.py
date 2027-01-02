"""Connect to a MySensors gateway via pymysensors API."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.device_registry import AnyDeviceEntry, DeviceEntry

from .const import DOMAIN, PLATFORMS
from .gateway import finish_setup, gw_stop, setup_gateway
from .helpers import remove_node_dev_ids
from .models import MySensorsConfigEntry, MySensorsData


async def async_setup_entry(hass: HomeAssistant, entry: MySensorsConfigEntry) -> None:
    """Set up an instance of the MySensors integration.

    Every instance has a connection to exactly one Gateway.
    """
    gateway = await setup_gateway(hass, entry)

    if not gateway:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="gateway_setup_failed",
        )

    entry.runtime_data = MySensorsData(gateway=gateway)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await finish_setup(hass, entry)


async def async_unload_entry(hass: HomeAssistant, entry: MySensorsConfigEntry) -> None:
    """Remove an instance of the MySensors integration."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    await gw_stop(entry)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: MySensorsConfigEntry,
    device_entry: AnyDeviceEntry,
) -> bool:
    """Remove a MySensors config entry from a device."""
    if not isinstance(device_entry, DeviceEntry):
        # This integration does not create child devices.
        return False
    device_id = next(
        (
            device_id
            for domain, device_id in device_entry.identifiers
            if domain == DOMAIN
        ),
        None,
    )
    if device_id is None:
        return True
    gateway_id, _, node_part = device_id.partition("-")
    if gateway_id != config_entry.entry_id:
        # Stale device left by another gateway, see #151167.
        return True
    try:
        node_id = int(node_part)
    except ValueError:
        return True
    if config_entry.state is not ConfigEntryState.LOADED:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="gateway_not_loaded",
        )
    gateway = config_entry.runtime_data.gateway
    gateway.sensors.pop(node_id, None)
    gateway.tasks.persistence.need_save = True

    # remove node from discovered nodes
    config_entry.runtime_data.discovered_nodes.discard(node_id)
    remove_node_dev_ids(config_entry, node_id)
    config_entry.runtime_data.discovered_children.pop(node_id, None)

    return True
