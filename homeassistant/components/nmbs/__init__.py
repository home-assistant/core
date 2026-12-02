"""The NMBS component."""

from dataclasses import dataclass

from pyrail import IRail, PyRailError
from pyrail.models import StationDetails

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.singleton import singleton

from .const import (
    CONF_STATION_FROM,
    CONF_STATION_TO,
    DOMAIN,
    NMBS_STATION_DATA,
    find_station,
)

PLATFORMS = [Platform.SENSOR]


@dataclass
class NMBSData:
    """Data for an NMBS config entry."""

    station_from: StationDetails
    station_to: StationDetails


type NMBSConfigEntry = ConfigEntry[NMBSData]


CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


@singleton(NMBS_STATION_DATA, async_=True)
async def _async_get_stations(hass: HomeAssistant) -> list[StationDetails]:
    """Fetch the station list, which is shared by all entries."""
    api_client = IRail(session=async_get_clientsession(hass))
    message = "Unable to fetch the NMBS station list from the iRail API"
    try:
        station_response = await api_client.get_stations()
    except PyRailError as err:
        raise ConfigEntryNotReady(message) from err
    if station_response is None or not station_response.stations:
        raise ConfigEntryNotReady(message)
    return station_response.stations


async def async_setup_entry(hass: HomeAssistant, entry: NMBSConfigEntry) -> None:
    """Set up NMBS from a config entry."""
    stations = await _async_get_stations(hass)
    station_from = find_station(stations, entry.data[CONF_STATION_FROM])
    station_to = find_station(stations, entry.data[CONF_STATION_TO])
    if station_from is None or station_to is None:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="station_not_found",
            translation_placeholders={
                "station": entry.data[CONF_STATION_FROM]
                if station_from is None
                else entry.data[CONF_STATION_TO]
            },
        )
    entry.runtime_data = NMBSData(station_from=station_from, station_to=station_to)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: NMBSConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
