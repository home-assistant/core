"""Sensor platform for the A Better Routeplanner integration.

Which metrics a vehicle reports varies by make, model and connectivity, so its
sensor set cannot be known up front — it is only learned from what the vehicle
actually sends. Entities are therefore created lazily, on a metric's first
value. A vehicle that has reported before shows up as an unavailable registry
entry until a value arrives — ABRP replays each metric's last value when the
stream connects, so that does not wait on the vehicle waking.

The ``charging_state`` option strings are HA-owned rather than derived from the
library enum, so a library-side value change cannot alter a reported state.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aioabrp import ChargingState, DrivingState, Metric, MetricValue, Telemetry

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfEnergyDistance,
    UnitOfLength,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import AbrpConfigEntry, AbrpTelemetryCoordinator
from .entity import AbrpVehicleEntity

PARALLEL_UPDATES = 0


CHARGING_STATE_OPTIONS: dict[ChargingState, str] = {
    ChargingState.CHARGING_AC: "charging_ac",
    ChargingState.CHARGING_DC: "charging_dc",
    ChargingState.CHARGING_UNKNOWN: "charging_unknown",
    ChargingState.NOT_CHARGING: "not_charging",
    ChargingState.PLUGGED_IN: "plugged_in",
}

DRIVING_STATE_OPTIONS: dict[DrivingState, str] = {
    DrivingState.PARK: "park",
    DrivingState.REVERSE: "reverse",
    DrivingState.NEUTRAL: "neutral",
    DrivingState.DRIVE: "drive",
}


@dataclass(frozen=True, kw_only=True)
class AbrpTelemetrySensorEntityDescription(SensorEntityDescription):
    """SensorEntityDescription binding a sensor to its telemetry ``Metric``.

    ``key`` is HA-owned rather than derived from ``Metric.value`` so unique_ids
    survive a library-side enum change. ``value_fn``'s helper pins the metric's
    type, so pairing a metric with the wrong reader is a type error at the table
    row below.
    """

    metric: Metric
    value_fn: Callable[[Telemetry], float | str | None]


def _numeric(metric_value: MetricValue[float] | None) -> float | None:
    """Unwrap a numeric metric's reading."""
    return metric_value.value if metric_value is not None else None


def _option[T](
    options: dict[T, str], metric_value: MetricValue[T] | None
) -> str | None:
    """Map a library enum reading to this integration's option string."""
    return options.get(metric_value.value) if metric_value is not None else None


