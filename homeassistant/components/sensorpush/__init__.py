"""The SensorPush Bluetooth integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval

from .coordinator import STALE_CHECK_INTERVAL, SensorPushCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]

type SensorPushConfigEntry = ConfigEntry[SensorPushCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: SensorPushConfigEntry) -> None:
    """Set up SensorPush BLE device from a config entry."""
    address = entry.unique_id
    assert address is not None
    coordinator = SensorPushCoordinator(hass, address)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # only start after all platforms have had a chance to subscribe
    entry.async_on_unload(coordinator.async_start())
    entry.async_on_unload(
        async_track_time_interval(
            hass, coordinator.async_check_stale, STALE_CHECK_INTERVAL
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: SensorPushConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
