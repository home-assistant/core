"""Sensors for the Whirlpool Appliances integration."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import override

from whirlpool.appliance import Appliance
from whirlpool.dryer import Dryer, MachineState as DryerMachineState
from whirlpool.microwave import Microwave, MicrowaveCavityState, MicrowaveCookTimerState
from whirlpool.oven import (
    Cavity as OvenCavity,
    CavityState as OvenCavityState,
    CookMode,
    KitchenTimerState,
    Oven,
)
from whirlpool.washer import MachineState as WasherMachineState, Washer

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    Platform,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util.dt import utc_from_timestamp, utcnow

from . import WhirlpoolConfigEntry
from .entity import WhirlpoolEntity, WhirlpoolOvenEntity
from .util import deprecate_entity

PARALLEL_UPDATES = 1
SCAN_INTERVAL = timedelta(minutes=5)

WASHER_TANK_FILL = {
    0: None,
    1: "empty",
    2: "25",
    3: "50",
    4: "100",
    5: "active",
}

WASHER_MACHINE_STATE = {
    WasherMachineState.Standby: "standby",
    WasherMachineState.Setting: "setting",
    WasherMachineState.DelayCountdownMode: "delay_countdown",
    WasherMachineState.DelayPause: "delay_paused",
    WasherMachineState.SmartDelay: "smart_delay",
    WasherMachineState.SmartGridPause: "smart_grid_pause",
    WasherMachineState.Pause: "pause",
    WasherMachineState.RunningMainCycle: "running_maincycle",
    WasherMachineState.RunningPostCycle: "running_postcycle",
    WasherMachineState.Exceptions: "exception",
    WasherMachineState.Complete: "complete",
    WasherMachineState.PowerFailure: "power_failure",
    WasherMachineState.ServiceDiagnostic: "service_diagnostic_mode",
    WasherMachineState.FactoryDiagnostic: "factory_diagnostic_mode",
    WasherMachineState.LifeTest: "life_test",
    WasherMachineState.CustomerFocusMode: "customer_focus_mode",
    WasherMachineState.DemoMode: "demo_mode",
    WasherMachineState.HardStopOrError: "hard_stop_or_error",
    WasherMachineState.SystemInit: "system_initialize",
}

DRYER_MACHINE_STATE = {
    DryerMachineState.Standby: "standby",
    DryerMachineState.Setting: "setting",
    DryerMachineState.DelayCountdownMode: "delay_countdown",
    DryerMachineState.DelayPause: "delay_paused",
    DryerMachineState.SmartDelay: "smart_delay",
    DryerMachineState.SmartGridPause: "smart_grid_pause",
    DryerMachineState.Pause: "pause",
    DryerMachineState.RunningMainCycle: "running_maincycle",
    DryerMachineState.RunningPostCycle: "running_postcycle",
    DryerMachineState.Exceptions: "exception",
    DryerMachineState.Complete: "complete",
    DryerMachineState.PowerFailure: "power_failure",
    DryerMachineState.ServiceDiagnostic: "service_diagnostic_mode",
    DryerMachineState.FactoryDiagnostic: "factory_diagnostic_mode",
    DryerMachineState.LifeTest: "life_test",
    DryerMachineState.CustomerFocusMode: "customer_focus_mode",
    DryerMachineState.DemoMode: "demo_mode",
    DryerMachineState.HardStopOrError: "hard_stop_or_error",
    DryerMachineState.SystemInit: "system_initialize",
    DryerMachineState.Cancelled: "cancelled",
}

STATE_CYCLE_FILLING = "cycle_filling"
STATE_CYCLE_RINSING = "cycle_rinsing"
STATE_CYCLE_SENSING = "cycle_sensing"
STATE_CYCLE_SOAKING = "cycle_soaking"
STATE_CYCLE_SPINNING = "cycle_spinning"
STATE_CYCLE_WASHING = "cycle_washing"

OVEN_CAVITY_STATE = {
    OvenCavityState.Standby: "standby",
    OvenCavityState.Preheating: "preheating",
    OvenCavityState.Cooking: "cooking",
}

OVEN_COOK_MODE = {
    CookMode.Standby: "standby",
    CookMode.Bake: "bake",
    CookMode.ConvectBake: "convection_bake",
    CookMode.Broil: "broil",
    CookMode.ConvectBroil: "convection_broil",
    CookMode.ConvectRoast: "convection_roast",
    CookMode.KeepWarm: "keep_warm",
    CookMode.AirFry: "air_fry",
}

MICROWAVE_CAVITY_STATE = {
    MicrowaveCavityState.Idle: "idle",
    MicrowaveCavityState.DelayedStart: "delayed_start",
    MicrowaveCavityState.Preheating: "preheating",
    MicrowaveCavityState.PreheatReached: "preheat_reached",
    MicrowaveCavityState.Cooking: "cooking",
    MicrowaveCavityState.Paused: "paused",
    MicrowaveCavityState.Completed: "completed",
    MicrowaveCavityState.TurningOff: "turning_off",
}

MICROWAVE_COOK_TIMER_STATE = {
    MicrowaveCookTimerState.Idle: "idle",
    MicrowaveCookTimerState.Running: "running",
    MicrowaveCookTimerState.Paused: "paused",
    MicrowaveCookTimerState.Completed: "completed",
}

MICROWAVE_KITCHEN_TIMER_STATE = {
    KitchenTimerState.Standby: "standby",
    KitchenTimerState.Running: "running",
    KitchenTimerState.Completed: "completed",
}


def washer_state(washer: Washer) -> str | None:
    """Determine correct states for a washer."""

    if (machine_state := washer.get_machine_state()) is None:
        return None

    if machine_state is WasherMachineState.RunningMainCycle:
        if washer.get_cycle_status_filling():
            return STATE_CYCLE_FILLING
        if washer.get_cycle_status_rinsing():
            return STATE_CYCLE_RINSING
        if washer.get_cycle_status_sensing():
            return STATE_CYCLE_SENSING
        if washer.get_cycle_status_soaking():
            return STATE_CYCLE_SOAKING
        if washer.get_cycle_status_spinning():
            return STATE_CYCLE_SPINNING
        if washer.get_cycle_status_washing():
            return STATE_CYCLE_WASHING

    return WASHER_MACHINE_STATE.get(machine_state)


def dryer_state(dryer: Dryer) -> str | None:
    """Determine correct states for a dryer."""

    if (machine_state := dryer.get_machine_state()) is None:
        return None

    if machine_state is DryerMachineState.RunningMainCycle:
        if dryer.get_cycle_status_sensing():
            return STATE_CYCLE_SENSING

    return DRYER_MACHINE_STATE.get(machine_state)


@dataclass(frozen=True, kw_only=True)
class WhirlpoolSensorEntityDescription[_ApplianceT: Washer | Dryer | Microwave](
    SensorEntityDescription
):
    """Describes a Whirlpool sensor entity."""

    value_fn: Callable[[_ApplianceT], StateType]


WASHER_STATE_OPTIONS = [
    *WASHER_MACHINE_STATE.values(),
    STATE_CYCLE_FILLING,
    STATE_CYCLE_RINSING,
    STATE_CYCLE_SENSING,
    STATE_CYCLE_SOAKING,
    STATE_CYCLE_SPINNING,
    STATE_CYCLE_WASHING,
]

DRYER_STATE_OPTIONS = [
    *DRYER_MACHINE_STATE.values(),
    STATE_CYCLE_SENSING,
]

WASHER_SENSORS: tuple[WhirlpoolSensorEntityDescription[Washer], ...] = (
    WhirlpoolSensorEntityDescription(
        key="state",
        translation_key="washer_state",
        device_class=SensorDeviceClass.ENUM,
        options=WASHER_STATE_OPTIONS,
        value_fn=washer_state,
    ),
    WhirlpoolSensorEntityDescription(
        key="DispenseLevel",
        translation_key="whirlpool_tank",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.ENUM,
        options=[value for value in WASHER_TANK_FILL.values() if value],
        value_fn=lambda washer: (
            WASHER_TANK_FILL.get(level)
            if (level := washer.get_dispense_1_level()) is not None
            else None
        ),
    ),
)

DRYER_SENSORS: tuple[WhirlpoolSensorEntityDescription[Dryer], ...] = (
    WhirlpoolSensorEntityDescription(
        key="state",
        translation_key="dryer_state",
        device_class=SensorDeviceClass.ENUM,
        options=DRYER_STATE_OPTIONS,
        value_fn=dryer_state,
    ),
)

WASHER_DRYER_TIME_SENSORS: tuple[SensorEntityDescription] = (
    SensorEntityDescription(
        key="timeremaining",
        translation_key="end_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:progress-clock",
    ),
)


def _microwave_kitchen_timer_state(microwave: Microwave) -> str | None:
    """Return the kitchen timer state, if the microwave reports one."""
    if (state := microwave.get_kitchen_timer().get_state()) is None:
        return None
    return MICROWAVE_KITCHEN_TIMER_STATE.get(state)


MICROWAVE_SENSORS: tuple[WhirlpoolSensorEntityDescription[Microwave], ...] = (
    WhirlpoolSensorEntityDescription(
        key="state",
        translation_key="microwave_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(MICROWAVE_CAVITY_STATE.values()),
        value_fn=lambda microwave: (
            MICROWAVE_CAVITY_STATE.get(state)
            if (state := microwave.get_cavity_state()) is not None
            else None
        ),
    ),
    WhirlpoolSensorEntityDescription(
        key="cook_timer_state",
        translation_key="microwave_cook_timer_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(MICROWAVE_COOK_TIMER_STATE.values()),
        value_fn=lambda microwave: (
            MICROWAVE_COOK_TIMER_STATE.get(state)
            if (state := microwave.get_cook_timer_state()) is not None
            else None
        ),
    ),
    WhirlpoolSensorEntityDescription(
        key="cook_time_remaining",
        translation_key="microwave_cook_time_remaining",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=lambda microwave: microwave.get_cook_time_remaining(),
    ),
    WhirlpoolSensorEntityDescription(
        key="cook_time_elapsed",
        translation_key="microwave_cook_time_elapsed",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=lambda microwave: microwave.get_cook_time_elapsed(),
    ),
    WhirlpoolSensorEntityDescription(
        key="cook_timer_total",
        translation_key="microwave_cook_timer_total",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=lambda microwave: microwave.get_cook_timer_total_seconds(),
    ),
    WhirlpoolSensorEntityDescription(
        key="delay_time_remaining",
        translation_key="microwave_delay_time_remaining",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=lambda microwave: microwave.get_delay_time_remaining(),
    ),
    WhirlpoolSensorEntityDescription(
        key="cycle_count",
        translation_key="microwave_cycle_count",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda microwave: microwave.get_cycle_count(),
    ),
)

MICROWAVE_KITCHEN_TIMER_SENSORS: tuple[
    WhirlpoolSensorEntityDescription[Microwave], ...
] = (
    WhirlpoolSensorEntityDescription(
        key="kitchen_timer_state",
        translation_key="microwave_kitchen_timer_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(MICROWAVE_KITCHEN_TIMER_STATE.values()),
        value_fn=_microwave_kitchen_timer_state,
    ),
    WhirlpoolSensorEntityDescription(
        key="kitchen_timer_remaining",
        translation_key="microwave_kitchen_timer_remaining",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=lambda microwave: microwave.get_kitchen_timer().get_remaining_time(),
    ),
)

MICROWAVE_POWER_WATTS_SENSOR = WhirlpoolSensorEntityDescription[Microwave](
    key="cook_power_watts",
    translation_key="microwave_cook_power_watts",
    device_class=SensorDeviceClass.POWER,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfPower.WATT,
    value_fn=lambda microwave: microwave.get_cook_power_watts(),
)

MICROWAVE_POWER_LEVEL_SENSOR = WhirlpoolSensorEntityDescription[Microwave](
    key="cook_power_level",
    translation_key="microwave_cook_power_level",
    native_unit_of_measurement="%",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda microwave: microwave.get_mwo_power_level(),
)


@dataclass(frozen=True, kw_only=True)
class WhirlpoolOvenCavitySensorEntityDescription(SensorEntityDescription):
    """Describes a Whirlpool oven cavity sensor entity."""

    value_fn: Callable[[Oven, OvenCavity], str | int | float | None]


OVEN_CAVITY_SENSORS: tuple[WhirlpoolOvenCavitySensorEntityDescription, ...] = (
    WhirlpoolOvenCavitySensorEntityDescription(
        key="oven_state",
        translation_key="oven_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(OVEN_CAVITY_STATE.values()),
        value_fn=lambda oven, cavity: (
            OVEN_CAVITY_STATE.get(state)
            if (state := oven.get_cavity_state(cavity)) is not None
            else None
        ),
    ),
    WhirlpoolOvenCavitySensorEntityDescription(
        key="oven_cook_mode",
        translation_key="oven_cook_mode",
        device_class=SensorDeviceClass.ENUM,
        options=list(OVEN_COOK_MODE.values()),
        value_fn=lambda oven, cavity: (
            OVEN_COOK_MODE.get(cook_mode)
            if (cook_mode := oven.get_cook_mode(cavity)) is not None
            else None
        ),
    ),
    WhirlpoolOvenCavitySensorEntityDescription(
        key="oven_current_temperature",
        translation_key="oven_current_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda oven, cavity: oven.get_temp(cavity),
    ),
    WhirlpoolOvenCavitySensorEntityDescription(
        key="oven_target_temperature",
        translation_key="oven_target_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda oven, cavity: oven.get_target_temp(cavity),
    ),
)

# Sensors replaced by more capable entities (select and number respectively).
DEPRECATED_OVEN_SENSOR_KEYS = ("oven_cook_mode", "oven_target_temperature")


def _build_oven_cavity_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    oven: Oven,
    cavity: OvenCavity,
) -> list[SensorEntity]:
    """Build the sensors for a single oven cavity, handling deprecations."""
    suffix = WhirlpoolOvenEntity.unique_id_cavity_suffix(cavity)
    sensors: list[SensorEntity] = []
    for description in OVEN_CAVITY_SENSORS:
        # The oven cook mode and target temperature sensors have been replaced
        # by select and number entities respectively.
        if description.key in DEPRECATED_OVEN_SENSOR_KEYS and not deprecate_entity(
            hass,
            entity_registry,
            platform_domain=Platform.SENSOR,
            entity_unique_id=f"{oven.said}-{description.key}{suffix}",
            issue_id=f"deprecated_{description.key}_{oven.said}{suffix}",
            translation_key=f"deprecated_{description.key}",
        ):
            continue
        sensors.append(WhirlpoolOvenCavitySensor(oven, cavity, description))
    return sensors


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Config flow entry for Whirlpool sensors."""
    appliances_manager = config_entry.runtime_data

    washer_sensors = [
        WhirlpoolSensor(washer, description)
        for washer in appliances_manager.washers
        for description in WASHER_SENSORS
    ]

    washer_time_sensors = [
        WasherTimeSensor(washer, description)
        for washer in appliances_manager.washers
        for description in WASHER_DRYER_TIME_SENSORS
    ]

    dryer_sensors = [
        WhirlpoolSensor(dryer, description)
        for dryer in appliances_manager.dryers
        for description in DRYER_SENSORS
    ]

    dryer_time_sensors = [
        DryerTimeSensor(dryer, description)
        for dryer in appliances_manager.dryers
        for description in WASHER_DRYER_TIME_SENSORS
    ]

    entity_registry = er.async_get(hass)
    oven_cavity_sensors = [
        sensor
        for oven in appliances_manager.ovens
        for cavity in (OvenCavity.Upper, OvenCavity.Lower)
        if oven.get_oven_cavity_exists(cavity)
        for sensor in _build_oven_cavity_sensors(hass, entity_registry, oven, cavity)
    ]

    microwave_sensors: list[SensorEntity] = [
        WhirlpoolSensor(microwave, description)
        for microwave in appliances_manager.microwaves
        for description in MICROWAVE_SENSORS
    ]
    for microwave in appliances_manager.microwaves:
        microwave_sensors.append(WhirlpoolMicrowaveTemperatureSensor(microwave))
        if microwave.get_kitchen_timer().get_state() is not None:
            microwave_sensors.extend(
                WhirlpoolSensor(microwave, description)
                for description in MICROWAVE_KITCHEN_TIMER_SENSORS
            )
        if microwave.get_cook_power_watts() is not None:
            microwave_sensors.append(
                WhirlpoolSensor(microwave, MICROWAVE_POWER_WATTS_SENSOR)
            )
        elif microwave.get_mwo_power_level() is not None:
            microwave_sensors.append(
                WhirlpoolSensor(microwave, MICROWAVE_POWER_LEVEL_SENSOR)
            )

    microwave_time_sensors = [
        MicrowaveTimeSensor(microwave, description)
        for microwave in appliances_manager.microwaves
        for description in WASHER_DRYER_TIME_SENSORS
    ]

    async_add_entities(
        [
            *washer_sensors,
            *washer_time_sensors,
            *dryer_sensors,
            *dryer_time_sensors,
            *oven_cavity_sensors,
            *microwave_sensors,
            *microwave_time_sensors,
        ]
    )


