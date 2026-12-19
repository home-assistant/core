"""Bizkaibus Coordinator."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from bizkaibus import BizkaibusAPI, BizkaibusConnectionError, BizkaibusParseError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_STOP_ID, DOMAIN, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)
type BizkaibusConfigEntry = ConfigEntry[BizkaibusUpdateCoordinator]


@dataclass
class ArrivalData:
    """A connection data class."""

    bus_id: str
    nearest_arrival: int
    next_arrival: int | None = None
    bus_name: str | None = None


class BizkaibusUpdateCoordinator(DataUpdateCoordinator[list[ArrivalData]]):
    """Bizkaibus Update Coordinator class."""

    config_entry: BizkaibusConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        api: BizkaibusAPI,
        config_entry: BizkaibusConfigEntry,
    ) -> None:
        """Initialize the data service."""
        self.api = api
        self.friendly_name = config_entry.data[CONF_STOP_ID]

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL),
        )

    @override
    async def _async_update_data(self) -> list[ArrivalData]:
        """Async update wrapper."""
        try:
            timetable = await self.api.get_timetable()
        except (BizkaibusConnectionError, BizkaibusParseError) as err:
            raise UpdateFailed(str(err)) from err

        if timetable is None:
            return []

        if timetable.name:
            self.friendly_name = timetable.name

        arrivals = []
        for arrival in timetable.arrivals.values():
            if arrival.nearest_arrival is None:
                continue

            arrival_data = ArrivalData(
                nearest_arrival=arrival.nearest_arrival.time,
                bus_id=arrival.line.id,
                next_arrival=(
                    arrival.next_arrival.time
                    if arrival.next_arrival is not None
                    else None
                ),
                bus_name=arrival.line.route,
            )

            arrivals.append(arrival_data)

        return arrivals
