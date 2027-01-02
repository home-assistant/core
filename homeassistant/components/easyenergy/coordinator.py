"""The Coordinator for easyEnergy."""

from datetime import timedelta
from typing import NamedTuple, override

from easyenergy import (
    EasyEnergy,
    EasyEnergyConnectionError,
    EasyEnergyNoDataError,
    Electricity,
    Gas,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER, SCAN_INTERVAL, THRESHOLD_HOUR

type EasyEnergyConfigEntry = ConfigEntry[EasyEnergyDataUpdateCoordinator]


class EasyEnergyData(NamedTuple):
    """Class for defining data in dict."""

    energy_today: Electricity
    energy_tomorrow: Electricity | None
    gas_today: Gas | None

    def next_hour_energy_price(self, *, return_price: bool = False) -> float | None:
        """Return the next hour's electricity price, including across midnight."""
        moment = dt_util.utcnow() + timedelta(hours=1)
        for prices in (self.energy_today, self.energy_tomorrow):
            if prices is None:
                continue
            price = (
                prices.return_price_at_time(moment)
                if return_price
                else prices.price_at_time(moment)
            )
            if price is not None:
                return price
        return None

    @property
    def next_hour_gas_price(self) -> float | None:
        """Return the next hour's gas price."""
        if self.gas_today is None:
            return None
        return self.gas_today.price_at_time(dt_util.utcnow() + timedelta(hours=1))


class EasyEnergyDataUpdateCoordinator(DataUpdateCoordinator[EasyEnergyData]):
    """Class to manage fetching easyEnergy data from single endpoint."""

    config_entry: EasyEnergyConfigEntry

    def __init__(self, hass: HomeAssistant, entry: EasyEnergyConfigEntry) -> None:
        """Initialize global easyEnergy data updater."""
        super().__init__(
            hass,
            LOGGER,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            config_entry=entry,
        )

        self.easyenergy = EasyEnergy(session=async_get_clientsession(hass))

    @override
    async def _async_update_data(self) -> EasyEnergyData:
        """Fetch data from easyEnergy."""
        today = dt_util.now().date()
        tomorrow = today + timedelta(days=1)
        gas_today = None
        energy_tomorrow = None

        try:
            energy_today = await self.easyenergy.energy_prices(
                start_date=today, end_date=today
            )
            try:
                gas_today = await self.easyenergy.gas_prices(
                    start_date=today, end_date=tomorrow
                )
            except EasyEnergyNoDataError:
                LOGGER.debug("No data for gas prices for easyEnergy integration")
            # Energy for tomorrow only after 14:00 UTC
            if dt_util.utcnow().hour >= THRESHOLD_HOUR:
                try:
                    energy_tomorrow = await self.easyenergy.energy_prices(
                        start_date=tomorrow, end_date=tomorrow
                    )
                except EasyEnergyNoDataError:
                    LOGGER.debug(
                        "No electricity data for tomorrow for easyEnergy integration"
                    )

        except EasyEnergyConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="connection_error",
            ) from err

        return EasyEnergyData(
            energy_today=energy_today,
            energy_tomorrow=energy_tomorrow,
            gas_today=gas_today,
        )
