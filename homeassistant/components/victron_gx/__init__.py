"""The victron_gx integration."""

import asyncio
from functools import partial
import logging
from pathlib import Path

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr

from .hub import Hub, VictronGxConfigEntry, checkpoint_path

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
    Platform.UPDATE,
]


async def async_setup_entry(hass: HomeAssistant, entry: VictronGxConfigEntry) -> None:
    """Set up victron_gx from a config entry."""
    _LOGGER.debug("async_setup_entry called for entry: %s", entry.entry_id)

    hub = Hub(hass, entry)
    entry.runtime_data = hub

    # All platforms should be set up before starting the hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    try:
        await hub.start()
    except asyncio.CancelledError:
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        hub.unregister_all_new_metric_callbacks()
        raise
    except Exception as err:
        _LOGGER.error(
            "Error starting hub for entry %s: %s",
            entry.entry_id,
            err,
            exc_info=err,
        )
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        hub.unregister_all_new_metric_callbacks()
        raise

    async def _async_stop(_: Event) -> None:
        await hub.stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )

    _LOGGER.debug("async_setup_entry completed for entry: %s", entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: VictronGxConfigEntry) -> None:
    """Unload a config entry."""
    _LOGGER.debug("async_unload_entry called for entry: %s", entry.entry_id)
    hub = entry.runtime_data
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    hub.unregister_all_new_metric_callbacks()
    await hub.stop()


async def async_remove_entry(hass: HomeAssistant, entry: VictronGxConfigEntry) -> None:
    """Remove the config entry's energy checkpoint."""
    path = Path(checkpoint_path(hass, entry.entry_id))
    await hass.async_add_executor_job(partial(path.unlink, missing_ok=True))


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: VictronGxConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a device from the config entry if the device is no longer known."""
    hub: Hub = config_entry.runtime_data
    return not hub.is_device_connected(device_entry.identifiers)
