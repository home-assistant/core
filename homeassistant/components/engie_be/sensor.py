"""Sensor platform for the ENGIE Belgium integration."""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import product
from typing import TYPE_CHECKING, NamedTuple, override

from aioengiebelgium import (
    EpexGranularity,
    EpexSlot,
    Peak,
    SolarSurplusForecasts,
    SolarSurplusLevel,
    TouDirectionSchedule,
    TouSchedule,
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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, BRUSSELS_TIME_ZONE, DOMAIN, LOGGER
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBePeaksCoordinator,
    EngieBePeaksData,
    EngieBePricesCoordinator,
    EngieBePricesData,
    EngieBeSolarSurplusCoordinator,
    EngieBeTouCoordinator,
    EngieBeTouData,
    epex_slot_covering,
    epex_slots_cover_day,
    epex_slots_for_day,
    normalize_slot_code,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry, EngieBeHouseholdCoordinators, SolarSensorKey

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
_SOLAR_SURPLUS_LEVELS = frozenset(
    item.value for item in SolarSurplusLevel if item is not SolarSurplusLevel.NO_DATA
)
_ENERGY_TYPE_KEYS = {"ELECTRICITY": "electricity", "GAS": "gas"}
_FALLBACK_TYPE_KEY = "energy"


class _PriceSensorKey(NamedTuple):
    """Identify one price sensor within a household."""

    ean: str
    direction: str
    slot_code: str
    per_cubic_meter: bool
    excl_vat: bool


def _energy_type_key(ean: str, ean_energy_types: Mapping[str, str | None]) -> str:
    """Resolve the translation-key type dimension for an EAN."""
    energy_type = (ean_energy_types.get(bare_ean(ean)) or "").upper()
    return _ENERGY_TYPE_KEYS.get(energy_type, _FALLBACK_TYPE_KEY)


def _duplicate_type_eans(
    eans: Iterable[str], ean_energy_types: Mapping[str, str | None]
) -> set[str]:
    """Return the EANs whose energy type recurs more than once in a household."""
    type_keys = {ean: _energy_type_key(ean, ean_energy_types) for ean in eans}
    counts = Counter(type_keys.values())
    return {ean for ean, type_key in type_keys.items() if counts[type_key] > 1}


class EngieBeTouDirection(StrEnum):
    """Direction of a time-of-use schedule."""

    OFFTAKE = "offtake"
    INJECTION = "injection"

    def schedule(self, schedule: TouSchedule) -> TouDirectionSchedule | None:
        """Return the part of a time-of-use schedule for this direction."""
        return (
            schedule.offtake
            if self is EngieBeTouDirection.OFFTAKE
            else schedule.injection
        )


class _TouSensorKey(NamedTuple):
    """Identify one slot sensor within a household."""

    ean: str
    direction: EngieBeTouDirection


def _tou_slot_keys(tou_data: EngieBeTouData) -> list[_TouSensorKey]:
    """Return the EAN and direction of each multi-rate supplier schedule."""
    return [
        _TouSensorKey(ean, direction)
        for ean, meter in tou_data.meters.items()
        if (supplier := meter.supplier) is not None
        for direction in EngieBeTouDirection
        if (slots := direction.schedule(supplier)) is not None
        and slots.has_multiple_slot_codes()
    ]


def _has_several_slot_meters(keys: Iterable[_TouSensorKey]) -> bool:
    """Return True when the slot sensors belong to more than one meter."""
    return len({key.ean for key in keys}) > 1


@dataclass
class _TouKnownSensors:
    """Slot sensors already added for one household.

    unsuffixed is True once any of them was named without EAN digits.
    """

    keys: set[_TouSensorKey] = field(default_factory=set)
    unsuffixed: bool = False


def _new_household_tou_sensors(
    household: EngieBeHouseholdCoordinators,
    known: _TouKnownSensors,
) -> list[EngieBeTouSlotSensor]:
    """Build the slot sensors of one household's EAN/direction combinations not yet known.

    Names get the last 4 EAN digits when more than one meter of the household has a slot sensor.
    """
    tou = household.tou
    if tou is None or tou.data is None:
        return []
    slot_keys = _tou_slot_keys(tou.data)
    add_ean_suffix = _has_several_slot_meters(slot_keys)
    new_entities: list[EngieBeTouSlotSensor] = []
    for key in slot_keys:
        if key in known.keys:
            continue
        known.keys.add(key)
        new_entities.append(
            EngieBeTouSlotSensor(
                tou,
                device_info=household.prices.device_info,
                meter_ean=key.ean,
                direction=key.direction,
                ean_suffix=bare_ean(key.ean)[-4:] if add_ean_suffix else "",
            )
        )
    if new_entities:
        known.unsuffixed = known.unsuffixed or not add_ean_suffix
    return new_entities


def _tou_names_outdated(
    households: Mapping[str, EngieBeHouseholdCoordinators],
    known_sensors: Mapping[str, _TouKnownSensors],
) -> bool:
    """Return True when a household has several slot meters while an existing slot sensor was named without EAN digits."""
    return any(
        sensors.unsuffixed and _has_several_slot_meters(_tou_slot_keys(tou.data))
        for ban, sensors in known_sensors.items()
        if (household := households.get(ban)) is not None
        and (tou := household.tou) is not None
        and tou.data is not None
    )


def _new_tou_sensors(
    households: Mapping[str, EngieBeHouseholdCoordinators],
    known_sensors: dict[str, _TouKnownSensors],
) -> list[EngieBeTouSlotSensor]:
    """Build the slot sensors of any household/EAN/direction combination not yet known."""
    return [
        sensor
        for ban, sensors in known_sensors.items()
        if (household := households.get(ban)) is not None
        for sensor in _new_household_tou_sensors(household, sensors)
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    runtime_data = entry.runtime_data
    known_price_sensors: dict[str, set[_PriceSensorKey]] = {}

    @callback
    def _async_add_new_entities() -> None:
        """Add price sensors for any household/EAN/slot combination not yet known."""
        new_entities: list[EngieBePriceSensor] = []
        for ban, household in runtime_data.households.items():
            prices_data: EngieBePricesData | None = household.prices.data
            if prices_data is None:
                continue
            household_sensors = known_price_sensors[ban]
            duplicate_eans = _duplicate_type_eans(
                prices_data.eans, household.prices.ean_energy_types
            )
            for ean, direction, slot_code in prices_data.slots:
                type_key = _energy_type_key(ean, household.prices.ean_energy_types)
                ean_suffix = bare_ean(ean)[-4:] if ean in duplicate_eans else ""
                per_cubic_meter_options = [False]
                if (
                    type_key == "gas"
                    and bare_ean(ean) in prices_data.gas_conversion_coefficients
                ):
                    per_cubic_meter_options.append(True)
                for per_cubic_meter, excl_vat in product(
                    per_cubic_meter_options, (False, True)
                ):
                    key = _PriceSensorKey(
                        ean, direction, slot_code, per_cubic_meter, excl_vat
                    )
                    if key in household_sensors:
                        continue
                    household_sensors.add(key)
                    new_entities.append(
                        EngieBePriceSensor(
                            household.prices,
                            ean=ean,
                            direction=direction,
                            slot_code=slot_code,
                            excl_vat=excl_vat,
                            per_cubic_meter=per_cubic_meter,
                            type_key=type_key,
                            ean_suffix=ean_suffix,
                        )
                    )
        if new_entities:
            async_add_entities(new_entities)

    @callback
    def _async_add_household_sensors(bans: list[str]) -> None:
        """Follow the prices of new households and add their sensors."""
        for ban in bans:
            known_price_sensors[ban] = set()
            entry.async_on_unload(
                runtime_data.households[ban].prices.async_add_listener(
                    _async_add_new_entities
                )
            )
        _async_add_new_entities()
        async_add_entities(
            EngieBePeaksSensor(
                runtime_data.households[ban].peaks,
                device_info=runtime_data.households[ban].prices.device_info,
                description=description,
            )
            for ban in bans
            for description in _CAPACITY_TARIFF_SENSORS
        )

    runtime_data.async_add_household_entities(_async_add_household_sensors)

    @callback
    def _async_add_epex_sensors(epex: EngieBeEpexCoordinator, bans: list[str]) -> None:
        """Add the EPEX price sensors for the given households."""
        async_add_entities(
            EngieBeEpexPriceSensor(
                epex,
                ban=ban,
                device_info=runtime_data.households[ban].prices.device_info,
                description=description,
            )
            for ban in bans
            for description in _EPEX_SENSORS
        )

    runtime_data.async_add_epex_entities(_async_add_epex_sensors)

    known_tou_sensors: dict[str, _TouKnownSensors] = {}

    @callback
    def _async_reload_once_to_rename_tou_sensors() -> None:
        """Reload the entry to rename the slot sensors.

        Forgetting the known slot sensors stops later updates from scheduling a second reload.
        """
        known_tou_sensors.clear()
        hass.config_entries.async_schedule_reload(entry.entry_id)

    @callback
    def _async_add_new_tou_sensors() -> None:
        """Add slot sensors for any household/EAN/direction combination not yet known."""
        if _tou_names_outdated(runtime_data.households, known_tou_sensors):
            _async_reload_once_to_rename_tou_sensors()
            return
        new_entities = _new_tou_sensors(runtime_data.households, known_tou_sensors)
        if new_entities:
            async_add_entities(new_entities)

    @callback
    def _async_add_tou_sensors(bans: list[str]) -> None:
        """Follow the time-of-use schedules of new households and add their slot sensors."""
        for ban in bans:
            household = runtime_data.households[ban]
            if TYPE_CHECKING:
                assert household.tou is not None
            known_tou_sensors[ban] = _TouKnownSensors()
            entry.async_on_unload(
                household.tou.async_add_listener(_async_add_new_tou_sensors)
            )
        _async_add_new_tou_sensors()

    runtime_data.async_add_tou_entities(_async_add_tou_sensors)

    @callback
    def _async_add_solar_sensors(keys: list[SolarSensorKey]) -> None:
        """Add the solar surplus sensors for the given household/EAN pairs."""
        async_add_entities(
            EngieBeSolarSurplusSensor(
                runtime_data.households[key.ban].solar_surplus,
                ean=key.ean,
                device_info=runtime_data.households[key.ban].prices.device_info,
                description=description,
            )
            for key in keys
            for description in _SOLAR_SURPLUS_SENSORS
        )

    @callback
    def _async_remove_solar_sensors(keys: list[SolarSensorKey]) -> None:
        """Remove the solar surplus sensors for the given household/EAN pairs."""
        entity_registry = er.async_get(hass)
        for key in keys:
            for description in _SOLAR_SURPLUS_SENSORS:
                if entity_id := entity_registry.async_get_entity_id(
                    Platform.SENSOR,
                    DOMAIN,
                    _solar_unique_id(key.ban, key.ean, description.key),
                ):
                    entity_registry.async_remove(entity_id)

    runtime_data.async_add_solar_surplus_entities(
        entry, _async_add_solar_sensors, _async_remove_solar_sensors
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
        ean: str,
        direction: str,
        slot_code: str,
        excl_vat: bool,
        per_cubic_meter: bool,
        type_key: str,
        ean_suffix: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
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
        if ean_suffix:
            translation_key = f"{translation_key}_with_ean"
        self._attr_translation_key = translation_key
        translation_placeholders: dict[str, str] = {}
        if ean_suffix:
            translation_placeholders["ean_suffix"] = ean_suffix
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
    """Supplier time-of-use slot sensor on a business-agreement device."""

    _attr_attribution = ATTRIBUTION
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_has_entity_name = True
    _attr_options = _TOU_SLOT_CODES

    def __init__(
        self,
        coordinator: EngieBeTouCoordinator,
        *,
        device_info: DeviceInfo,
        meter_ean: str,
        direction: EngieBeTouDirection,
        ean_suffix: str,
    ) -> None:
        """Initialize the slot sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._attr_unique_id = f"{coordinator.ban}_{meter_ean}_supplier_{direction}"
        self._attr_translation_key = f"supplier_{direction}_slot"
        if ean_suffix:
            self._attr_translation_key = f"{self._attr_translation_key}_with_ean"
            self._attr_translation_placeholders = {"ean_suffix": ean_suffix}
        self._meter_ean = meter_ean
        self._direction = direction
        self._warned_codes: set[str] = set()

    @property
    @override
    def native_value(self) -> str | None:
        """Return the supplier slot code covering now, or None in a schedule gap."""
        meter = self.coordinator.data.meters.get(self._meter_ean)
        if (
            meter is None
            or meter.supplier is None
            or (direction_schedule := self._direction.schedule(meter.supplier)) is None
        ):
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


def _solar_level(forecasts: SolarSurplusForecasts) -> str | None:
    """Return today's aggregate level, or None when today is missing."""
    today = dt_util.now(BRUSSELS_TIME_ZONE).date()
    day = next((d for d in forecasts.forecasts if d.forecast_date == today), None)
    if day is None or day.level is None:
        return None
    level = day.level.lower()
    return level if level in _SOLAR_SURPLUS_LEVELS else None


def _solar_current(forecasts: SolarSurplusForecasts) -> float | None:
    """Return the surplus of the slot covering now."""
    slot = forecasts.slot_covering(dt_util.utcnow())
    return None if slot is None else slot.value


def _solar_next_hour(forecasts: SolarSurplusForecasts) -> float | None:
    """Return the surplus of the slot covering one hour from now."""
    slot = forecasts.slot_covering(dt_util.utcnow() + timedelta(hours=1))
    return None if slot is None else slot.value


def _solar_unique_id(ban: str, ean: str, key: str) -> str:
    """Return the unique ID of one solar surplus sensor."""
    return f"{ban}_{ean}_{key}"


def _solar_today_values(forecasts: SolarSurplusForecasts) -> list[float]:
    """Return today's non-missing slot values."""
    today = dt_util.now(BRUSSELS_TIME_ZONE).date()
    return [
        slot.value
        for slot in forecasts.slots_for_local_date(today, BRUSSELS_TIME_ZONE)
        if slot.value is not None
    ]


def _solar_today_total(forecasts: SolarSurplusForecasts) -> float | None:
    """Return the sum of today's slot values."""
    values = _solar_today_values(forecasts)
    return round(sum(values), 3) if values else None


def _solar_today_peak(forecasts: SolarSurplusForecasts) -> float | None:
    """Return the highest of today's slot values."""
    values = _solar_today_values(forecasts)
    return round(max(values), 3) if values else None


@dataclass(frozen=True, kw_only=True)
class EngieBeSolarSurplusSensorEntityDescription(SensorEntityDescription):
    """Description of a solar surplus sensor."""

    value_fn: Callable[[SolarSurplusForecasts], float | str | None]


_SOLAR_SURPLUS_SENSORS: tuple[EngieBeSolarSurplusSensorEntityDescription, ...] = (
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_forecast",
        translation_key="solar_surplus_forecast",
        device_class=SensorDeviceClass.ENUM,
        options=sorted(_SOLAR_SURPLUS_LEVELS),
        value_fn=_solar_level,
    ),
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_current",
        translation_key="solar_surplus_current",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=_solar_current,
    ),
    EngieBeSolarSurplusSensorEntityDescription(
        key="solar_surplus_next_hour",
        translation_key="solar_surplus_next_hour",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=_solar_next_hour,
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
        value_fn=_solar_today_peak,
    ),
)


class EngieBeSolarSurplusSensor(
    CoordinatorEntity[EngieBeSolarSurplusCoordinator], SensorEntity
):
    """Solar surplus sensor for one delivery point."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    entity_description: EngieBeSolarSurplusSensorEntityDescription

    def __init__(
        self,
        coordinator: EngieBeSolarSurplusCoordinator,
        *,
        ean: str,
        device_info: DeviceInfo,
        description: EngieBeSolarSurplusSensorEntityDescription,
    ) -> None:
        """Initialize the solar surplus sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._ean = ean
        self._attr_device_info = device_info
        self._attr_unique_id = _solar_unique_id(coordinator.ban, ean, description.key)
        if TYPE_CHECKING:
            assert description.translation_key is not None
        self._attr_translation_key = f"{description.translation_key}_with_ean"
        self._attr_translation_placeholders = {"ean_suffix": bare_ean(ean)[-4:]}

    @property
    @override
    def available(self) -> bool:
        """Return True only when this EAN's latest forecast fetch succeeded."""
        return super().available and self._ean not in self.coordinator.data.failed_eans

    @property
    @override
    def native_value(self) -> float | str | None:
        """Return the sensor value derived from this EAN's forecast."""
        forecasts = self.coordinator.data.forecasts.get(self._ean)
        if forecasts is None:
            return None
        return self.entity_description.value_fn(forecasts)
