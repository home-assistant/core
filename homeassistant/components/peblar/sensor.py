"""Support for Peblar sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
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
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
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
    schedule: PeblarScheduledCharging, time_zone: tzinfo
) -> datetime | None:
    """Return the next moment a scheduled slot starts."""
    now_local = dt_util.now(time_zone)
    now_utc = now_local.astimezone(dt_util.UTC)
    by_weekday = schedule.by_weekday
    today = now_local.date()
    # Look across two weeks so a DST gap in one weekly slot still finds the
    # next valid occurrence.
    for day_offset in range(15):
        local_date = today + timedelta(days=day_offset)
        day = (now_local.weekday() + day_offset) % 7
        next_instant: datetime | None = None
        for slot in by_weekday[day]:
            if not 0 <= slot.start_time < 24 * 60:
                continue
            hour, minute = divmod(slot.start_time, 60)
            naive = datetime(
                local_date.year, local_date.month, local_date.day, hour, minute
            )
            # Resolve both folds so repeated local times across a daylight
            # saving change pick the next actual instant in UTC.
            for fold in (0, 1):
                candidate = naive.replace(tzinfo=time_zone, fold=fold).astimezone(
                    dt_util.UTC
                )
                round_trip = candidate.astimezone(time_zone)
                if (
                    round_trip.year,
                    round_trip.month,
                    round_trip.day,
                    round_trip.hour,
                    round_trip.minute,
                ) != (local_date.year, local_date.month, local_date.day, hour, minute):
                    continue
                if candidate <= now_utc:
                    continue
                if next_instant is None or candidate < next_instant:
                    next_instant = candidate
        if next_instant is not None:
            return next_instant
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
        self._unsub_next_change: CALLBACK_TYPE | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Schedule an update for the next advertised slot start."""
        await super().async_added_to_hass()
        self._schedule_next_change_update()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel the scheduled next slot update."""
        self._cancel_next_change_update()
        await super().async_will_remove_from_hass()

    @callback
    def _cancel_next_change_update(self) -> None:
        """Cancel any scheduled next slot update."""
        if self._unsub_next_change is not None:
            self._unsub_next_change()
            self._unsub_next_change = None

    @callback
    def _schedule_next_change_update(self) -> None:
        """Schedule a state write when the next slot starts."""
        self._cancel_next_change_update()
        if (next_change := self._next_change()) is None:
            return
        self._unsub_next_change = async_track_point_in_utc_time(
            self.hass, self._handle_next_change, next_change
        )

    @callback
    def _handle_next_change(self, _now: datetime) -> None:
        """Write state when the advertised slot start is reached."""
        self._unsub_next_change = None
        self.async_write_ha_state()
        self._schedule_next_change_update()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated schedule data and reschedule the next update."""
        super()._handle_coordinator_update()
        self._schedule_next_change_update()

    def _next_change(self) -> datetime | None:
        """Return the next scheduled change."""
        if (schedule := self.coordinator.data_or_none) is None:
            return None
        return _next_schedule_change(
            schedule,
            self.coordinator.config_entry.runtime_data.user_configuration_coordinator.time_zone,
        )

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the next scheduled change."""
        return self._next_change()

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the weekly charging schedule."""
        if (schedule := self.coordinator.data_or_none) is None:
            return None
        return schedule_to_attributes(schedule)
