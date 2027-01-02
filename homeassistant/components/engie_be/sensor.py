"""Sensor platform for the ENGIE Belgium integration."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import product
from typing import TYPE_CHECKING, NamedTuple, override

from aioengiebelgium import (
    EpexGranularity,
    EpexSlot,
    HappyHourWindow,
    Peak,
    SolarSurplusForecasts,
    SolarSurplusLevel,
    TouSlotCode,
    bare_ean,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    Platform,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    ATTRIBUTION,
    BRUSSELS_TIME_ZONE,
    LOGGER,
    EngieBeTouDirection,
    EngieBeTouSource,
)
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBeHappyHoursCoordinator,
    EngieBePeaksCoordinator,
    EngieBePeaksData,
    EngieBePricesCoordinator,
    EngieBePricesData,
    EngieBeSolarSurplusCoordinator,
    EngieBeTouCoordinator,
    epex_slot_covering,
    epex_slots_cover_day,
    epex_slots_for_day,
    normalize_slot_code,
    normalized_energy_type,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry, EngieBeHouseholdCoordinators

PARALLEL_UPDATES = 0

_UNIT = "EUR/kWh"
_UNIT_PER_CUBIC_METER = f"EUR/{UnitOfVolume.CUBIC_METERS}"
_SLOT_CODE_SUFFIXES = {
    "TOTAL_HOURS": "",
    "PEAK": "_peak",
    "OFFPEAK": "_offpeak",
    "SUPEROFFPEAK": "_superoffpeak",
}
_FALLBACK_SLOT_SUFFIX = "_slot"
_TOU_SLOT_CODES = [code.value for code in TouSlotCode]
_SOLAR_SURPLUS_LEVELS = [
    level.value for level in SolarSurplusLevel if level is not SolarSurplusLevel.NO_DATA
]
_ENERGY_TYPE_KEYS = {"ELECTRICITY": "electricity", "GAS": "gas"}
_FALLBACK_TYPE_KEY = "energy"


class _PriceSensorKey(NamedTuple):
    """Identify one price sensor within a household."""

    ban: str
    device_ean: str
    ean: str
    direction: EngieBeTouDirection
    slot_code: str
    per_cubic_meter: bool
    excl_vat: bool


class _TouSensorKey(NamedTuple):
    """Identify one ToU slot sensor within a household."""

    ban: str
    device_ean: str
    ean: str
    source: EngieBeTouSource
    direction: EngieBeTouDirection


class _SolarSensorKey(NamedTuple):
    """Identify the solar surplus sensors of one meter."""

    ban: str
    device_ean: str
    ean: str


@dataclass
class _SensorTracker:
    """Track created sensors and handle EAN device changes."""

    known_price: set[_PriceSensorKey] = field(default_factory=set)
    known_tou: set[_TouSensorKey] = field(default_factory=set)
    known_solar: set[_SolarSensorKey] = field(default_factory=set)
    add_price_sensors: Callable[[str | None], None] = field(init=False)
    add_tou_sensors: Callable[[str | None], None] = field(init=False)
    add_solar_sensors: Callable[[str | None], None] = field(init=False)

    @staticmethod
    def _clear_where[_T](known: set[_T], predicate: Callable[[_T], bool]) -> None:
        """Remove all entries from a set matching a predicate."""
        known.difference_update({key for key in known if predicate(key)})

    @callback
    def clear_ean(self, ean: str) -> None:
        """Clear the known sensors of a device EAN so they get recreated."""
        self._clear_where(self.known_price, lambda k: k.device_ean == ean)
        self._clear_where(self.known_tou, lambda k: k.device_ean == ean)
        self._clear_where(self.known_solar, lambda k: k.device_ean == ean)

    @callback
    def ensure_ean_sensors(self, ean: str) -> None:
        """Add the sensors of an EAN whose child device was created or recreated."""
        self.add_price_sensors(ean)
        self.add_tou_sensors(ean)
        self.add_solar_sensors(ean)

    @callback
    def clear_ban_price(self, ban: str) -> None:
        """Clear the known price sensors of a BAN."""
        self._clear_where(self.known_price, lambda k: k.ban == ban)

    @callback
    def clear_ban_tou(self, ban: str) -> None:
        """Clear the known ToU sensors of a BAN."""
        self._clear_where(self.known_tou, lambda k: k.ban == ban)

    @callback
    def clear_ban_solar(self, ban: str) -> None:
        """Clear the known solar surplus sensors of a BAN."""
        self._clear_where(self.known_solar, lambda k: k.ban == ban)


def _energy_type_key(ean: str, ean_energy_types: Mapping[str, str | None]) -> str:
    """Resolve the translation-key type dimension for an EAN."""
    energy_type = normalized_energy_type(ean_energy_types.get(bare_ean(ean)))
    return _ENERGY_TYPE_KEYS.get(energy_type, _FALLBACK_TYPE_KEY)


def _scan_ean(
    household: EngieBeHouseholdCoordinators, raw_ean: str, only_ean: str | None
) -> str | None:
    """Return the device EAN for a scanned endpoint EAN, or None when skipped."""
    canonical = household.canonical_ean(raw_ean)
    if canonical is None:
        household.warn_ambiguous_ean(raw_ean)
        return None
    if only_ean is not None and canonical != only_ean:
        return None
    return canonical


def _iter_scanned[_T](
    household: EngieBeHouseholdCoordinators,
    items: Iterable[tuple[str, _T]],
    only_ean: str | None,
) -> Iterator[tuple[str, str, _T]]:
    """Yield (raw_ean, canonical, payload) for items passing all EAN filters."""
    for raw_ean, payload in items:
        if not household.has_service_point(raw_ean):
            continue
        canonical = _scan_ean(household, raw_ean, only_ean)
        if canonical is None:
            continue
        yield raw_ean, canonical, payload


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    runtime_data = entry.runtime_data
    tracker = _SensorTracker()

    @callback
    def _async_add_new_entities(ean: str | None = None) -> None:
        """Add price sensors for any household/EAN/slot combination not yet known."""
        new_entities: list[EngieBePriceSensor] = []
        for ban, household in runtime_data.households.items():
            prices_data: EngieBePricesData | None = household.prices.data
            if prices_data is None:
                continue
            for raw_ean, canonical, (direction, slot_code) in _iter_scanned(
                household,
                (
                    (key_ean, (key_direction, key_slot_code))
                    for key_ean, key_direction, key_slot_code in prices_data.slots
                ),
                ean,
            ):
                type_key = _energy_type_key(raw_ean, household.prices.ean_energy_types)
                per_cubic_meter_options = [False]
                if (
                    type_key == "gas"
                    and bare_ean(raw_ean) in prices_data.gas_conversion_coefficients
                ):
                    per_cubic_meter_options.append(True)
                for per_cubic_meter, excl_vat in product(
                    per_cubic_meter_options, (False, True)
                ):
                    key = _PriceSensorKey(
                        ban,
                        canonical,
                        raw_ean,
                        direction,
                        slot_code,
                        per_cubic_meter,
                        excl_vat,
                    )
                    if key in tracker.known_price:
                        continue
                    tracker.known_price.add(key)
                    new_entities.append(
                        EngieBePriceSensor(
                            household.prices,
                            device_info=household.ean_device_info(canonical),
                            ean=raw_ean,
                            direction=direction,
                            slot_code=slot_code,
                            excl_vat=excl_vat,
                            per_cubic_meter=per_cubic_meter,
                            type_key=type_key,
                        )
                    )
        if new_entities:
            async_add_entities(new_entities)

    @callback
    def _async_add_new_tou_sensors(ean: str | None = None) -> None:
        """Add slot sensors for any household/EAN/source/direction combination not yet known."""
        new_entities: list[EngieBeTouSlotSensor] = []
        for ban, household in runtime_data.households.items():
            tou = household.tou
            if tou is None or tou.data is None:
                continue
            for raw_ean, canonical, meter in _iter_scanned(
                household, tou.data.meters.items(), ean
            ):
                for source in EngieBeTouSource:
                    if (tou_schedule := source.schedule(meter)) is None:
                        continue
                    for direction in EngieBeTouDirection:
                        slots = direction.schedule(tou_schedule)
                        if slots is None or not slots.has_multiple_slot_codes():
                            continue
                        key = _TouSensorKey(ban, canonical, raw_ean, source, direction)
                        if key in tracker.known_tou:
                            continue
                        tracker.known_tou.add(key)
                        new_entities.append(
                            EngieBeTouSlotSensor(
                                tou,
                                device_info=household.ean_device_info(canonical),
                                meter_ean=raw_ean,
                                source=source,
                                direction=direction,
                            )
                        )
        if new_entities:
            async_add_entities(new_entities)

    tracker.add_price_sensors = _async_add_new_entities
    tracker.add_tou_sensors = _async_add_new_tou_sensors
    _async_setup_solar_sensors(entry, async_add_entities, tracker)

    @callback
    def _async_add_household_sensors(bans: list[str]) -> None:
        """Follow the prices of new households and add their sensors."""
        for ban in bans:
            tracker.clear_ban_price(ban)
            entry.async_on_unload(
                runtime_data.households[ban].prices.async_add_listener(
                    _async_add_new_entities
                )
            )
        _async_add_new_entities()
        async_add_entities(
            EngieBePeaksSensor(
                runtime_data.households[ban].peaks,
                device_info=runtime_data.households[ban].ban_device_info,
                description=description,
            )
            for ban in bans
            for description in _CAPACITY_TARIFF_SENSORS
        )

    entry.async_on_unload(
        runtime_data.async_add_household_entities(_async_add_household_sensors)
    )

    @callback
    def _async_add_epex_sensors(epex: EngieBeEpexCoordinator, bans: list[str]) -> None:
        """Add the EPEX price sensors for the given households."""
        async_add_entities(
            EngieBeEpexPriceSensor(
                epex,
                ban=ban,
                device_info=runtime_data.households[ban].ban_device_info,
                description=description,
            )
            for ban in bans
            for description in _EPEX_SENSORS
        )

    entry.async_on_unload(runtime_data.async_add_epex_entities(_async_add_epex_sensors))

    @callback
    def _async_add_tou_sensors(bans: list[str]) -> None:
        """Follow the time-of-use schedules of new households and add their slot sensors."""
        for ban in bans:
            household = runtime_data.households[ban]
            if TYPE_CHECKING:
                assert household.tou is not None
            tracker.clear_ban_tou(ban)
            entry.async_on_unload(
                household.tou.async_add_listener(_async_add_new_tou_sensors)
            )
        _async_add_new_tou_sensors()

    entry.async_on_unload(runtime_data.async_add_tou_entities(_async_add_tou_sensors))
    entry.async_on_unload(
        runtime_data.async_add_ean_device_changed_listener(tracker.ensure_ean_sensors)
    )
    entry.async_on_unload(
        runtime_data.async_add_ean_device_removed_listener(tracker.clear_ean)
    )
    _async_setup_happy_hours_sensors(entry, async_add_entities)


@callback
def _async_setup_solar_sensors(
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    tracker: _SensorTracker,
) -> None:
    """Add the solar surplus sensors and follow each household."""
    runtime_data = entry.runtime_data

    @callback
    def _async_add_new_solar_sensors(ean: str | None = None) -> None:
        """Add the sensors of meters with solar data and remove them when disabled."""
        new_entities: list[EngieBeSolarSurplusSensor] = []
        for ban, household in runtime_data.households.items():
            coordinator = household.solar_surplus
            if not coordinator.last_update_success:
                continue
            if not coordinator.data.enabled:
                tracker.clear_ban_solar(ban)
                coordinator.async_remove_entities(
                    Platform.SENSOR,
                    tuple(description.key for description in _SOLAR_SURPLUS_SENSORS),
                )
                continue
            for raw_ean, canonical, forecasts in _iter_scanned(
                household, coordinator.data.forecasts.items(), ean
            ):
                key = _SolarSensorKey(ban, canonical, raw_ean)
                if key in tracker.known_solar or not forecasts.has_solar():
                    continue
                tracker.known_solar.add(key)
                new_entities.extend(
                    EngieBeSolarSurplusSensor(
                        coordinator,
                        device_info=household.ean_device_info(canonical),
                        ean=raw_ean,
                        description=description,
                    )
                    for description in _SOLAR_SURPLUS_SENSORS
                )
        if new_entities:
            async_add_entities(new_entities)

    @callback
    def _async_follow_households(bans: list[str]) -> None:
        """Follow the solar surplus of new households."""
        for ban in bans:
            tracker.clear_ban_solar(ban)
            entry.async_on_unload(
                runtime_data.households[ban].solar_surplus.async_add_listener(
                    _async_add_new_solar_sensors
                )
            )
        _async_add_new_solar_sensors()

    tracker.add_solar_sensors = _async_add_new_solar_sensors
    entry.async_on_unload(
        runtime_data.async_add_household_entities(_async_follow_households)
    )


@callback
def _async_setup_happy_hours_sensors(
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add and remove the Happy Hours sensors as households enroll and leave."""
    runtime_data = entry.runtime_data

    @callback
    def _async_add_happy_hours_sensors(bans: list[str]) -> None:
        """Add the Happy Hours timestamp sensors for the given households."""
        async_add_entities(
            EngieBeHappyHoursSensor(
                runtime_data.households[ban].happy_hours,
                device_info=runtime_data.households[ban].ban_device_info,
                description=description,
            )
            for ban in bans
            for description in _HAPPY_HOURS_SENSORS
        )

    entry.async_on_unload(
        runtime_data.async_add_happy_hours_entities(
            Platform.SENSOR,
            tuple(description.key for description in _HAPPY_HOURS_SENSORS),
            _async_add_happy_hours_sensors,
        )
    )