class WhirlpoolMicrowaveTemperatureSensor(WhirlpoolEntity, SensorEntity):
    """Cavity temperature sensor for a microwave."""

    _appliance: Microwave
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "microwave_current_temperature"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave temperature sensor."""
        super().__init__(appliance, unique_id_suffix="-current_temperature")

    @property
    @override
    def native_value(self) -> float | None:
        """Return the cavity temperature."""
        return self._appliance.get_display_temperature()

    @property
    @override
    def native_unit_of_measurement(self) -> str:
        """Return the unit reported by the microwave."""
        if self._appliance.get_display_temperature_unit() == "F":
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS


class WhirlpoolSensor[_ApplianceT: Washer | Dryer | Microwave](
    WhirlpoolEntity, SensorEntity
):
    """A class for the Whirlpool sensors."""

    _appliance: _ApplianceT

    def __init__(
        self,
        appliance: _ApplianceT,
        description: WhirlpoolSensorEntityDescription[_ApplianceT],
    ) -> None:
        """Initialize the washer sensor."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description: WhirlpoolSensorEntityDescription[_ApplianceT] = (
            description
        )

    @property
    @override
    def native_value(self) -> StateType | str:
        """Return native value of sensor."""
        return self.entity_description.value_fn(self._appliance)


class WhirlpoolTimeSensorBase(WhirlpoolEntity, RestoreSensor, ABC):
    """Abstract base class for Whirlpool end-time timestamp sensors."""

    _attr_should_poll = True

    def __init__(self, appliance: Appliance, unique_id_suffix: str) -> None:
        """Initialize the time sensor."""
        super().__init__(appliance, unique_id_suffix=unique_id_suffix)

        self._running: bool | None = None
        self._value: datetime | None = None

    @abstractmethod
    def _is_finished(self) -> bool:
        """Return true if the timer/cycle is in a finished state."""

    @abstractmethod
    def _is_running(self) -> bool:
        """Return true if the timer/cycle is in a running state."""

    @abstractmethod
    def _get_seconds_remaining(self) -> int | None:
        """Return the number of seconds remaining."""

    @override
    async def async_added_to_hass(self) -> None:
        """Register attribute updates callback."""
        if restored_data := await self.async_get_last_sensor_data():
            if isinstance(restored_data.native_value, datetime):
                self._value = restored_data.native_value
        await super().async_added_to_hass()

    async def async_update(self) -> None:
        """Update status of Whirlpool."""
        await self._appliance.fetch_data()

    @property
    @override
    def native_value(self) -> datetime | None:
        """Calculate the time stamp for completion."""
        now = utcnow()

        if self._is_finished() and self._running:
            self._running = False
            self._value = now

        if self._is_running():
            self._running = True
            if (seconds_remaining := self._get_seconds_remaining()) is None:
                return self._value
            new_timestamp = now + timedelta(seconds=seconds_remaining)
            if self._value is None or (
                isinstance(self._value, datetime)
                and abs(new_timestamp - self._value) > timedelta(seconds=60)
            ):
                self._value = new_timestamp
        return self._value


