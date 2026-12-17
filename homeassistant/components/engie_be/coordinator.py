"""DataUpdateCoordinator for the ENGIE Belgium integration."""

import asyncio
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from http import HTTPStatus
from itertools import pairwise
from typing import TYPE_CHECKING, override

from aioengiebelgium import (
    BusinessAgreement,
    ChargingSessionChargeSettings,
    ElectricVehicle,
    EngieBeAuthenticationError,
    EngieBeClient,
    EngieBeCommunicationError,
    EngieBeError,
    EpexGranularity,
    EpexSlot,
    MonthlyPeaks,
    Peak,
    PriceSlot,
    ServicePoint,
    VehicleChargeStatus,
    bare_ean,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import async_track_utc_time_change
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
    VEHICLE_DEVICE_PREFIX,
    VEHICLES_SCAN_INTERVAL,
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


@contextmanager
def _raise_action_errors(
    hass: HomeAssistant, config_entry: EngieBeConfigEntry
) -> Iterator[None]:
    """Turn client errors of a user action into the matching Home Assistant errors.

    Start reauth when the login has expired.
    """
    try:
        yield
    except EngieBeAuthenticationError as err:
        config_entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except EngieBeError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err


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
        self.customer_account_numbers: list[str] = []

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
        # Like the households, keep the accounts when a poll lists none
        if account_numbers := [
            account.customer_account.customer_account_number
            for account in relations.accounts
        ]:
            self.customer_account_numbers = account_numbers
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


@dataclass
class EngieBeVehicleData:
    """State of one electric vehicle listed in the ENGIE Smart app."""

    vehicle: ElectricVehicle
    has_session: bool
    departure: datetime | None

    @property
    def smart_charging(self) -> bool:
        """Return whether the vehicle supports ENGIE Smart Charge."""
        return _supports_smart_charging(self.vehicle)


def vehicle_ids_from_identifiers(identifiers: Iterable[tuple[str, str]]) -> set[int]:
    """Return the ids of the vehicles that device identifiers stand for."""
    return {
        int(identifier.removeprefix(VEHICLE_DEVICE_PREFIX))
        for domain, identifier in identifiers
        if domain == DOMAIN and identifier.startswith(VEHICLE_DEVICE_PREFIX)
    }


def _active_session(
    vehicle: ElectricVehicle | None,
    settings: ChargingSessionChargeSettings | None,
) -> ChargingSessionChargeSettings | None:
    """Return the settings when they describe a session of a plugged-in vehicle.

    ENGIE keeps serving the charge settings of a finished session while the
    cable is unplugged, so a session only counts until the vehicle reports
    being unplugged. Without a vehicle to check, the settings alone decide.
    """
    if settings is None or settings.target_battery_level is None:
        return None
    charge_state = vehicle.charge_state if vehicle is not None else None
    if (
        charge_state is not None
        and charge_state.status == VehicleChargeStatus.UNPLUGGED
    ):
        return None
    return settings


def _supports_smart_charging(vehicle: ElectricVehicle) -> bool:
    """Return whether the vehicle supports ENGIE Smart Charge."""
    capabilities = vehicle.capabilities
    return capabilities is not None and bool(capabilities.smart_charging)


class EngieBeVehiclesCoordinator(DataUpdateCoordinator[dict[int, EngieBeVehicleData]]):
    """Coordinator that tracks the Smart Charge settings of the account's vehicles."""

    config_entry: EngieBeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: EngieBeConfigEntry,
        client: EngieBeClient,
        relations: EngieBeRelationsCoordinator,
    ) -> None:
        """Initialize the vehicles coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_vehicles",
            update_interval=VEHICLES_SCAN_INTERVAL,
        )
        self.client = client
        self.relations = relations

    async def async_set_departure_time(
        self, vehicle_id: int, departure: datetime
    ) -> None:
        """Set the departure time of the latest charging session.

        Smart Charge always sends the departure, battery target and direct flag
        together, so the session's current settings are read and sent along.
        The plug status comes from the last vehicles poll, so an unplug since
        then only surfaces on the refresh the write requests.
        """
        with _raise_action_errors(self.hass, self.config_entry):
            settings = await self._async_fetch_charge_settings(vehicle_id)
        data = self.data
        vehicle = (
            data[vehicle_id].vehicle
            if data is not None and vehicle_id in data
            else None
        )
        if (session := _active_session(vehicle, settings)) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="no_smart_charge_session"
            )
        if TYPE_CHECKING:
            assert session.target_battery_level is not None
        client = self.client
        with _raise_action_errors(self.hass, self.config_entry):
            updated = await client.async_update_latest_charging_session_charge_settings(
                vehicle_id,
                departure_time_override=departure,
                target_battery_level=session.target_battery_level,
                direct=bool(session.direct),
            )
        if (current := self.data) is not None and vehicle_id in current:
            current[vehicle_id] = replace(
                current[vehicle_id], departure=updated.departure_time_override
            )
            self.async_update_listeners()
        await self.async_refresh()

    async def _async_fetch_charge_settings(
        self, vehicle_id: int
    ) -> ChargingSessionChargeSettings | None:
        """Return the settings of the latest session, or None without a Smart Charge session."""
        try:
            return await self.client.async_get_latest_charging_session_charge_settings(
                vehicle_id
            )
        except EngieBeCommunicationError as err:
            if err.status == HTTPStatus.NOT_FOUND:
                return None
            raise

    @override
    async def _async_update_data(self) -> dict[int, EngieBeVehicleData]:
        """Fetch the account's vehicles and remove the devices of the unlisted ones."""
        data: dict[int, EngieBeVehicleData] = {}
        with _raise_update_errors():
            for account_number in self.relations.customer_account_numbers:
                vehicles = await self.client.async_get_electric_vehicles(account_number)
                for vehicle in vehicles.items:
                    if not vehicle.active:
                        continue
                    settings: ChargingSessionChargeSettings | None = None
                    if _supports_smart_charging(vehicle):
                        try:
                            settings = await self._async_fetch_charge_settings(
                                vehicle.id
                            )
                        except EngieBeAuthenticationError:
                            raise
                        except EngieBeError as err:
                            LOGGER.debug(
                                "Fetching the charge settings of vehicle %s failed: %s",
                                vehicle.id,
                                err,
                            )
                    session = _active_session(vehicle, settings)
                    data[vehicle.id] = EngieBeVehicleData(
                        vehicle=vehicle,
                        has_session=session is not None,
                        departure=(
                            session.departure_time_override
                            if session is not None
                            else None
                        ),
                    )
        if self.relations.customer_account_numbers:
            device_registry = dr.async_get(self.hass)
            for device_entry in dr.async_entries_for_config_entry(
                device_registry, self.config_entry.entry_id
            ):
                vehicle_ids = vehicle_ids_from_identifiers(device_entry.identifiers)
                if vehicle_ids and vehicle_ids.isdisjoint(data):
                    device_registry.async_remove_device(device_entry.id)
        return data
