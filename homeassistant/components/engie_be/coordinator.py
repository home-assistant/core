"""DataUpdateCoordinator for the ENGIE Belgium integration."""

from abc import ABC, abstractmethod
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
    HappyHourEvent,
    HappyHourWindow,
    MonthlyPeaks,
    Peak,
    PriceSlot,
    ServicePoint,
    SolarSurplusForecasts,
    TouGridMeterSchedule,
    bare_ean,
)

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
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
    HAPPY_HOURS_SCAN_INTERVAL,
    LOGGER,
    PEAKS_SCAN_INTERVAL,
    PRICES_SCAN_INTERVAL,
    RELATIONS_SCAN_INTERVAL,
    SOLAR_SURPLUS_SCAN_INTERVAL,
    TOU_SCAN_INTERVAL,
    EngieBeTouDirection,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry

_DIRECTION_PREFIXES = ("OFFTAKE_", "INJECTION_")
_BLENDED_SLOT_CODE = "EN"
_SERVICE_POINT_REFRESH_INTERVAL = timedelta(days=1)


def mask_identifier(identifier: str) -> str:
    """Mask an account/meter identifier down to its last four characters."""
    return f"…{identifier[-4:]}"


def normalized_energy_type(energy_type: str | None) -> str:
    """Return the energy type in upper case, or an empty string when unknown."""
    return (energy_type or "").upper()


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

    slots: dict[tuple[str, EngieBeTouDirection, str], PriceSlot]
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
        slots: dict[tuple[str, EngieBeTouDirection, str], PriceSlot] = {}
        for ean_prices in prices.items:
            period = next(
                (period for period in ean_prices.periods if period.contains(today)),
                None,
            )
            if period is None:
                continue
            for direction, direction_slots in (
                (EngieBeTouDirection.OFFTAKE, period.offtake),
                (EngieBeTouDirection.INJECTION, period.injection),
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


class _EngieBeBoundaryCoordinator[_DataT](DataUpdateCoordinator[_DataT], ABC):
    """Coordinator that updates its entities at each transition in its data."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        ban: str,
        *,
        name: str,
        update_interval: timedelta,
    ) -> None:
        """Initialize the coordinator for one business agreement."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{name}_{mask_identifier(ban)}",
            update_interval=update_interval,
        )
        self.client = client
        self.ban = ban
        self._cancel_boundary: Callable[[], None] | None = None
        self._stopped = False

    @abstractmethod
    def _next_transition(self, data: _DataT) -> datetime | None:
        """Return the next moment after now that the entity states change."""

    @callback
    def _async_arm_next_boundary(self, data: _DataT) -> None:
        """Point a listener at the next transition of the given data."""
        self._async_cancel_boundary()
        if self._stopped or (transition := self._next_transition(data)) is None:
            return
        self._cancel_boundary = async_track_point_in_time(
            self.hass, self._async_boundary, transition
        )

    @callback
    def _async_cancel_boundary(self) -> None:
        """Cancel the pending boundary listener."""
        if self._cancel_boundary is not None:
            self._cancel_boundary()
            self._cancel_boundary = None

    @callback
    def _async_boundary(self, _now: datetime) -> None:
        """Update the entities at a transition and schedule the next one."""
        self._cancel_boundary = None
        self._async_arm_next_boundary(self.data)
        self.async_update_listeners()

    @override
    async def async_shutdown(self) -> None:
        """Cancel the boundary listener and shut down."""
        self._stopped = True
        self._async_cancel_boundary()
        await super().async_shutdown()


@dataclass(frozen=True)
class EngieBeTouData:
    """Time-of-use schedules of each meter's primary grid meter, keyed by EAN."""

    meters: dict[str, TouGridMeterSchedule]


class EngieBeTouCoordinator(_EngieBeBoundaryCoordinator[EngieBeTouData]):
    """Coordinator that fetches the time-of-use schedules of one business agreement."""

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
            config_entry,
            client,
            ban,
            name="tou",
            update_interval=TOU_SCAN_INTERVAL,
        )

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
    def _next_transition(self, data: EngieBeTouData) -> datetime | None:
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
class EngieBeHappyHoursData:
    """Happy Hours enrollment and windows of one business agreement."""

    enrolled: bool
    event: HappyHourEvent

    def current_or_next_window(self, now: datetime) -> HappyHourWindow | None:
        """Return the window running at the given moment or the next window."""
        return next((window for window in self.event.windows if window.end > now), None)


