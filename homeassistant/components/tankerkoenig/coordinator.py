"""The Tankerkoenig update coordinator."""

import asyncio
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta
import logging
from math import ceil
from typing import override

from aiotankerkoenig import (
    PriceInfo,
    Station,
    Tankerkoenig,
    TankerkoenigConnectionError,
    TankerkoenigError,
    TankerkoenigInvalidKeyError,
    TankerkoenigRateLimitError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ID, CONF_API_KEY, CONF_SHOW_ON_MAP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_STATIONS, DOMAIN

_LOGGER = logging.getLogger(__name__)

STATION_CACHE_VERSION = 1
# Master data hardly ever changes and the details endpoint is rate limited
STATION_CACHE_MAX_AGE = timedelta(days=7)
# The fuel fields tell the sensor platform which fuels a station offers
_CACHED_FIELDS = (
    "id",
    "name",
    "house_number",
    "place",
    "post_code",
    "street",
    "lat",
    "lng",
    "brand",
    "diesel",
    "e5",
    "e10",
)

# Opening times rarely change, so the details of a station are fetched again at
# most once per hour, however often the opening times are asked for.
STATION_DETAILS_MAX_AGE = timedelta(hours=1)

type TankerkoenigConfigEntry = ConfigEntry[TankerkoenigDataUpdateCoordinator]


def station_cache(hass: HomeAssistant, entry: TankerkoenigConfigEntry) -> Store[dict]:
    """Return the store with the station master data of a config entry."""
    return Store(
        hass, STATION_CACHE_VERSION, f"{DOMAIN}.{entry.entry_id}.stations", owner=entry
    )


class TankerkoenigDataUpdateCoordinator(DataUpdateCoordinator[dict[str, PriceInfo]]):
    """Get the latest data from the API."""

    config_entry: TankerkoenigConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TankerkoenigConfigEntry,
        update_interval: int,
    ) -> None:
        """Initialize the data object."""

        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name=config_entry.unique_id or DOMAIN,
            update_interval=timedelta(minutes=update_interval),
        )

        self._selected_stations: list[str] = self.config_entry.data[CONF_STATIONS]
        self.stations: dict[str, Station] = {}
        self._station_details_fetched: dict[str, datetime] = {}
        self._station_details_locks: defaultdict[str, asyncio.Lock] = defaultdict(
            asyncio.Lock
        )
        self.show_on_map: bool = self.config_entry.options[CONF_SHOW_ON_MAP]

        self._station_cache = station_cache(hass, config_entry)

        self._tankerkoenig = Tankerkoenig(
            api_key=self.config_entry.data[CONF_API_KEY],
            session=async_get_clientsession(hass),
        )

    async def async_setup(self) -> None:
        """Set up the tankerkoenig API."""
        cache = await self._station_cache.async_load() or {}
        cached: dict[str, dict] = cache.get("stations", {})
        now = dt_util.utcnow()
        fetched = False
        try:
            for station_id in self._selected_stations:
                entry = cached.get(station_id)
                saved = dt_util.parse_datetime(entry["saved"]) if entry else None
                if entry and saved and now - saved < STATION_CACHE_MAX_AGE:
                    self._restore_station(station_id, entry)
                    continue
                try:
                    station = await self._tankerkoenig.station_details(station_id)
                except TankerkoenigInvalidKeyError as err:
                    _LOGGER.debug(
                        "invalid key error occur during setup of station %s %s",
                        station_id,
                        err,
                    )
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="invalid_api_key",
                    ) from err
                except TankerkoenigConnectionError as err:
                    _LOGGER.debug(
                        "connection error occur during setup of station %s %s",
                        station_id,
                        err,
                    )
                    if entry:  # outdated master data is better than no prices at all
                        self._restore_station(station_id, entry)
                        continue
                    raise ConfigEntryNotReady(
                        translation_domain=DOMAIN,
                        translation_key="connection_error",
                    ) from err
                except TankerkoenigError as err:
                    if entry:
                        self._restore_station(station_id, entry)
                        continue
                    _LOGGER.error("Error when adding station %s %s", station_id, err)
                    continue

                self.stations[station_id] = station
                self._station_details_fetched[station_id] = now
                cached[station_id] = {
                    "saved": now.isoformat(),
                    "station": {
                        k: v for k, v in asdict(station).items() if k in _CACHED_FIELDS
                    },
                }
                fetched = True
        finally:
            # Keep what was fetched, also when a later station aborts the setup
            if fetched:
                await self._station_cache.async_save(
                    {
                        "stations": {
                            k: v
                            for k, v in cached.items()
                            if k in self._selected_stations
                        }
                    }
                )

        entity_reg = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(
            entity_reg, self.config_entry.entry_id
        ):
            if entity.unique_id.split("_")[0] not in self._selected_stations:
                _LOGGER.debug("Removing obsolete entity entry %s", entity.entity_id)
                entity_reg.async_remove(entity.entity_id)

        device_reg = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_reg, self.config_entry.entry_id
        ):
            if not any(
                (ATTR_ID, station_id) in device.identifiers
                for station_id in self._selected_stations
            ):
                _LOGGER.debug("Removing obsolete device entry %s", device.name)
                device_reg.async_remove_device(device.id)

        if len(self.stations) > 10:
            _LOGGER.warning(
                "Found more than 10 stations to check. "
                "This might invalidate your api-key on the long run. "
                "Try using a smaller radius"
            )

    def _restore_station(self, station_id: str, entry: dict) -> None:
        """Use the cached master data of a station."""
        self.stations[station_id] = Station(**entry["station"])
        # Opening times are not cached, so the first request fetches the details
        self._station_details_fetched[station_id] = dt_util.utc_from_timestamp(0)

    async def async_get_station_details(self, station_id: str) -> Station:
        """Return the details of a station, fetched again once they are an hour old."""
        # Concurrent calls for the same station wait for one fetch instead of each
        # making their own.
        async with self._station_details_locks[station_id]:
            if (
                dt_util.utcnow() - self._station_details_fetched[station_id]
                < STATION_DETAILS_MAX_AGE
            ):
                return self.stations[station_id]

            try:
                station = await self._tankerkoenig.station_details(station_id)
            except TankerkoenigInvalidKeyError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_api_key",
                ) from err
            except TankerkoenigRateLimitError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="rate_limit_reached",
                ) from err
            except TankerkoenigConnectionError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="connection_error",
                ) from err
            except TankerkoenigError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="station_update_failed",
                    translation_placeholders={"station_ids": station_id},
                ) from err

            self.stations[station_id] = station
            self._station_details_fetched[station_id] = dt_util.utcnow()
            return station

    @override
    async def _async_update_data(self) -> dict[str, PriceInfo]:
        """Get the latest data from tankerkoenig.de."""
        station_ids = list(self.stations)

        prices = {}
        # The API seems to only return at most 10 results,
        # so split the list in chunks of 10
        # and merge it together.
        for index in range(ceil(len(station_ids) / 10)):
            stations = station_ids[index * 10 : (index + 1) * 10]
            try:
                data = await self._tankerkoenig.prices(stations)
            except TankerkoenigInvalidKeyError as err:
                _LOGGER.debug(
                    "invalid key error occur during update of stations %s %s",
                    stations,
                    err,
                )
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="invalid_api_key",
                ) from err
            except TankerkoenigRateLimitError as err:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="rate_limit_reached",
                ) from err
            except (TankerkoenigError, TankerkoenigConnectionError) as err:
                _LOGGER.debug(
                    "error occur during update of stations %s %s",
                    stations,
                    err,
                )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="station_update_failed",
                    translation_placeholders={
                        "station_ids": ", ".join(stations),
                    },
                ) from err

            prices.update(data)

        return prices