class WasherTimeSensor(WhirlpoolTimeSensorBase):
    """A timestamp class for Whirlpool washers."""

    _appliance: Washer

    def __init__(self, appliance: Washer, description: SensorEntityDescription) -> None:
        """Initialize the washer sensor."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description = description

    @override
    def _is_finished(self) -> bool:
        return self._appliance.get_machine_state() in {
            WasherMachineState.Complete,
            WasherMachineState.Standby,
        }

    @override
    def _is_running(self) -> bool:
        return (
            self._appliance.get_machine_state() is WasherMachineState.RunningMainCycle
        )

    @override
    def _get_seconds_remaining(self) -> int | None:
        return self._appliance.get_time_remaining()


class DryerTimeSensor(WhirlpoolTimeSensorBase):
    """A timestamp class for Whirlpool dryers."""

    _appliance: Dryer

    def __init__(self, appliance: Dryer, description: SensorEntityDescription) -> None:
        """Initialize the dryer sensor."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description = description

    @override
    def _is_finished(self) -> bool:
        return self._appliance.get_machine_state() in {
            DryerMachineState.Complete,
            DryerMachineState.Standby,
        }

    @override
    def _is_running(self) -> bool:
        return self._appliance.get_machine_state() is DryerMachineState.RunningMainCycle

    @override
    def _get_seconds_remaining(self) -> int | None:
        return self._appliance.get_time_remaining()