class EngieBePriceSensor(CoordinatorEntity[EngieBePricesCoordinator], SensorEntity):
    """Representation of an ENGIE Belgium energy price sensor."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_native_unit_of_measurement = _UNIT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 6

    def __init__(
        self,
        coordinator: EngieBePricesCoordinator,
        *,
        device_info: ChildDeviceInfo,
        ean: str,
        direction: EngieBeTouDirection,
        slot_code: str,
        excl_vat: bool,
        per_cubic_meter: bool,
        type_key: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._ean = ean
        self._direction = direction
        self._slot_code = slot_code
        self._excl_vat = excl_vat
        self._per_cubic_meter = per_cubic_meter

        unique_id = f"{coordinator.ban}_{ean}_{direction}_{slot_code}"
        if per_cubic_meter:
            unique_id = f"{unique_id}_per_m3"
            self._attr_native_unit_of_measurement = _UNIT_PER_CUBIC_METER
        self._attr_unique_id = f"{unique_id}_excl_vat" if excl_vat else unique_id

        normalized_slot_code = normalize_slot_code(slot_code)
        suffix = _SLOT_CODE_SUFFIXES.get(normalized_slot_code, _FALLBACK_SLOT_SUFFIX)
        translation_key = f"{type_key}_price_{direction}{suffix}"
        if per_cubic_meter:
            translation_key = f"{translation_key}_per_m3"
        if excl_vat:
            translation_key = f"{translation_key}_excl_vat"
        self._attr_translation_key = translation_key
        translation_placeholders: dict[str, str] = {}
        if suffix == _FALLBACK_SLOT_SUFFIX:
            translation_placeholders["slot_code"] = normalized_slot_code.lower()
        self._attr_translation_placeholders = translation_placeholders
        if excl_vat:
            self._attr_entity_registry_enabled_default = False

    @property
    @override
    def available(self) -> bool:
        """Return True only when this entity's slot is present in the current data."""
        data = self.coordinator.data
        return (
            super().available
            and (self._ean, self._direction, self._slot_code) in data.slots
            and (
                not self._per_cubic_meter
                or bare_ean(self._ean) in data.gas_conversion_coefficients
            )
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current price."""
        data = self.coordinator.data
        slot = data.slots[self._ean, self._direction, self._slot_code]
        price = slot.price_value_excl_vat if self._excl_vat else slot.price_value
        if price is None:
            return None
        if self._per_cubic_meter:
            return price * data.gas_conversion_coefficients[bare_ean(self._ean)]
        return price


@dataclass(frozen=True, kw_only=True)
class EngieBeEpexSensorEntityDescription(SensorEntityDescription):
    """Describes an EPEX day-ahead price sensor entity."""

    granularity: EpexGranularity
    slot_fn: Callable[[EngieBeEpexPriceSensor], EpexSlot | None]


_EPEX_SENSORS: tuple[EngieBeEpexSensorEntityDescription, ...] = (
    EngieBeEpexSensorEntityDescription(
        key="epex_current_hour",
        translation_key="epex_current_hour",
        granularity=EpexGranularity.HOURLY,
        state_class=SensorStateClass.MEASUREMENT,
        slot_fn=lambda entity: entity.current_slot(),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_next_hour",
        translation_key="epex_next_hour",
        granularity=EpexGranularity.HOURLY,
        slot_fn=lambda entity: entity.next_slot(),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_low_today_hour",
        translation_key="epex_low_today_hour",
        granularity=EpexGranularity.HOURLY,
        slot_fn=lambda entity: entity.extreme_slot(min),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_high_today_hour",
        translation_key="epex_high_today_hour",
        granularity=EpexGranularity.HOURLY,
        slot_fn=lambda entity: entity.extreme_slot(max),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_current_quarter_hour",
        translation_key="epex_current_quarter_hour",
        granularity=EpexGranularity.QUARTER_HOURLY,
        state_class=SensorStateClass.MEASUREMENT,
        slot_fn=lambda entity: entity.current_slot(),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_next_quarter_hour",
        translation_key="epex_next_quarter_hour",
        granularity=EpexGranularity.QUARTER_HOURLY,
        slot_fn=lambda entity: entity.next_slot(),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_low_today_quarter_hour",
        translation_key="epex_low_today_quarter_hour",
        granularity=EpexGranularity.QUARTER_HOURLY,
        slot_fn=lambda entity: entity.extreme_slot(min),
    ),
    EngieBeEpexSensorEntityDescription(
        key="epex_high_today_quarter_hour",
        translation_key="epex_high_today_quarter_hour",
        granularity=EpexGranularity.QUARTER_HOURLY,
        slot_fn=lambda entity: entity.extreme_slot(max),
    ),
)


class EngieBeEpexPriceSensor(CoordinatorEntity[EngieBeEpexCoordinator], SensorEntity):
    """EPEX day-ahead price sensor on a dynamic-tariff household device."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = _UNIT
    _attr_suggested_display_precision = 4

    entity_description: EngieBeEpexSensorEntityDescription

    def __init__(
        self,
        coordinator: EngieBeEpexCoordinator,
        *,
        ban: str,
        device_info: DeviceInfo,
        description: EngieBeEpexSensorEntityDescription,
    ) -> None:
        """Initialize the EPEX price sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_device_info = device_info
        self._attr_unique_id = f"{ban}_{description.key}"

    def _slots(self) -> tuple[EpexSlot, ...]:
        """Return the merged slots of this sensor's granularity."""
        return self.coordinator.data.slots(self.entity_description.granularity)

    def current_slot(self) -> EpexSlot | None:
        """Return the slot covering the current instant."""
        return epex_slot_covering(self._slots(), dt_util.utcnow())

    def next_slot(self) -> EpexSlot | None:
        """Return the slot covering one granularity step from now."""
        step = timedelta(minutes=self.entity_description.granularity.minutes)
        return epex_slot_covering(self._slots(), dt_util.utcnow() + step)

    def extreme_slot(self, choose: Callable[..., EpexSlot]) -> EpexSlot | None:
        """Return today's cheapest or most expensive slot in Brussels."""
        today = dt_util.now(BRUSSELS_TIME_ZONE).date()
        slots = self._slots()
        if not epex_slots_cover_day(slots, today, self.entity_description.granularity):
            return None
        return choose(
            epex_slots_for_day(slots, today),
            key=lambda slot: slot.value_eur_per_kwh,
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the EPEX day-ahead price."""
        slot = self.entity_description.slot_fn(self)
        return None if slot is None else slot.value_eur_per_kwh


class EngieBeTouSlotSensor(CoordinatorEntity[EngieBeTouCoordinator], SensorEntity):
    """Time-of-use slot sensor on an EAN child device."""

    _attr_attribution = ATTRIBUTION
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_has_entity_name = True
    _attr_options = _TOU_SLOT_CODES

    def __init__(
        self,
        coordinator: EngieBeTouCoordinator,
        *,
        device_info: ChildDeviceInfo,
        meter_ean: str,
        source: EngieBeTouSource,
        direction: EngieBeTouDirection,
    ) -> None:
        """Initialize the slot sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._attr_unique_id = f"{coordinator.ban}_{meter_ean}_{source}_{direction}"
        self._attr_translation_key = f"{source}_{direction}_slot"
        self._meter_ean = meter_ean
        self._source = source
        self._direction = direction
        self._warned_codes: set[str] = set()

    @property
    @override
    def native_value(self) -> str | None:
        """Return the slot code covering now, or None in a schedule gap."""
        meter = self.coordinator.data.meters.get(self._meter_ean)
        if meter is None or (tou_schedule := self._source.schedule(meter)) is None:
            return None
        if (direction_schedule := self._direction.schedule(tou_schedule)) is None:
            return None
        code, _ = direction_schedule.current_slot(
            dt_util.now(BRUSSELS_TIME_ZONE), BRUSSELS_TIME_ZONE
        )
        if code is None:
            return None
        if code not in _TOU_SLOT_CODES:
            if code not in self._warned_codes:
                self._warned_codes.add(code)
                LOGGER.warning("Unknown time-of-use slot code: %s", code)
            return None
        return code


def _monthly_peak_value[_T](
    get_value: Callable[[Peak], _T],
) -> Callable[[EngieBePeaksData], _T | None]:
    """Return a value function that reads one field of the displayed monthly peak."""
    return lambda data: None if data.peak is None else get_value(data.peak)


def _daily_peak_power_kw(data: EngieBePeaksData) -> float | None:
    """Return the power of the most recent daily peak in kW."""
    if not (daily_peaks := data.monthly.daily_peaks):
        return None
    return max(daily_peaks, key=lambda peak: peak.start).peak_kw


@dataclass(frozen=True, kw_only=True)
class EngieBePeaksSensorEntityDescription(SensorEntityDescription):
    """Describes a capacity tariff peak sensor entity."""

    value_fn: Callable[[EngieBePeaksData], float | datetime | None]


_CAPACITY_TARIFF_SENSORS: tuple[EngieBePeaksSensorEntityDescription, ...] = (
    EngieBePeaksSensorEntityDescription(
        key="capacity_tariff_monthly_power_peak",
        translation_key="capacity_tariff_monthly_power_peak",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        value_fn=_monthly_peak_value(lambda peak: peak.peak_kw),
    ),
    EngieBePeaksSensorEntityDescription(
        key="capacity_tariff_monthly_energy_peak",
        translation_key="capacity_tariff_monthly_energy_peak",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=_monthly_peak_value(lambda peak: peak.peak_kwh),
    ),
    EngieBePeaksSensorEntityDescription(
        key="capacity_tariff_monthly_peak_start",
        translation_key="capacity_tariff_monthly_peak_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_monthly_peak_value(lambda peak: peak.start),
    ),
    EngieBePeaksSensorEntityDescription(
        key="capacity_tariff_monthly_peak_end",
        translation_key="capacity_tariff_monthly_peak_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_monthly_peak_value(lambda peak: peak.end),
    ),
    EngieBePeaksSensorEntityDescription(
        key="capacity_tariff_daily_power_peak",
        translation_key="capacity_tariff_daily_power_peak",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        value_fn=_daily_peak_power_kw,
    ),
)


class EngieBePeaksSensor(CoordinatorEntity[EngieBePeaksCoordinator], SensorEntity):
    """Capacity tariff peak sensor on a business-agreement device."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    entity_description: EngieBePeaksSensorEntityDescription

    def __init__(
        self,
        coordinator: EngieBePeaksCoordinator,
        *,
        device_info: DeviceInfo,
        description: EngieBePeaksSensorEntityDescription,
    ) -> None:
        """Initialize the capacity tariff peak sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_device_info = device_info
        self._attr_unique_id = f"{coordinator.ban}_{description.key}"

    @property
    @override
    def native_value(self) -> float | datetime | None:
        """Return the sensor value derived from the peaks data."""
        return self.entity_description.value_fn(self.coordinator.data)


@dataclass(frozen=True, kw_only=True)
class EngieBeHappyHoursSensorEntityDescription(SensorEntityDescription):
    """Describes a Happy Hours timestamp sensor entity."""

    value_fn: Callable[[HappyHourWindow], datetime]


_HAPPY_HOURS_SENSORS: tuple[EngieBeHappyHoursSensorEntityDescription, ...] = (
    EngieBeHappyHoursSensorEntityDescription(
        key="happy_hours_next_start",
        translation_key="happy_hours_next_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda window: window.start,
    ),
    EngieBeHappyHoursSensorEntityDescription(
        key="happy_hours_next_end",
        translation_key="happy_hours_next_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda window: window.end,
    ),
)


class EngieBeHappyHoursSensor(
    CoordinatorEntity[EngieBeHappyHoursCoordinator], SensorEntity
):
    """Happy Hours timestamp sensor on a business-agreement device."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    entity_description: EngieBeHappyHoursSensorEntityDescription

    def __init__(
        self,
        coordinator: EngieBeHappyHoursCoordinator,
        *,
        device_info: DeviceInfo,
        description: EngieBeHappyHoursSensorEntityDescription,
    ) -> None:
        """Initialize the Happy Hours timestamp sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_device_info = device_info
        self._attr_unique_id = coordinator.unique_id(description.key)

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the bound of the running or next Happy Hours window."""
        window = self.coordinator.data.current_or_next_window(dt_util.utcnow())
        return None if window is None else self.entity_description.value_fn(window)


def _brussels_today() -> date:
    """Return the current date in Brussels."""
    return dt_util.now(BRUSSELS_TIME_ZONE).date()


def _solar_today_level(forecasts: SolarSurplusForecasts) -> str | None:
    """Return the surplus level of today, or None when ENGIE has none."""
    today = _brussels_today()
    level = next(
        (day.level for day in forecasts.forecasts if day.forecast_date == today), None
    )
    return level if level in _SOLAR_SURPLUS_LEVELS else None


def _solar_value_at(forecasts: SolarSurplusForecasts, moment: datetime) -> float | None:
    """Return the surplus of the hourly slot covering the given moment."""
    slot = forecasts.slot_covering(moment)
    return None if slot is None else slot.value


def _solar_today_values(forecasts: SolarSurplusForecasts) -> list[float]:
    """Return the surplus values of today's slots."""
    today = _brussels_today()
    return [
        slot.value
        for slot in forecasts.slots_for_local_date(today, BRUSSELS_TIME_ZONE)
        if slot.value is not None
    ]


def _solar_today_total(forecasts: SolarSurplusForecasts) -> float | None:
    """Return the total surplus of today."""
    values = _solar_today_values(forecasts)
    return round(sum(values), 3) if values else None


@dataclass(frozen=True, kw_only=True)
class EngieBeSolarSurplusSensorEntityDescription(SensorEntityDescription):
    """Describes a solar surplus sensor entity."""

    value_fn: Callable[[SolarSurplusForecasts], float | str | None]


_SOLAR_SURPLUS_SENSORS: tuple[EngieBeSolarSurplusSensorEntityDescription, ...] = (
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_forecast",
        translation_key="solar_surplus_forecast",
        device_class=SensorDeviceClass.ENUM,
        options=_SOLAR_SURPLUS_LEVELS,
        value_fn=_solar_today_level,
    ),
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_current_hour",
        translation_key="solar_surplus_current_hour",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=lambda forecasts: _solar_value_at(forecasts, dt_util.utcnow()),
    ),
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_next_hour",
        translation_key="solar_surplus_next_hour",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=lambda forecasts: _solar_value_at(
            forecasts, dt_util.utcnow() + timedelta(hours=1)
        ),
    ),
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_today_total",
        translation_key="solar_surplus_today_total",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=_solar_today_total,
    ),
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_today_peak",
        translation_key="solar_surplus_today_peak",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=lambda forecasts: max(_solar_today_values(forecasts), default=None),
    ),
)


class EngieBeSolarSurplusSensor(
    CoordinatorEntity[EngieBeSolarSurplusCoordinator], SensorEntity
):
    """Solar surplus sensor on an EAN child device."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    entity_description: EngieBeSolarSurplusSensorEntityDescription

    def __init__(
        self,
        coordinator: EngieBeSolarSurplusCoordinator,
        *,
        device_info: ChildDeviceInfo,
        ean: str,
        description: EngieBeSolarSurplusSensorEntityDescription,
    ) -> None:
        """Initialize the solar surplus sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._ean = ean
        self._attr_device_info = device_info
        self._attr_unique_id = coordinator.unique_id(ean, description.key)

    @property
    @override
    def available(self) -> bool:
        """Return True while the last fetch holds a forecast for this meter."""
        return super().available and self._ean in self.coordinator.data.forecasts

    @property
    @override
    def native_value(self) -> float | str | None:
        """Return the value read from the forecast of this meter."""
        return self.entity_description.value_fn(
            self.coordinator.data.forecasts[self._ean]
        )
