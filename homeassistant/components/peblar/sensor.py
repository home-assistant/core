"""Support for Peblar sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, override

from peblar import PeblarScheduledCharging, PeblarUserConfiguration

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.dt import utcnow

from .const import (
    PEBLAR_CHARGE_LIMITER_TO_HOME_ASSISTANT,
    PEBLAR_CP_STATE_TO_HOME_ASSISTANT,
)
from .coordinator import (
    PeblarChargingScheduleDataUpdateCoordinator,
    PeblarConfigEntry,
    PeblarData,
    PeblarDataUpdateCoordinator,
)
from .entity import PeblarEntity
from .helpers import schedule_to_attributes

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class PeblarSensorDescription(SensorEntityDescription):
    """Describe a Peblar sensor."""

    has_fn: Callable[[PeblarUserConfiguration], bool] = lambda _: True
    value_fn: Callable[[PeblarData], datetime | int | str | None]


DESCRIPTIONS: tuple[PeblarSensorDescription, ...] = (
    PeblarSensorDescription(
        key="cp_state",
        translation_key="cp_state",
        device_class=SensorDeviceClass.ENUM,
        options=[
            state
            for state in PEBLAR_CP_STATE_TO_HOME_ASSISTANT.values()
            if state is not None
        ],
        value_fn=lambda x: PEBLAR_CP_STATE_TO_HOME_ASSISTANT[x.ev.cp_state],
    ),
    PeblarSensorDescription(
        key="charge_current_limit_source",
        translation_key="charge_current_limit_source",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=list(PEBLAR_CHARGE_LIMITER_TO_HOME_ASSISTANT.values()),
        value_fn=lambda x: PEBLAR_CHARGE_LIMITER_TO_HOME_ASSISTANT[
            x.ev.charge_current_limit_source
        ],
    ),
    PeblarSensorDescription(
        key="current_total",
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_fn=lambda x: x.meter.current_total,
    ),
    PeblarSensorDescription(
        key="current_phase_1",
        translation_key="current_phase_1",
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases >= 2,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_fn=lambda x: x.meter.current_phase_1,
    ),
    PeblarSensorDescription(
        key="current_phase_2",
        translation_key="current_phase_2",
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases >= 2,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_fn=lambda x: x.meter.current_phase_2,
    ),
    PeblarSensorDescription(
        key="current_phase_3",
        translation_key="current_phase_3",
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases == 3,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_fn=lambda x: x.meter.current_phase_3,
    ),
    PeblarSensorDescription(
        key="energy_session",
        translation_key="energy_session",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda x: x.meter.energy_session,
    ),
    PeblarSensorDescription(
        key="energy_total",
        translation_key="energy_total",
        device_class=SensorDeviceClass.ENERGY,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda x: x.meter.energy_total,
    ),
    PeblarSensorDescription(
        key="power_total",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.power_total,
    ),
    PeblarSensorDescription(
        key="power_phase_1",
        translation_key="power_phase_1",
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases >= 2,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.power_phase_1,
    ),
    PeblarSensorDescription(
        key="power_phase_2",
        translation_key="power_phase_2",
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases >= 2,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.power_phase_2,
    ),
    PeblarSensorDescription(
        key="power_phase_3",
        translation_key="power_phase_3",
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases == 3,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.power_phase_3,
    ),
    PeblarSensorDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases == 1,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.voltage_phase_1,
    ),
    PeblarSensorDescription(
        key="voltage_phase_1",
        translation_key="voltage_phase_1",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases >= 2,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.voltage_phase_1,
    ),
    PeblarSensorDescription(
        key="voltage_phase_2",
        translation_key="voltage_phase_2",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases >= 2,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.voltage_phase_2,
    ),
    PeblarSensorDescription(
        key="voltage_phase_3",
        translation_key="voltage_phase_3",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        has_fn=lambda x: x.connected_phases == 3,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda x: x.meter.voltage_phase_3,
    ),
    PeblarSensorDescription(
        key="uptime",
        translation_key="uptime",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda x: (
            utcnow().replace(microsecond=0) - timedelta(seconds=x.system.uptime)
        ),
    ),
)


SCHEDULE_DESCRIPTION = SensorEntityDescription(
    key="charging_schedule",
    translation_key="charging_schedule",
    device_class=SensorDeviceClass.TIMESTAMP,
    entity_category=EntityCategory.DIAGNOSTIC,
)


def _next_schedule_change(
    schedule: PeblarScheduledCharging, time_zone_str: str
) -> datetime | None:
    """Return the next moment a scheduled slot starts."""
    time_zone = dt_util.get_time_zone(time_zone_str) or dt_util.DEFAULT_TIME_ZONE
    now = dt_util.now(time_zone)
    by_weekday = schedule.by_weekday
    for day_offset in range(8):
        day = (now.weekday() + day_offset) % 7
        for slot in sorted(by_weekday[day], key=lambda slot: slot.start_time):
            if not 0 <= slot.start_time < 24 * 60:
                continue
            candidate = (now + timedelta(days=day_offset)).replace(
                hour=slot.start_time // 60,
                minute=slot.start_time % 60,
                second=0,
                microsecond=0,
            )
            if candidate > now:
                return candidate
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PeblarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Peblar sensors based on a config entry."""
    entities: list[SensorEntity] = [
        PeblarSensorEntity(
            entry=entry,
            coordinator=entry.runtime_data.data_coordinator,
            description=description,
        )
        for description in DESCRIPTIONS
        if description.has_fn(entry.runtime_data.user_configuration_coordinator.data)
    ]
    if entry.runtime_data.user_configuration_coordinator.data.scheduled_charging_allowed:
        entities.append(
            PeblarChargingScheduleSensorEntity(
                entry=entry,
                coordinator=entry.runtime_data.charging_schedule_coordinator,
            )
        )
    async_add_entities(entities)


class PeblarSensorEntity(PeblarEntity[PeblarDataUpdateCoordinator], SensorEntity):
    """Defines a Peblar sensor."""

    entity_description: PeblarSensorDescription

    @property
    @override
    def native_value(self) -> datetime | int | str | None:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


class PeblarChargingScheduleSensorEntity(
    PeblarEntity[PeblarChargingScheduleDataUpdateCoordinator], SensorEntity
):
    """Defines a Peblar charging schedule sensor."""

    entity_description = SCHEDULE_DESCRIPTION

    def __init__(
        self,
        *,
        entry: PeblarConfigEntry,
        coordinator: PeblarChargingScheduleDataUpdateCoordinator,
    ) -> None:
        """Initialize the charging schedule sensor."""
        super().__init__(
            entry=entry,
            coordinator=coordinator,
            description=SCHEDULE_DESCRIPTION,
        )

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the next scheduled change."""
        return _next_schedule_change(
            self.coordinator.data,
            self.coordinator.config_entry.runtime_data.user_configuration_coordinator.data.time_zone,
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the weekly charging schedule."""
        return schedule_to_attributes(self.coordinator.data)
