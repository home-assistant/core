"""DataUpdateCoordinator for the ENGIE Belgium integration."""

import asyncio
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from typing import TYPE_CHECKING, override

from aioengiebelgium import (
    BusinessAgreement,
    EngieBeAuthenticationError,
    EngieBeClient,
    EngieBeError,
    EpexGranularity,
    EpexSlot,
    FeatureFlagKey,
    MonthlyPeaks,
    Peak,
    PriceSlot,
    ServicePoint,
    SolarSurplusForecasts,
    TouGridMeterSchedule,
    bare_ean,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_utc_time_change,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    BRUSSELS_TIME_ZONE,
    DOMAIN,
    EPEX_SCAN_INTERVAL,
    LOGGER,
    PEAKS_SCAN_INTERVAL,
    PRICES_SCAN_INTERVAL,
    RELATIONS_SCAN_INTERVAL,
    SOLAR_SURPLUS_SCAN_INTERVAL,
    TOU_SCAN_INTERVAL,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry

_DIRECTION_PREFIXES = ("OFFTAKE_", "INJECTION_")
_BLENDED_SLOT_CODE = "EN"
_SERVICE_POINT_REFRESH_INTERVAL = timedelta(days=1)


def mask_identifier(identifier: str) -> str:
    """Mask an account/meter identifier down to its last four characters."""
    return f"…{identifier[-4:]}"


def invalid_auth_error() -> ConfigEntryAuthFailed:
    """Return the error that asks the user to sign in again."""
    return ConfigEntryAuthFailed(
        translation_domain=DOMAIN, translation_key="invalid_auth"
    )


def _cannot_connect() -> UpdateFailed:
    """Return the error for a failed fetch from ENGIE."""
    return UpdateFailed(translation_domain=DOMAIN, translation_key="cannot_connect")


@contextmanager
def _raise_update_errors() -> Iterator[None]:
    """Turn client errors into the matching coordinator update errors."""
    try:
        yield
    except EngieBeAuthenticationError as err:
        raise invalid_auth_error() from err
    except EngieBeError as err:
        raise _cannot_connect() from err


def _brussels_day(slot: EpexSlot) -> date:
    """Return the Brussels calendar day an EPEX slot starts on."""
    return slot.start.astimezone(BRUSSELS_TIME_ZONE).date()


def normalize_slot_code(raw_code: str) -> str:
    """Strip a redundant direction prefix from a raw time-of-use slot code."""
    for prefix in _DIRECTION_PREFIXES:
        idx = raw_code.rfind(prefix)
        if idx != -1:
            return raw_code[idx + len(prefix) :]
    return raw_code


def _gas_conversion_coefficient(service_point: ServicePoint) -> float | None:
    """Return the kWh per m³ conversion factor of a gas service point, if any."""
    if (
        service_point.market_details is None
        or service_point.market_details.installation is None
    ):
        return None
    coefficient = service_point.market_details.installation.gas_conversion_coefficient
    if coefficient is None or coefficient <= 0:
        return None
    return coefficient


@dataclass(frozen=True)
class EngieBePricesData:
    """Pre-processed price lookup for one business agreement."""

    slots: dict[tuple[str, str, str], PriceSlot]
    eans: tuple[str, ...]
    gas_conversion_coefficients: dict[str, float]


class EngieBeRelationsCoordinator(DataUpdateCoordinator[dict[str, BusinessAgreement]]):
    """Coordinator that tracks the active business agreements and whether the account lists any."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
    ) -> None:
        """Initialize the relations coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_relations",
            update_interval=RELATIONS_SCAN_INTERVAL,
        )
        self.client = client
        self.any_agreements = False

    @override
    async def _async_update_data(self) -> dict[str, BusinessAgreement]:
        """Fetch the account's active business agreements."""
        with _raise_update_errors():
            relations = await self.client.async_get_customer_account_relations()

        all_agreements = [
            agreement
            for account in relations.accounts
            for agreement in account.customer_account.business_agreements
        ]
        self.any_agreements = bool(all_agreements)
        agreements = {
            agreement.business_agreement_number: agreement
            for agreement in all_agreements
            if agreement.active
        }
        if not agreements:
            LOGGER.debug("No active business agreements found")
        return agreements