class EngieBeHappyHoursCoordinator(_EngieBeBoundaryCoordinator[EngieBeHappyHoursData]):
    """Coordinator that fetches the Happy Hours of one business agreement."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        ban: str,
    ) -> None:
        """Initialize the Happy Hours coordinator for one business agreement."""
        super().__init__(
            hass,
            config_entry,
            client,
            ban,
            name="happy_hours",
            update_interval=HAPPY_HOURS_SCAN_INTERVAL,
        )

    def unique_id(self, key: str) -> str:
        """Return the unique ID of the Happy Hours entity with the given key."""
        return f"{self.ban}_{key}"

    @callback
    def async_remove_entities(self, platform: Platform, keys: tuple[str, ...]) -> None:
        """Remove the Happy Hours entities of this household that this entry owns."""
        entity_registry = er.async_get(self.hass)
        for key in keys:
            entity_id = entity_registry.async_get_entity_id(
                platform, DOMAIN, self.unique_id(key)
            )
            if entity_id is None:
                continue
            entity_entry = entity_registry.async_get(entity_id)
            if TYPE_CHECKING:
                assert entity_entry is not None
            if entity_entry.config_entry_id == self.config_entry.entry_id:
                entity_registry.async_remove(entity_id)

    @override
    async def _async_update_data(self) -> EngieBeHappyHoursData:
        """Fetch the enrollment flag and, when enrolled, the Happy Hours windows."""
        with _raise_update_errors():
            flag = await self.client.async_get_feature_flag(
                self.ban, FeatureFlagKey.HAPPY_HOURS_SERVICE_ENABLED
            )
            event = (
                await self.client.async_get_happy_hour_event(self.ban)
                if flag.value
                else HappyHourEvent()
            )
        data = EngieBeHappyHoursData(enrolled=flag.value, event=event)
        self._async_arm_next_boundary(data)
        return data

    @override
    def _next_transition(self, data: EngieBeHappyHoursData) -> datetime | None:
        """Return the earliest window start or end after now."""
        now = dt_util.utcnow()
        return min(
            (
                boundary
                for window in data.event.windows
                for boundary in (window.start, window.end)
                if boundary > now
            ),
            default=None,
        )


@dataclass(frozen=True)
class EngieBeSolarSurplusData:
    """Solar surplus availability and forecasts of one business agreement."""

    enabled: bool
    forecasts: dict[str, SolarSurplusForecasts]


class EngieBeSolarSurplusCoordinator(
    _EngieBeBoundaryCoordinator[EngieBeSolarSurplusData]
):
    """Coordinator that fetches the solar surplus forecasts of one business agreement."""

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
            config_entry,
            client,
            ban,
            name="solar_surplus",
            update_interval=SOLAR_SURPLUS_SCAN_INTERVAL,
        )
        self.eans: tuple[str, ...] = ()
        self._failed_eans: set[str] = set()

    def unique_id(self, ean: str, key: str) -> str:
        """Return the unique ID of the solar surplus entity of an EAN."""
        return f"{self.ban}_{ean}_{key}"

    @callback
    def async_remove_entities(self, platform: Platform, keys: tuple[str, ...]) -> None:
        """Remove the solar surplus entities of this household that this entry owns."""
        entity_registry = er.async_get(self.hass)
        suffixes = tuple(f"_{key}" for key in keys)
        for entity_entry in er.async_entries_for_config_entry(
            entity_registry, self.config_entry.entry_id
        ):
            if (
                entity_entry.domain == platform
                and entity_entry.unique_id.startswith(f"{self.ban}_")
                and entity_entry.unique_id.endswith(suffixes)
            ):
                entity_registry.async_remove(entity_entry.entity_id)

    @override
    async def _async_update_data(self) -> EngieBeSolarSurplusData:
        """Fetch the feature flag and, when enabled, the forecast of each EAN."""
        with _raise_update_errors():
            flag = await self.client.async_get_feature_flag(
                self.ban, FeatureFlagKey.SOLAR_SURPLUS_SHOWN_DASHBOARD
            )
        data = EngieBeSolarSurplusData(
            enabled=flag.value,
            forecasts=await self._async_fetch_forecasts() if flag.value else {},
        )
        self._async_arm_next_boundary(data)
        return data

    async def _async_fetch_forecasts(self) -> dict[str, SolarSurplusForecasts]:
        """Fetch the forecasts, leaving out the EANs whose request failed."""
        eans = self.eans
        results = await asyncio.gather(
            *(
                self.client.async_get_solar_surplus_forecasts(self.ban, ean)
                for ean in eans
            ),
            return_exceptions=True,
        )
        forecasts: dict[str, SolarSurplusForecasts] = {}
        for ean, result in zip(eans, results, strict=True):
            if isinstance(result, EngieBeAuthenticationError):
                raise invalid_auth_error() from result
            if isinstance(result, EngieBeError):
                if ean not in self._failed_eans:
                    self._failed_eans.add(ean)
                    LOGGER.info(
                        "Solar surplus forecast for %s is unavailable: %s",
                        mask_identifier(bare_ean(ean)),
                        result,
                    )
                continue
            if isinstance(result, BaseException):
                raise result
            if ean in self._failed_eans:
                self._failed_eans.remove(ean)
                LOGGER.info(
                    "Solar surplus forecast for %s is available again",
                    mask_identifier(bare_ean(ean)),
                )
            forecasts[ean] = result
        return forecasts

    @override
    def _next_transition(self, data: EngieBeSolarSurplusData) -> datetime | None:
        """Return the next full hour, when the hourly forecast slots change."""
        if not data.forecasts:
            return None
        this_hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        return this_hour + timedelta(hours=1)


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
