"""Sensor platform for the ENGIE Belgium integration."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from itertools import product
from typing import TYPE_CHECKING, NamedTuple, override

from aioengiebelgium import EpexGranularity, EpexSlot, Peak, TouSlotCode, bare_ean

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, BRUSSELS_TIME_ZONE, LOGGER, EngieBeTouDirection
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBePeaksCoordinator,
    EngieBePeaksData,
    EngieBePricesCoordinator,
    EngieBePricesData,
    EngieBeTouCoordinator,
    epex_slot_covering,
    epex_slots_cover_day,
    epex_slots_for_day,
    normalize_slot_code,
)

if TYPE_CHECKING:
    from . import EngieBeConfigEntry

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
_ENERGY_TYPE_KEYS = {"ELECTRICITY": "electricity", "GAS": "gas"}
_FALLBACK_TYPE_KEY = "energy"


class _PriceSensorKey(NamedTuple):
    """Identify one price sensor within a household."""

    ean: str
    direction: EngieBeTouDirection
    slot_code: str
    per_cubic_meter: bool
    excl_vat: bool


class _TouSensorKey(NamedTuple):
    """Identify one ToU slot sensor within a household."""

    ean: str
    direction: EngieBeTouDirection


def _clear_ean_sensors(
    known_price_sensors: dict[str, set[_PriceSensorKey]],
    known_tou_sensors: dict[str, set[_TouSensorKey]],
    ean: str,
) -> None:
    """Clear the known sensors of an EAN so they get recreated."""
    for price_sensors in known_price_sensors.values():
        price_sensors.difference_update(
            [key for key in price_sensors if key.ean == ean]
        )
    for tou_sensors in known_tou_sensors.values():
        tou_sensors.difference_update([key for key in tou_sensors if key.ean == ean])


@callback
def _recreate_ean_sensors(
    known_price_sensors: dict[str, set[_PriceSensorKey]],
    known_tou_sensors: dict[str, set[_TouSensorKey]],
    add_price_sensors: Callable[[], None],
    add_tou_sensors: Callable[[], None],
    ean: str,
) -> None:
    """Recreate the sensors of an EAN whose child device was recreated."""
    _clear_ean_sensors(known_price_sensors, known_tou_sensors, ean)
    add_price_sensors()
    add_tou_sensors()


@callback
def _clear_removed_ean_sensors(
    known_price_sensors: dict[str, set[_PriceSensorKey]],
    known_tou_sensors: dict[str, set[_TouSensorKey]],
    ean: str,
) -> None:
    """Clear the known sensors of an EAN whose child device was removed."""
    _clear_ean_sensors(known_price_sensors, known_tou_sensors, ean)


def _energy_type_key(ean: str, ean_energy_types: Mapping[str, str | None]) -> str:
    """Resolve the translation-key type dimension for an EAN."""
    energy_type = (ean_energy_types.get(bare_ean(ean)) or "").upper()
    return _ENERGY_TYPE_KEYS.get(energy_type, _FALLBACK_TYPE_KEY)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    runtime_data = entry.runtime_data
    known_price_sensors: dict[str, set[_PriceSensorKey]] = {}
    known_tou_sensors: dict[str, set[_TouSensorKey]] = {}

    @callback
    def _async_add_new_entities() -> None:
        """Add price sensors for any household/EAN/slot combination not yet known."""
        new_entities: list[EngieBePriceSensor] = []
        for ban, household in runtime_data.households.items():
            prices_data: EngieBePricesData | None = household.prices.data
            if prices_data is None:
                continue
            household_sensors = known_price_sensors[ban]
            for ean, direction, slot_code in prices_data.slots:
                type_key = _energy_type_key(ean, household.prices.ean_energy_types)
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
                            device_info=household.ean_device_info(ean),
                            ean=ean,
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
                device_info=runtime_data.households[ban].ban_device_info,
                description=description,
            )
            for ban in bans
            for description in _CAPACITY_TARIFF_SENSORS
        )

    household_listener = runtime_data.async_add_household_entities(
        _async_add_household_sensors
    )
    entry.async_on_unload(
        lambda: runtime_data.households_changed_listeners.remove(household_listener)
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

    epex_listener = runtime_data.async_add_epex_entities(_async_add_epex_sensors)
    entry.async_on_unload(
        lambda: runtime_data.households_changed_listeners.remove(epex_listener)
    )

    @callback
    def _async_add_new_tou_sensors() -> None:
        """Add slot sensors for any household/EAN/direction combination not yet known."""
        new_entities: list[EngieBeTouSlotSensor] = []
        for ban, household in runtime_data.households.items():
            tou = household.tou
            if tou is None or tou.data is None:
                continue
            household_sensors = known_tou_sensors[ban]
            for ean, meter in tou.data.meters.items():
                if (supplier := meter.supplier) is None:
                    continue
                for direction in EngieBeTouDirection:
                    slots = direction.schedule(supplier)
                    if slots is None or not slots.has_multiple_slot_codes():
                        continue
                    key = _TouSensorKey(ean, direction)
                    if key in household_sensors:
                        continue
                    household_sensors.add(key)
                    new_entities.append(
                        EngieBeTouSlotSensor(
                            tou,
                            device_info=household.ean_device_info(ean),
                            meter_ean=ean,
                            direction=direction,
                        )
                    )
        if new_entities:
            async_add_entities(new_entities)

    @callback
    def _async_add_tou_sensors(bans: list[str]) -> None:
        """Follow the time-of-use schedules of new households and add their slot sensors."""
        for ban in bans:
            household = runtime_data.households[ban]
            if TYPE_CHECKING:
                assert household.tou is not None
            known_tou_sensors[ban] = set()
            entry.async_on_unload(
                household.tou.async_add_listener(_async_add_new_tou_sensors)
            )
        _async_add_new_tou_sensors()

    tou_listener = runtime_data.async_add_tou_entities(_async_add_tou_sensors)
    entry.async_on_unload(
        lambda: runtime_data.households_changed_listeners.remove(tou_listener)
    )
    ean_device_listener = partial(
        _recreate_ean_sensors,
        known_price_sensors,
        known_tou_sensors,
        _async_add_new_entities,
        _async_add_new_tou_sensors,
    )
    runtime_data.ean_device_changed_listeners.append(ean_device_listener)
    entry.async_on_unload(
        lambda: runtime_data.ean_device_changed_listeners.remove(ean_device_listener)
    )
    ean_removal_listener = partial(
        _clear_removed_ean_sensors,
        known_price_sensors,
        known_tou_sensors,
    )
    runtime_data.ean_device_removed_listeners.append(ean_removal_listener)
    entry.async_on_unload(
        lambda: runtime_data.ean_device_removed_listeners.remove(ean_removal_listener)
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
    """Supplier time-of-use slot sensor on an EAN child device."""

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
        direction: EngieBeTouDirection,
    ) -> None:
        """Initialize the slot sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._attr_unique_id = f"{coordinator.ban}_{meter_ean}_supplier_{direction}"
        self._attr_translation_key = f"supplier_{direction}_slot"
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