class EngieBePricesCoordinator(DataUpdateCoordinator[EngieBePricesData]):
    """Coordinator that fetches energy prices for one business agreement."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        ban: str,
        agreement: BusinessAgreement,
    ) -> None:
        """Initialize the prices coordinator for one business agreement."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_prices_{mask_identifier(ban)}",
            update_interval=PRICES_SCAN_INTERVAL,
        )
        self.client = client
        self.ban = ban
        self.ean_energy_types: dict[str, str | None] = {}
        self._gas_conversion_coefficients: dict[str, float] = {}
        self._service_points_refreshed_at: dict[str, datetime] = {}
        address = (
            agreement.consumption_address.format()
            if agreement.consumption_address is not None
            else ""
        )
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, ban)},
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="ENGIE Belgium",
            name=address or None,
            translation_key=None if address else "business_agreement",
            translation_placeholders={"ban": mask_identifier(ban)},
        )

    def _service_point_due(self, ean: str, now: datetime) -> bool:
        """Return True when the service point of a bare EAN needs a fresh fetch."""
        refreshed_at = self._service_points_refreshed_at.get(ean)
        return (
            refreshed_at is None
            or now - refreshed_at >= _SERVICE_POINT_REFRESH_INTERVAL
        )

    @override
    async def _async_update_data(self) -> EngieBePricesData:
        """Fetch this household's prices and pre-process them into a slot lookup."""
        with _raise_update_errors():
            prices = await self.client.async_get_prices(self.ban)

        now = dt_util.utcnow()
        raw_ean_by_bare: dict[str, str] = {}
        for ean_prices in prices.items:
            if self._service_point_due(bare := bare_ean(ean_prices.ean), now):
                raw_ean_by_bare.setdefault(bare, ean_prices.ean)
        if raw_ean_by_bare:
            service_points = await asyncio.gather(
                *(
                    self.client.async_get_service_point(ean)
                    for ean in raw_ean_by_bare.values()
                ),
                return_exceptions=True,
            )
            for bare, service_point_result in zip(
                raw_ean_by_bare, service_points, strict=True
            ):
                if isinstance(service_point_result, EngieBeAuthenticationError):
                    raise invalid_auth_error() from service_point_result
                if isinstance(service_point_result, EngieBeError):
                    LOGGER.debug(
                        "Fetching service point for %s failed: %s",
                        mask_identifier(bare),
                        service_point_result,
                    )
                    continue
                if isinstance(service_point_result, BaseException):
                    raise service_point_result
                self.ean_energy_types.update(service_point_result.ean_energy_types)
                self.ean_energy_types.setdefault(bare, None)
                if (
                    coefficient := _gas_conversion_coefficient(service_point_result)
                ) is None:
                    self._gas_conversion_coefficients.pop(bare, None)
                else:
                    self._gas_conversion_coefficients[bare] = coefficient
                self._service_points_refreshed_at[bare] = now

        today = dt_util.now(BRUSSELS_TIME_ZONE).date()
        slots: dict[tuple[str, str, str], PriceSlot] = {}
        for ean_prices in prices.items:
            period = next(
                (period for period in ean_prices.periods if period.contains(today)),
                None,
            )
            if period is None:
                continue
            for direction, direction_slots in (
                ("offtake", period.offtake),
                ("injection", period.injection),
            ):
                for slot in direction_slots:
                    normalized = normalize_slot_code(slot.time_of_use_slot_code)
                    if normalized == _BLENDED_SLOT_CODE:
                        continue
                    slots[ean_prices.ean, direction, slot.time_of_use_slot_code] = slot

        return EngieBePricesData(
            slots=slots,
            eans=tuple(ean_prices.ean for ean_prices in prices.items),
            gas_conversion_coefficients=dict(self._gas_conversion_coefficients),
        )


@dataclass(frozen=True)
class EngieBeEpexData:
    """Merged EPEX day-ahead price slots covering today and tomorrow."""

    by_granularity: Mapping[EpexGranularity, tuple[EpexSlot, ...]]

    def slots(self, granularity: EpexGranularity) -> tuple[EpexSlot, ...]:
        """Return the merged slots for one granularity."""
        return self.by_granularity[granularity]


def epex_slots_for_day(slots: Iterable[EpexSlot], day: date) -> tuple[EpexSlot, ...]:
    """Return the EPEX slots that start on the given Brussels calendar day."""
    return tuple(slot for slot in slots if _brussels_day(slot) == day)


def epex_slot_covering(slots: Iterable[EpexSlot], moment: datetime) -> EpexSlot | None:
    """Return the EPEX slot that covers the given aware moment."""
    return next((slot for slot in slots if slot.start <= moment < slot.end), None)


def epex_window(day: date) -> tuple[datetime, datetime]:
    """Return the Brussels-local start and end of one calendar day."""
    start = datetime.combine(day, time(), tzinfo=BRUSSELS_TIME_ZONE)
    return start, start + timedelta(days=1)


