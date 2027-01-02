"""Coordinator for the Fuelprices.dk integration."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override

from aiohttp import ClientConnectionError, ClientResponseError
from pybraendstofpriser import Braendstofpriser

from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import SERVER_SOFTWARE
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailedUnreachable,
)

from .const import (
    CATEGORY_FUEL,
    CONF_STATION,
    CONF_STATION_CATEGORY,
    DOMAIN,
    STATION_SUBENTRY_TYPES,
)

if TYPE_CHECKING:
    from . import FuelpricesDkConfigEntry

SCAN_INTERVAL = timedelta(hours=1)

_LOGGER = logging.getLogger(__name__)


@dataclass
class FuelPricesDKStation:
    """Station data returned by the API."""

    name: str
    prices: dict[str, str]
    price_units: dict[str, str]
    category: str


class FuelPricesDKCoordinator(DataUpdateCoordinator[dict[int, FuelPricesDKStation]]):
    """Data update coordinator for the Fuelprices.dk integration."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: FuelpricesDkConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass=hass,
            name=DOMAIN,
            logger=_LOGGER,
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
        )

        self._api = Braendstofpriser(
            config_entry.data[CONF_API_KEY], user_agent=SERVER_SOFTWARE
        )
        self._station_ids = [
            subentry.data[CONF_STATION]["id"]
            for subentry in config_entry.subentries.values()
            if subentry.subentry_type in STATION_SUBENTRY_TYPES
        ]

    @override
    async def _async_update_data(self) -> dict[int, FuelPricesDKStation]:
        """Handle data update request from the coordinator."""
        if not self._station_ids:
            return {}

        try:
            data = await self._api.get_prices_bulk(self._station_ids)
        except ClientResponseError as exc:
            if exc.status == 401:
                raise ConfigEntryAuthFailed(exc) from exc
            if exc.status == 429:
                raise UpdateFailedUnreachable(
                    translation_domain=DOMAIN,
                    translation_key="rate_limit_exceeded",
                ) from exc
            if 500 <= exc.status < 600:
                raise UpdateFailedUnreachable(
                    translation_domain=DOMAIN,
                    translation_key="server_error",
                ) from exc
            raise
        except TimeoutError as exc:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="request_timeout",
            ) from exc
        except ClientConnectionError as exc:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from exc

        return {
            item["station"]["id"]: FuelPricesDKStation(
                name=item["station"]["name"],
                prices=item["prices"],
                price_units=item["price_units"],
                category=item["station"].get(CONF_STATION_CATEGORY, CATEGORY_FUEL),
            )
            for item in data
            if not item.get("inactive", False)
        }
