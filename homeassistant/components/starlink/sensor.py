"""Contains sensors exposed by the Starlink integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, override

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfEnergy,
    UnitOfInformation,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util.dt import now

from .coordinator import StarlinkConfigEntry, StarlinkData
from .entity import StarlinkEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: StarlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up all sensors for this entry."""
    async_add_entities(
        description.entity_class(config_entry.runtime_data, description)
        for description in SENSORS
    )


@dataclass(frozen=True, kw_only=True)
class StarlinkSensorEntityDescription(SensorEntityDescription):
    """Describes a Starlink sensor entity."""

    value_fn: Callable[[StarlinkData], datetime | StateType]
    entity_class: Callable


class StarlinkSensorEntity(StarlinkEntity, SensorEntity):
    """A SensorEntity for Starlink devices. Handles creating unique IDs."""

    entity_description: StarlinkSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Calculate the sensor value from the entity description."""
        return self.entity_description.value_fn(self.coordinator.data)


class StarlinkAccumulationSensor(StarlinkSensorEntity, RestoreSensor):
    """A StarlinkAccumulationSensor for Starlink devices."""

    _attr_native_value: int | float = 0

    @property
    @override
    def native_value(self) -> int | float:
        """Return the accumulated value."""
        return self._attr_native_value

    def _add_latest_usage(self) -> None:
        """Add the usage from the latest poll to the accumulated value."""
        new_value = self.entity_description.value_fn(self.coordinator.data)
        if TYPE_CHECKING:
            assert isinstance(new_value, (int, float))
        self._attr_native_value += new_value

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        # After a failed poll, the coordinator still holds the previous usage
        if self.coordinator.last_update_success:
            self._add_latest_usage()
        super()._handle_coordinator_update()

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        if (
            last_sensor_data := await self.async_get_last_sensor_data()
        ) is not None and (
            last_native_value := last_sensor_data.native_value
        ) is not None:
            if TYPE_CHECKING:
                assert isinstance(last_native_value, (int, float))
            self._attr_native_value = last_native_value
        self._add_latest_usage()


def signal_quality_to_percentage(data: StarlinkData) -> float | None:
    """Convert the 0-1 signal quality reported by the dish to a percentage."""
    signal_quality: float | None = data.status["signal_quality"]
    if signal_quality is None:
        return None
    return signal_quality * 100


def fraction_obstructed_to_percentage(data: StarlinkData) -> float | None:
    """Convert the 0-1 obstructed fraction reported by the dish to a percentage."""
    fraction_obstructed: float | None = data.status["fraction_obstructed"]
    if fraction_obstructed is None:
        return None
    return fraction_obstructed * 100


CONNECTION_STATES = [
    "actuator_activity",
    "booting",
    "cable_test",
    "connected",
    "inhibit_rf",
    "no_downlink",
    "no_pings",
    "no_sats",
    "obstructed",
    "searching",
    "sky_search",
    "sleeping",
    "stowed",
    "thermal_shutdown",
]


def connection_state(data: StarlinkData) -> str | None:
    """Return the connection state, or None if the dish reports an unknown one."""
    state = data.status["state"].lower()
    return state if state in CONNECTION_STATES else None


SENSORS: tuple[StarlinkSensorEntityDescription, ...] = (
    StarlinkSensorEntityDescription(
        key="ping",
        translation_key="ping",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        suggested_display_precision=0,
        value_fn=lambda data: data.status["pop_ping_latency_ms"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="azimuth",
        translation_key="azimuth",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=DEGREE,
        entity_registry_enabled_default=False,
        suggested_display_precision=0,
        value_fn=lambda data: data.status["direction_azimuth"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="elevation",
        translation_key="elevation",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=DEGREE,
        entity_registry_enabled_default=False,
        suggested_display_precision=0,
        value_fn=lambda data: data.status["direction_elevation"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="uplink_throughput",
        translation_key="uplink_throughput",
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BITS_PER_SECOND,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.status["uplink_throughput_bps"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="downlink_throughput",
        translation_key="downlink_throughput",
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BITS_PER_SECOND,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.status["downlink_throughput_bps"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="last_boot_time",
        translation_key="last_restart",
        device_class=SensorDeviceClass.UPTIME,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: now() - timedelta(seconds=data.status["uptime"]),
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="ping_drop_rate",
        translation_key="ping_drop_rate",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.status["pop_ping_drop_rate"] * 100,
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="signal_quality",
        translation_key="signal_quality",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        entity_registry_enabled_default=False,
        suggested_display_precision=0,
        value_fn=signal_quality_to_percentage,
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="obstruction",
        translation_key="obstruction",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        value_fn=fraction_obstructed_to_percentage,
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="obstruction_duration",
        translation_key="obstruction_duration",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        entity_registry_enabled_default=False,
        suggested_display_precision=1,
        value_fn=lambda data: data.status["obstruction_duration"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="obstruction_interval",
        translation_key="obstruction_interval",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        entity_registry_enabled_default=False,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda data: data.status["obstruction_interval"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="connection_state",
        translation_key="connection_state",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=CONNECTION_STATES,
        value_fn=connection_state,
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="gps_satellites",
        translation_key="gps_satellites",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.status["gps_sats"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
        value_fn=lambda data: data.consumption["latest_power"],
        entity_class=StarlinkSensorEntity,
    ),
    StarlinkSensorEntityDescription(
        key="energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value_fn=lambda data: data.consumption["total_energy"],
        entity_class=StarlinkAccumulationSensor,
    ),
    StarlinkSensorEntityDescription(
        key="download",
        translation_key="download",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        value_fn=lambda data: data.usage["download_usage"],
        entity_class=StarlinkAccumulationSensor,
    ),
    StarlinkSensorEntityDescription(
        key="upload",
        translation_key="upload",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        value_fn=lambda data: data.usage["upload_usage"],
        entity_class=StarlinkAccumulationSensor,
    ),
)