def epex_slots_cover_day(
    slots: Iterable[EpexSlot], day: date, granularity: EpexGranularity
) -> bool:
    """Return True when the slots tile the Brussels calendar day without gaps."""
    start, end = epex_window(day)
    duration = timedelta(minutes=granularity.minutes)
    day_slots = sorted(epex_slots_for_day(slots, day), key=lambda slot: slot.start)
    if not day_slots or day_slots[0].start != start or day_slots[-1].end != end:
        return False
    if any(slot.end - slot.start != duration for slot in day_slots):
        return False
    return all(slot.end == following.start for slot, following in pairwise(day_slots))


def epex_day_available(data: EngieBeEpexData, day: date) -> bool:
    """Return True when both granularities fully cover the given day."""
    return all(
        epex_slots_cover_day(data.slots(granularity), day, granularity)
        for granularity in EpexGranularity
    )


@dataclass(frozen=True)
class EngieBePeaksData:
    """Capacity tariff peaks of one business agreement."""

    monthly: MonthlyPeaks
    previous_month: MonthlyPeaks | None

    @property
    def _source(self) -> MonthlyPeaks | None:
        """Return the month whose peak is displayed."""
        if self.monthly.peak_of_the_month is not None:
            return self.monthly
        if (
            self.previous_month is not None
            and self.previous_month.peak_of_the_month is not None
        ):
            return self.previous_month
        return None

    @property
    def peak(self) -> Peak | None:
        """Return this month's peak, or last month's peak when this month has none yet."""
        if (source := self._source) is None:
            return None
        return source.peak_of_the_month

    @property
    def is_fallback(self) -> bool:
        """Return True when the displayed peak belongs to the previous month."""
        return self.monthly.peak_of_the_month is None and self.peak is not None

    @property
    def peak_month(self) -> str | None:
        """Return the YYYY-MM month the displayed peak belongs to."""
        if (source := self._source) is None or None in (source.year, source.month):
            return None
        return f"{source.year}-{source.month:02d}"


class EngieBePeaksCoordinator(DataUpdateCoordinator[EngieBePeaksData]):
    """Coordinator that fetches capacity tariff peaks for one business agreement."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        ban: str,
    ) -> None:
        """Initialize the peaks coordinator for one business agreement."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_peaks_{mask_identifier(ban)}",
            update_interval=PEAKS_SCAN_INTERVAL,
        )
        self.client = client
        self.ban = ban

    @override
    async def _async_update_data(self) -> EngieBePeaksData:
        """Fetch this month's peaks, plus last month's when this month has no peak yet."""
        today = dt_util.now(BRUSSELS_TIME_ZONE).date()
        last_month = today.replace(day=1) - timedelta(days=1)
        with _raise_update_errors():
            monthly = await self.client.async_get_monthly_peaks(
                self.ban, today.year, today.month
            )
            previous_month: MonthlyPeaks | None = None
            if monthly.peak_of_the_month is None:
                previous_month = await self.client.async_get_monthly_peaks(
                    self.ban, last_month.year, last_month.month
                )
        return EngieBePeaksData(monthly=monthly, previous_month=previous_month)


class EngieBeBoundaryCoordinator[_DataT](DataUpdateCoordinator[_DataT]):
    """Base for coordinators that wake entities at the next slot boundary."""

    _cancel_boundary: Callable[[], None] | None = None
    _stopped: bool = False

    def _next_boundary(self, data: _DataT) -> datetime | None:
        """Return the earliest upcoming slot boundary in the given data, or None."""
        raise NotImplementedError

    @callback
    def _async_arm_next_boundary(self, data: _DataT) -> None:
        """Point a listener at the earliest upcoming slot boundary."""
        self._async_cancel_boundary()
        if self._stopped or (boundary := self._next_boundary(data)) is None:
            return
        self._cancel_boundary = async_track_point_in_time(
            self.hass, self._async_slot_boundary, boundary
        )

    @callback
    def _async_cancel_boundary(self) -> None:
        """Cancel the pending slot boundary listener."""
        if self._cancel_boundary is not None:
            self._cancel_boundary()
            self._cancel_boundary = None

    @callback
    def _async_slot_boundary(self, _now: datetime) -> None:
        """Wake the entities at a slot boundary and arm the next one."""
        self._cancel_boundary = None
        if self.data is not None:
            self._async_arm_next_boundary(self.data)
        self.async_update_listeners()

    @override
    async def async_shutdown(self) -> None:
        """Cancel the slot boundary listener and shut down."""
        self._stopped = True
        self._async_cancel_boundary()
        await super().async_shutdown()