class MicrowaveTimeSensor(WhirlpoolTimeSensorBase):
    """A timestamp class for Whirlpool microwaves."""

    _appliance: Microwave

    def __init__(
        self, appliance: Microwave, description: SensorEntityDescription
    ) -> None:
        """Initialize the microwave end time sensor."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description = description
        self._last_remaining: int | None = None
        self._was_paused = False

    @override
    def _is_finished(self) -> bool:
        return self._appliance.get_cook_timer_state() in {
            MicrowaveCookTimerState.Completed,
            MicrowaveCookTimerState.Idle,
        }

    @override
    def _is_running(self) -> bool:
        return self._appliance.get_cook_timer_state() is MicrowaveCookTimerState.Running

    @override
    def _get_seconds_remaining(self) -> int | None:
        return self._appliance.get_cook_time_remaining()

    @property
    @override
    def native_value(self) -> datetime | None:
        """Calculate the microwave completion timestamp."""
        now = utcnow()
        timer_state = self._appliance.get_cook_timer_state()

        if self._is_finished() and self._running:
            self._running = False
            self._was_paused = False
            self._last_remaining = None
            self._value = now

        if timer_state is MicrowaveCookTimerState.Paused:
            self._was_paused = True
            return self._value

        if self._is_running():
            started = not self._running or self._was_paused
            self._running = True
            self._was_paused = False

            # AWS IoT reports an absolute completion time. HTTP reports
            # remaining seconds, which must stay anchored to the last timer
            # sample so unrelated attribute updates cannot shift the end time.
            if (
                complete := self._appliance.get_cook_timer_time_complete()
            ) is not None and complete > 0:
                self._value = utc_from_timestamp(complete)
                return self._value

            if (seconds_remaining := self._get_seconds_remaining()) is None:
                return self._value
            if (
                started
                or self._value is None
                or seconds_remaining != self._last_remaining
            ):
                self._value = now + timedelta(seconds=seconds_remaining)
            self._last_remaining = seconds_remaining
        return self._value


class WhirlpoolOvenCavitySensor(WhirlpoolOvenEntity, SensorEntity):
    """A class for Whirlpool oven cavity sensors."""

    def __init__(
        self,
        oven: Oven,
        cavity: OvenCavity,
        description: WhirlpoolOvenCavitySensorEntityDescription,
    ) -> None:
        """Initialize the oven cavity sensor."""
        super().__init__(
            oven, cavity, description.translation_key, f"-{description.key}"
        )
        self.entity_description: WhirlpoolOvenCavitySensorEntityDescription = (
            description
        )

    @property
    @override
    def native_value(self) -> StateType:
        """Return native value of sensor."""
        return self.entity_description.value_fn(self._appliance, self.cavity)
