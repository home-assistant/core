"""The Coordinator for EnergyZero."""

from datetime import date, datetime, timedelta
from typing import NamedTuple, override
from zoneinfo import ZoneInfo

from energyzero import (
    EnergyPrices,
    EnergyZero,
    EnergyZeroConnectionError,
    EnergyZeroNoDataError,
    PriceType,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ELECTRICITY_PRICE_INTERVAL,
    DEFAULT_ELECTRICITY_PRICE_INTERVAL,
    DOMAIN,
    ELECTRICITY_INTERVALS,
    GAS_TIME_ZONE,
    LOGGER,
    SCAN_INTERVAL,
    THRESHOLD_HOUR,
)

type EnergyZeroConfigEntry = ConfigEntry[EnergyZeroDataUpdateCoordinator]


def gas_day(moment: datetime) -> date:
    """Return the date on which the Dutch gas day started at 06:00."""
    local = moment.astimezone(GAS_TIME_ZONE)
    if local.hour < 6:
        return local.date() - timedelta(days=1)
    return local.date()


class EnergyZeroData(NamedTuple):
    """Class for defining data in dict."""

    electricity_market_today: EnergyPrices
    electricity_market_tomorrow: EnergyPrices | None
    electricity_all_in_today: EnergyPrices
    electricity_all_in_tomorrow: EnergyPrices | None
    gas_prices: dict[date, dict[PriceType, EnergyPrices]]
    electricity_price_step: timedelta

    def gas_price(self, price_type: PriceType, hours: int = 0) -> float | None:
        """Return the gas price for the current or next hour."""
        moment = dt_util.utcnow() + timedelta(hours=hours)
        prices = self.gas_prices.get(gas_day(moment))
        return prices[price_type].price_at_time(moment) if prices else None

    def next_price(
        self, prices: EnergyPrices, tomorrow: EnergyPrices | None
    ) -> float | None:
        """Return the next period's price, including across midnight."""
        moment = prices.utcnow() + self.electricity_price_step
        price = prices.price_at_time(moment)
        if price is not None:
            return price
        return tomorrow.price_at_time(moment) if tomorrow is not None else None


class EnergyZeroDataUpdateCoordinator(DataUpdateCoordinator[EnergyZeroData]):
    """Class to manage fetching EnergyZero data from single endpoint."""

    config_entry: EnergyZeroConfigEntry

    def __init__(self, hass: HomeAssistant, entry: EnergyZeroConfigEntry) -> None:
        """Initialize global EnergyZero data updater."""
        super().__init__(
            hass,
            LOGGER,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            config_entry=entry,
        )

        interval = entry.options.get(
            CONF_ELECTRICITY_PRICE_INTERVAL, DEFAULT_ELECTRICITY_PRICE_INTERVAL
        )
        self.electricity_interval = ELECTRICITY_INTERVALS[interval]
        self.electricity_price_step = timedelta(
            minutes=15 if interval == "quarter_hourly" else 60
        )
        self.energyzero = EnergyZero(session=async_get_clientsession(hass))

    async def _async_get_electricity_prices(
        self, day: date, local_tz: ZoneInfo
    ) -> dict[PriceType, EnergyPrices]:
        """Fetch both electricity price streams in a single request."""
        return await self.energyzero.get_electricity_prices(
            start_date=day,
            end_date=day,
            interval=self.electricity_interval,
            price_type=(PriceType.MARKET_WITH_VAT, PriceType.ALL_IN),
            local_tz=local_tz,
        )

    @override
    async def _async_update_data(self) -> EnergyZeroData:
        """Fetch data from EnergyZero."""
        today = dt_util.now().date()
        now = dt_util.utcnow()
        gas_prices: dict[date, dict[PriceType, EnergyPrices]] = {}
        electricity_tomorrow: dict[PriceType, EnergyPrices] = {}
        local_tz = ZoneInfo(self.hass.config.time_zone)

        try:
            electricity_today = await self._async_get_electricity_prices(
                today, local_tz
            )
            for day in sorted({gas_day(now), gas_day(now + timedelta(hours=1))}):
                try:
                    gas_prices[day] = await self.energyzero.get_gas_prices(
                        start_date=day,
                        end_date=day,
                        price_type=(PriceType.MARKET_WITH_VAT, PriceType.ALL_IN),
                        local_tz=GAS_TIME_ZONE,
                    )
                except EnergyZeroNoDataError:
                    LOGGER.debug("No gas prices for %s", day)
            # Energy for tomorrow only after 14:00 UTC
            if now.hour >= THRESHOLD_HOUR:
                try:
                    electricity_tomorrow = await self._async_get_electricity_prices(
                        today + timedelta(days=1), local_tz
                    )
                except EnergyZeroNoDataError:
                    LOGGER.debug("No electricity prices for tomorrow")
        except EnergyZeroConnectionError as err:
            raise UpdateFailed("Error communicating with EnergyZero API") from err

        return EnergyZeroData(
            electricity_market_today=electricity_today[PriceType.MARKET_WITH_VAT],
            electricity_market_tomorrow=electricity_tomorrow.get(
                PriceType.MARKET_WITH_VAT
            ),
            electricity_all_in_today=electricity_today[PriceType.ALL_IN],
            electricity_all_in_tomorrow=electricity_tomorrow.get(PriceType.ALL_IN),
            gas_prices=gas_prices,
            electricity_price_step=self.electricity_price_step,
        )