@dataclass(frozen=True)
class EngieBeTouData:
    """Time-of-use schedules of each meter's primary grid meter, keyed by EAN."""

    meters: dict[str, TouGridMeterSchedule]


class EngieBeTouCoordinator(EngieBeBoundaryCoordinator[EngieBeTouData]):
    """Coordinator that fetches the time-of-use schedules of one business agreement."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        ban: str,
    ) -> None:
        """Initialize the ToU coordinator for one business agreement."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_tou_{mask_identifier(ban)}",
            update_interval=TOU_SCAN_INTERVAL,
        )
        self.client = client
        self.ban = ban

    @override
    async def _async_update_data(self) -> EngieBeTouData:
        """Fetch the schedules of each meter's primary grid meter, keyed by EAN."""
        with _raise_update_errors():
            schedules = await self.client.async_get_tou_schedules(self.ban)
        data = EngieBeTouData(
            meters={
                item.ean_with_suffix: meter
                for item in schedules.items
                if (meter := item.primary_meter()) is not None
            }
        )
        self._async_arm_next_boundary(data)
        return data

    @override
    def _next_boundary(self, data: EngieBeTouData) -> datetime | None:
        """Return the earliest slot transition across the given schedules, from now."""
        now = dt_util.now(BRUSSELS_TIME_ZONE)
        transitions: list[datetime] = []
        for meter in data.meters.values():
            for schedule in (meter.supplier, meter.dgo_tgo):
                if schedule is None:
                    continue
                for direction in (schedule.offtake, schedule.injection):
                    if direction is None:
                        continue
                    _, transition = direction.current_slot(now, BRUSSELS_TIME_ZONE)
                    if transition is not None:
                        transitions.append(transition)
        return min(transitions, default=None)


@dataclass(frozen=True)
class EngieBeSolarSurplusData:
    """Solar surplus flag state and per-EAN forecasts of one business agreement."""

    flag_on: bool
    forecasts: Mapping[str, SolarSurplusForecasts]
    failed_eans: frozenset[str]
    electricity_eans: tuple[str, ...]
    confirmed_inactive_eans: tuple[str, ...]

    def solar_eans(self) -> list[str]:
        """Return the EANs that currently have real forecast data."""
        if not self.flag_on:
            return []
        return [ean for ean, f in self.forecasts.items() if f.has_solar()]


class EngieBeSolarSurplusCoordinator(
    EngieBeBoundaryCoordinator[EngieBeSolarSurplusData]
):
    """Coordinator that fetches solar surplus forecasts for one business agreement."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        ban: str,
    ) -> None:
        """Initialize the solar surplus coordinator for one business agreement."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_solar_surplus_{mask_identifier(ban)}",
            update_interval=SOLAR_SURPLUS_SCAN_INTERVAL,
        )
        self.client = client
        self.ban = ban
        self._electricity_eans: tuple[str, ...] = ()
        self._service_points_refreshed_at: datetime | None = None
        self._unavailable_eans: set[str] = set()

    def _known_electricity_eans(
        self, previous: EngieBeSolarSurplusData | None
    ) -> set[str]:
        """Return every EAN confirmed as an electricity meter up to this run."""
        known = set(self._electricity_eans)
        if previous is not None:
            known.update(previous.electricity_eans)
        return known

    @override
    async def _async_update_data(self) -> EngieBeSolarSurplusData:
        """Fetch the feature flag and the solar surplus forecasts of each electricity EAN."""
        with _raise_update_errors():
            flag = await self.client.async_get_feature_flag(
                self.ban, FeatureFlagKey.SOLAR_SURPLUS_SHOWN_DASHBOARD
            )

        now = dt_util.utcnow()
        if (
            self._service_points_refreshed_at is None
            or now - self._service_points_refreshed_at
            >= _SERVICE_POINT_REFRESH_INTERVAL
        ):
            try:
                response = await self.client.async_get_service_points(self.ban)
            except EngieBeAuthenticationError as err:
                raise invalid_auth_error() from err
            except EngieBeError as err:
                if flag.value and not self._electricity_eans:
                    raise _cannot_connect() from err
                LOGGER.debug(
                    "Fetching service points for %s failed: %s",
                    mask_identifier(self.ban),
                    err,
                )
            else:
                self._electricity_eans = tuple(
                    item.ean_with_suffix
                    for item in response.items
                    if item.division == "ELECTRICITY"
                    and item.ean_with_suffix is not None
                )
                self._service_points_refreshed_at = now

        previous: EngieBeSolarSurplusData | None = self.data_or_none
        if not flag.value:
            self._async_cancel_boundary()
            return EngieBeSolarSurplusData(
                flag_on=False,
                forecasts={},
                failed_eans=frozenset(),
                electricity_eans=self._electricity_eans,
                confirmed_inactive_eans=tuple(self._known_electricity_eans(previous)),
            )

        results = await asyncio.gather(
            *(
                self.client.async_get_solar_surplus_forecasts(self.ban, ean)
                for ean in self._electricity_eans
            ),
            return_exceptions=True,
        )
        previous_forecasts = previous.forecasts if previous is not None else {}
        forecasts: dict[str, SolarSurplusForecasts] = {}
        failed: set[str] = set()
        for ean, result in zip(self._electricity_eans, results, strict=True):
            if isinstance(result, EngieBeAuthenticationError):
                raise invalid_auth_error() from result
            if isinstance(result, EngieBeError):
                if ean in previous_forecasts:
                    forecasts[ean] = previous_forecasts[ean]
                failed.add(ean)
                if ean not in self._unavailable_eans:
                    self._unavailable_eans.add(ean)
                    LOGGER.debug(
                        "Fetching solar surplus forecast for %s failed: %s",
                        mask_identifier(ean),
                        result,
                    )
                continue
            if isinstance(result, BaseException):
                raise result
            self._unavailable_eans.discard(ean)
            forecasts[ean] = result

        confirmed_inactive = {
            ean
            for ean, forecast in forecasts.items()
            if ean not in failed and not forecast.has_solar()
        }
        confirmed_inactive.update(
            ean
            for ean in self._known_electricity_eans(previous)
            if ean not in self._electricity_eans
        )
        data = EngieBeSolarSurplusData(
            flag_on=True,
            forecasts=forecasts,
            failed_eans=frozenset(failed),
            electricity_eans=self._electricity_eans,
            confirmed_inactive_eans=tuple(confirmed_inactive),
        )
        self._async_arm_next_boundary(data)
        return data

    @override
    def _next_boundary(self, data: EngieBeSolarSurplusData) -> datetime | None:
        """Return the earliest upcoming slot start across all forecasts."""
        now = dt_util.utcnow()
        boundaries = [
            boundary
            for forecast in data.forecasts.values()
            if (boundary := forecast.next_hour_boundary(now)) is not None
        ]
        return min(boundaries, default=None)


