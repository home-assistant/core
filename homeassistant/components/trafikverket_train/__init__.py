"""The trafikverket_train component."""

import logging

from pytrafikverket import InvalidAuthentication, NoTrainStationFound, TrafikverketTrain

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_FROM, CONF_TO, DOMAIN, PLATFORMS
from .coordinator import TVDataUpdateCoordinator

TVTrainConfigEntry = ConfigEntry[TVDataUpdateCoordinator]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: TVTrainConfigEntry) -> None:
    """Set up Trafikverket Train from a config entry."""

    coordinator = TVDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    entity_reg = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_reg, entry.entry_id)
    for entity in entries:
        if not entity.unique_id.startswith(entry.entry_id):
            entity_reg.async_update_entity(
                entity.entity_id, new_unique_id=f"{entry.entry_id}-departure_time"
            )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: TVTrainConfigEntry) -> None:
    """Unload Trafikverket Weatherstation config entry."""

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: TVTrainConfigEntry) -> None:
    """Migrate config entry."""
    _LOGGER.debug("Migrating from version %s", entry.version)

    if entry.version == 1:
        if entry.minor_version == 1:
            # Remove unique id
            hass.config_entries.async_update_entry(
                entry, unique_id=None, minor_version=2
            )

        # Change from station names to station signatures
        try:
            web_session = async_get_clientsession(hass)
            train_api = TrafikverketTrain(web_session, entry.data[CONF_API_KEY])
            from_stations = await train_api.async_search_train_stations(
                entry.data[CONF_FROM]
            )
            to_stations = await train_api.async_search_train_stations(
                entry.data[CONF_TO]
            )
        except InvalidAuthentication as error:
            raise ConfigEntryAuthFailed from error
        except NoTrainStationFound as error:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="migration_station_not_found",
                translation_placeholders={
                    "from_station": entry.data[CONF_FROM],
                    "to_station": entry.data[CONF_TO],
                },
            ) from error
        # pylint: disable-next=home-assistant-broad-exception-caught
        except Exception as error:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="migration_unknown_error",
            ) from error

        if len(from_stations) > 1 or len(to_stations) > 1:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="migration_multiple_stations",
                translation_placeholders={
                    "from_station": entry.data[CONF_FROM],
                    "to_station": entry.data[CONF_TO],
                },
            )

        new_data = entry.data.copy()
        new_data[CONF_FROM] = from_stations[0].signature
        new_data[CONF_TO] = to_stations[0].signature

        hass.config_entries.async_update_entry(
            entry, data=new_data, version=2, minor_version=1
        )

    _LOGGER.debug(
        "Migration to version %s.%s successful",
        entry.version,
        entry.minor_version,
    )