SENSORS: tuple[AbrpTelemetrySensorEntityDescription, ...] = (
    AbrpTelemetrySensorEntityDescription(
        key="soc",
        translation_key="soc",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        metric=Metric.SOC,
        value_fn=lambda t: _numeric(t.soc),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="charge_limit_ac",
        translation_key="charge_limit_ac",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        metric=Metric.CHARGE_LIMIT_AC,
        value_fn=lambda t: _numeric(t.charge_limit_ac),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="charge_limit_dc",
        translation_key="charge_limit_dc",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        metric=Metric.CHARGE_LIMIT_DC,
        value_fn=lambda t: _numeric(t.charge_limit_dc),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        metric=Metric.POWER,
        value_fn=lambda t: _numeric(t.power),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="voltage",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        metric=Metric.VOLTAGE,
        value_fn=lambda t: _numeric(t.voltage),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="current",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        metric=Metric.CURRENT,
        value_fn=lambda t: _numeric(t.current),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="hvac_power",
        translation_key="hvac_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        metric=Metric.HVAC_POWER,
        value_fn=lambda t: _numeric(t.hvac_power),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="soe",
        translation_key="soe",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        metric=Metric.SOE,
        value_fn=lambda t: _numeric(t.soe),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="odometer",
        translation_key="odometer",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.METERS,
        suggested_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_display_precision=0,
        metric=Metric.ODOMETER,
        value_fn=lambda t: _numeric(t.odometer),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="calibrated_ref_cons",
        entity_registry_enabled_default=False,
        translation_key="calibrated_ref_cons",
        device_class=SensorDeviceClass.ENERGY_DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergyDistance.WATT_HOUR_PER_KM,
        # HA defaults this device class to 0 decimals, rendering 5.71 km/kWh as "6".
        suggested_display_precision=1,
        metric=Metric.CALIBRATED_REF_CONS,
        value_fn=lambda t: _numeric(t.calibrated_ref_cons),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="battery_capacity",
        translation_key="battery_capacity",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        # No ``state_class``: capacity is a fixed spec figure that only moves on
        # an occasional recalibration, so long-term statistics would record a
        # flat series. ``TOTAL`` is not an alternative: ENERGY_STORAGE permits
        # only ``MEASUREMENT``.
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        metric=Metric.BATTERY_CAPACITY,
        value_fn=lambda t: _numeric(t.battery_capacity),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="soh",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        translation_key="soh",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        metric=Metric.SOH,
        value_fn=lambda t: _numeric(t.soh),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="range",
        translation_key="range",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.METERS,
        suggested_unit_of_measurement=UnitOfLength.KILOMETERS,
        # ``MEASUREMENT``, not ``TOTAL_INCREASING``: rises on charge, falls on drive.
        suggested_display_precision=0,
        metric=Metric.RANGE,
        value_fn=lambda t: _numeric(t.range),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="battery_temperature",
        translation_key="battery_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        metric=Metric.BATTERY_TEMPERATURE,
        value_fn=lambda t: _numeric(t.battery_temperature),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="external_temperature",
        translation_key="external_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        metric=Metric.EXTERNAL_TEMPERATURE,
        value_fn=lambda t: _numeric(t.external_temperature),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="cabin_temperature",
        translation_key="cabin_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        metric=Metric.CABIN_TEMPERATURE,
        value_fn=lambda t: _numeric(t.cabin_temperature),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="battery_temperature_min",
        translation_key="battery_temperature_min",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
        metric=Metric.BATTERY_TEMPERATURE_MIN,
        value_fn=lambda t: _numeric(t.battery_temperature_min),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="battery_temperature_max",
        translation_key="battery_temperature_max",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
        metric=Metric.BATTERY_TEMPERATURE_MAX,
        value_fn=lambda t: _numeric(t.battery_temperature_max),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="charging_state",
        translation_key="charging_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(CHARGING_STATE_OPTIONS.values()),
        metric=Metric.CHARGING_STATE,
        value_fn=lambda t: _option(CHARGING_STATE_OPTIONS, t.charging_state),
    ),
    AbrpTelemetrySensorEntityDescription(
        key="driving_state",
        translation_key="driving_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(DRIVING_STATE_OPTIONS.values()),
        metric=Metric.DRIVING_STATE,
        value_fn=lambda t: _option(DRIVING_STATE_OPTIONS, t.driving_state),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbrpConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create telemetry sensors for every vehicle in the ABRP garage."""
    runtime = entry.runtime_data
    telemetry_coordinator = runtime.telemetry_coordinator

    added: set[tuple[int, Metric]] = set()

    @callback
    def _add_new_sensors() -> None:
        """Create a sensor per ``(vehicle, metric)`` pair that now carries a value."""
        if garage := runtime.garage_coordinator.data:
            # A vehicle that left took its entities along with its device.
            current = {raw.vehicle_id for raw in garage}
            added.difference_update([key for key in added if key[0] not in current])
        entities: list[SensorEntity] = []
        for raw in runtime.garage_coordinator.data:
            vehicle_id = raw.vehicle_id
            tlm = telemetry_coordinator.data.get(vehicle_id)
            if tlm is None:
                continue
            for description in SENSORS:
                if (vehicle_id, description.metric) in added:
                    continue
                if description.value_fn(tlm) is None:
                    continue
                entities.append(
                    AbrpTelemetrySensor(
                        telemetry_coordinator, entry, vehicle_id, description
                    )
                )
                added.add((vehicle_id, description.metric))
        async_add_entities(entities)

    entry.async_on_unload(telemetry_coordinator.async_add_listener(_add_new_sensors))
    entry.async_on_unload(
        runtime.garage_coordinator.async_add_listener(_add_new_sensors)
    )
    _add_new_sensors()


class AbrpTelemetrySensor(AbrpVehicleEntity, SensorEntity):
    """One telemetry sensor per vehicle."""

    entity_description: AbrpTelemetrySensorEntityDescription

    def __init__(
        self,
        coordinator: AbrpTelemetryCoordinator,
        entry: AbrpConfigEntry,
        vehicle_id: int,
        description: AbrpTelemetrySensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, entry, vehicle_id, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> StateType:
        """Return this metric's latest reading."""
        if (tlm := self.telemetry) is None:
            return None
        return self.entity_description.value_fn(tlm)

    @property
    @override
    def available(self) -> bool:
        """Return True whenever a value is surfacing.

        Decoupled from ``CoordinatorEntity.available``: ABRP goes silent between
        vehicle wakes, which is steady state rather than a failure. A terminal
        stream auth failure is the exception — nothing will refresh the value,
        so it stops being reported rather than going stale indefinitely.
        """
        return not self.coordinator.stream_auth_failed and self.native_value is not None