class EngieBeEpexCoordinator(DataUpdateCoordinator[EngieBeEpexData]):
    """Coordinator that fetches Belgian EPEX day-ahead prices for both granularities."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
    ) -> None:
        """Initialize the EPEX coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_epex",
            update_interval=EPEX_SCAN_INTERVAL,
        )
        self.client = client
        self.data = EngieBeEpexData(by_granularity=dict.fromkeys(EpexGranularity, ()))
        self._listener_unsub: Callable[[], None] | None = async_track_utc_time_change(
            hass,
            self._async_quarter_hour_tick,
            minute=(0, 15, 30, 45),
            second=0,
        )

    @callback
    def _async_quarter_hour_tick(self, _now: datetime) -> None:
        """Notify the entities on every quarter-hour boundary."""
        self.async_update_listeners()

    @override
    async def async_shutdown(self) -> None:
        """Cancel the quarter-hour listener timer and shut down."""
        if self._listener_unsub is not None:
            self._listener_unsub()
            self._listener_unsub = None
        await super().async_shutdown()

    @override
    async def _async_update_data(self) -> EngieBeEpexData:
        """Fetch EPEX prices for each day and granularity without full coverage."""
        today = dt_util.now(BRUSSELS_TIME_ZONE).date()
        tomorrow = today + timedelta(days=1)
        slots = {
            granularity: [
                slot
                for slot in self.data.slots(granularity)
                if _brussels_day(slot) >= today
            ]
            for granularity in EpexGranularity
        }
        for day, required in ((today, True), (tomorrow, False)):
            for granularity in EpexGranularity:
                if epex_slots_cover_day(slots[granularity], day, granularity):
                    continue
                try:
                    payload = await self.client.async_get_epex_prices(
                        *epex_window(day), granularity=granularity
                    )
                except EngieBeAuthenticationError as err:
                    raise invalid_auth_error() from err
                except EngieBeError as err:
                    if required:
                        raise _cannot_connect() from err
                    LOGGER.debug("Fetching EPEX prices for %s failed: %s", day, err)
                    continue
                slots[granularity] = [
                    slot for slot in slots[granularity] if _brussels_day(slot) != day
                ] + list(payload.slots)
        return EngieBeEpexData(
            by_granularity={
                granularity: tuple(
                    sorted(granularity_slots, key=lambda slot: slot.start)
                )
                for granularity, granularity_slots in slots.items()
            }
        )
