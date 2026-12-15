"""The zamg component."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import CONF_STATION_ID, LOGGER
from .coordinator import (
    ZamgConfigEntry,
    ZamgDataUpdateCoordinator,
    ZamgForecastUpdateCoordinator,
    ZamgRuntimeData,
)

PLATFORMS = (Platform.SENSOR, Platform.WEATHER)


async def async_setup_entry(hass: HomeAssistant, entry: ZamgConfigEntry) -> None:
    """Set up Zamg from config entry."""
    await _async_migrate_entries(hass, entry)

    coordinator = ZamgDataUpdateCoordinator(hass, entry=entry)
    station_id = entry.data[CONF_STATION_ID]
    coordinator.zamg.set_default_station(station_id)
    await coordinator.async_config_entry_first_refresh()

    latitude, longitude = coordinator.zamg.get_station_location
    forecast_coordinator = ZamgForecastUpdateCoordinator(
        hass, entry=entry, latitude=latitude, longitude=longitude
    )
    # The station data does not depend on the forecast, so a forecast that
    # cannot be fetched now does not fail the setup. It is fetched again later.
    await forecast_coordinator.async_refresh()

    entry.runtime_data = ZamgRuntimeData(
        coordinator=coordinator, forecast_coordinator=forecast_coordinator
    )

    # Set up all platforms for this device/entry.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ZamgConfigEntry) -> None:
    """Unload ZAMG config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def _async_migrate_entries(
    hass: HomeAssistant, config_entry: ZamgConfigEntry
) -> bool:
    """Migrate old entry."""
    entity_registry = er.async_get(hass)

    @callback
    def update_unique_id(entry: er.RegistryEntry) -> dict[str, str] | None:
        """Convert the unique_id from 'name_stationid' to 'station_id'.

        Example: 'WIEN/HOHE WARTE_11035' --> '11035'.
        """
        if (
            entry.domain == Platform.WEATHER
            and entry.unique_id != config_entry.data[CONF_STATION_ID]
        ):
            new_unique_id = config_entry.data[CONF_STATION_ID]
            LOGGER.debug(
                "Migrating entity '%s' unique_id from '%s' to '%s'",
                entry.entity_id,
                entry.unique_id,
                new_unique_id,
            )
            if existing_entity_id := entity_registry.async_get_entity_id(
                entry.domain, entry.platform, new_unique_id
            ):
                LOGGER.debug(
                    "Cannot migrate to unique_id '%s', already exists for '%s'",
                    new_unique_id,
                    existing_entity_id,
                )
                return None
            return {
                "new_unique_id": new_unique_id,
            }
        return None

    await er.async_migrate_entries(hass, config_entry.entry_id, update_unique_id)

    return True
