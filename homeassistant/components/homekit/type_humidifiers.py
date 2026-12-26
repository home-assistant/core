"""Class to hold all thermostat accessories."""

import logging
import math
from typing import TYPE_CHECKING, Any, NamedTuple, override

from pyhap.characteristic import Characteristic
from pyhap.const import CATEGORY_HUMIDIFIER
from pyhap.util import callback as pyhap_callback

from homeassistant.components.humidifier import (
    DEFAULT_MAX_HUMIDITY,
    DEFAULT_MIN_HUMIDITY,
    DOMAIN as HUMIDIFIER_DOMAIN,
    HumidifierAction,
    HumidifierDeviceClass,
    HumidifierEntityCapabilityAttribute,
    HumidifierEntityStateAttribute,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.components.input_number import (
    ATTR_VALUE as INPUT_NUMBER_ATTR_VALUE,
    CONF_MAX as INPUT_NUMBER_CONF_MAX,
    CONF_MIN as INPUT_NUMBER_CONF_MIN,
    CONF_STEP as INPUT_NUMBER_CONF_STEP,
    SERVICE_SET_VALUE as INPUT_NUMBER_SERVICE_SET_VALUE,
)
from homeassistant.const import (
    PERCENTAGE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HassJobType,
    State,
    callback,
    split_entity_id,
)
from homeassistant.helpers.event import async_track_state_change_event

from .accessories import TYPES, HomeAccessory
from .const import (
    CHAR_ACTIVE,
    CHAR_CURRENT_HUMIDIFIER_DEHUMIDIFIER,
    CHAR_CURRENT_HUMIDITY,
    CHAR_DEHUMIDIFIER_THRESHOLD_HUMIDITY,
    CHAR_HUMIDIFIER_THRESHOLD_HUMIDITY,
    CHAR_LOCK_PHYSICAL_CONTROLS,
    CHAR_ROTATION_SPEED,
    CHAR_SWING_MODE,
    CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER,
    CHAR_WATER_LEVEL,
    CONF_LINKED_CHILD_LOCK_SWITCH,
    CONF_LINKED_FAN_SPEED_NUMBER,
    CONF_LINKED_HUMIDITY_SENSOR,
    CONF_LINKED_SWING_MODE_SWITCH,
    CONF_LINKED_WATER_LEVEL_SENSOR,
    IGNORED_STATES,
    PROP_MAX_VALUE,
    PROP_MIN_STEP,
    PROP_MIN_VALUE,
    SERV_HUMIDIFIER_DEHUMIDIFIER,
)
from .util import convert_to_float

_LOGGER = logging.getLogger(__name__)

HC_HUMIDIFIER = 1
HC_DEHUMIDIFIER = 2

HC_HASS_TO_HOMEKIT_DEVICE_CLASS = {
    HumidifierDeviceClass.HUMIDIFIER: HC_HUMIDIFIER,
    HumidifierDeviceClass.DEHUMIDIFIER: HC_DEHUMIDIFIER,
}

HC_HASS_TO_HOMEKIT_DEVICE_CLASS_NAME = {
    HumidifierDeviceClass.HUMIDIFIER: "Humidifier",
    HumidifierDeviceClass.DEHUMIDIFIER: "Dehumidifier",
}

HC_DEVICE_CLASS_TO_TARGET_CHAR = {
    HC_HUMIDIFIER: CHAR_HUMIDIFIER_THRESHOLD_HUMIDITY,
    HC_DEHUMIDIFIER: CHAR_DEHUMIDIFIER_THRESHOLD_HUMIDITY,
}


HC_STATE_INACTIVE = 0
HC_STATE_IDLE = 1
HC_STATE_HUMIDIFYING = 2
HC_STATE_DEHUMIDIFYING = 3

HC_HASS_TO_HOMEKIT_ACTION: dict[str | None, int] = {
    HumidifierAction.IDLE: HC_STATE_IDLE,
    HumidifierAction.HUMIDIFYING: HC_STATE_HUMIDIFYING,
    HumidifierAction.DRYING: HC_STATE_DEHUMIDIFYING,
}

BASE_VALID_VALUES = {
    "Inactive": HC_STATE_INACTIVE,
    "Idle": HC_STATE_IDLE,
}

VALID_VALUES_BY_DEVICE_CLASS = {
    HumidifierDeviceClass.HUMIDIFIER: {
        **BASE_VALID_VALUES,
        "Humidifying": HC_STATE_HUMIDIFYING,
    },
    HumidifierDeviceClass.DEHUMIDIFIER: {
        **BASE_VALID_VALUES,
        "Dehumidifying": HC_STATE_DEHUMIDIFYING,
    },
}


@TYPES.register("HumidifierDehumidifier")
class HumidifierDehumidifier(HomeAccessory):
    """Generate a HumidifierDehumidifier accessory for a humidifier."""

    def __init__(self, *args: Any) -> None:
        """Initialize a HumidifierDehumidifier accessory object."""
        super().__init__(*args, category=CATEGORY_HUMIDIFIER)
        self._reload_on_change_attrs.extend(
            (
                HumidifierEntityCapabilityAttribute.MAX_HUMIDITY,
                HumidifierEntityCapabilityAttribute.MIN_HUMIDITY,
            )
        )

        self.chars: list[str] = []
        states = self.hass.states
        state = states.get(self.entity_id)
        assert state
        device_class = state.attributes.get(
            EntityStateAttribute.DEVICE_CLASS, HumidifierDeviceClass.HUMIDIFIER
        )
        self._hk_device_class = HC_HASS_TO_HOMEKIT_DEVICE_CLASS[device_class]

        self._default_active_state = (
            HC_STATE_HUMIDIFYING
            if self._hk_device_class == HC_HUMIDIFIER
            else HC_STATE_DEHUMIDIFYING
        )
        self._valid_current_states = set(
            VALID_VALUES_BY_DEVICE_CLASS[device_class].values()
        )

        self._target_humidity_char_name = HC_DEVICE_CLASS_TO_TARGET_CHAR[
            self._hk_device_class
        ]
        self.chars.append(self._target_humidity_char_name)

        self.linked_water_level_sensor: str | None = self.config.get(
            CONF_LINKED_WATER_LEVEL_SENSOR
        )
        if self.linked_water_level_sensor:
            self.chars.append(CHAR_WATER_LEVEL)

        self.linked_switches: dict[str, str] = {
            char_name: entity_id
            for char_name, conf in (
                (CHAR_LOCK_PHYSICAL_CONTROLS, CONF_LINKED_CHILD_LOCK_SWITCH),
                (CHAR_SWING_MODE, CONF_LINKED_SWING_MODE_SWITCH),
            )
            if (entity_id := self.config.get(conf))
        }
        self.chars.extend(self.linked_switches)

        self.linked_fan_speed_number: str | None = self.config.get(
            CONF_LINKED_FAN_SPEED_NUMBER
        )
        if self.linked_fan_speed_number:
            self.chars.append(CHAR_ROTATION_SPEED)

        serv_humidifier_dehumidifier = self.add_preload_service(
            SERV_HUMIDIFIER_DEHUMIDIFIER, self.chars
        )

        # Current and target mode characteristics
        self.char_current_humidifier_dehumidifier = (
            serv_humidifier_dehumidifier.configure_char(
                CHAR_CURRENT_HUMIDIFIER_DEHUMIDIFIER,
                value=0,
                valid_values=VALID_VALUES_BY_DEVICE_CLASS[device_class],
            )
        )
        self.char_target_humidifier_dehumidifier = (
            serv_humidifier_dehumidifier.configure_char(
                CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER,
                value=self._hk_device_class,
                properties={
                    PROP_MIN_VALUE: self._hk_device_class,
                    PROP_MAX_VALUE: self._hk_device_class,
                },
                valid_values={
                    HC_HASS_TO_HOMEKIT_DEVICE_CLASS_NAME[
                        device_class
                    ]: self._hk_device_class
                },
            )
        )

        # Current and target humidity characteristics
        self.char_current_humidity = serv_humidifier_dehumidifier.configure_char(
            CHAR_CURRENT_HUMIDITY, value=0
        )

        self.char_target_humidity = serv_humidifier_dehumidifier.configure_char(
            self._target_humidity_char_name,
            value=45,
            properties={
                PROP_MIN_VALUE: DEFAULT_MIN_HUMIDITY,
                PROP_MAX_VALUE: DEFAULT_MAX_HUMIDITY,
                PROP_MIN_STEP: 1,
            },
        )

        # Active/inactive characteristics
        self.char_active = serv_humidifier_dehumidifier.configure_char(
            CHAR_ACTIVE, value=False
        )

        self.char_water_level: Characteristic | None = None
        if self.linked_water_level_sensor:
            self.char_water_level = serv_humidifier_dehumidifier.configure_char(
                CHAR_WATER_LEVEL, value=0
            )

        self.char_linked_switches: dict[str, Characteristic] = {
            char_name: serv_humidifier_dehumidifier.configure_char(char_name, value=0)
            for char_name in self.linked_switches
        }

        self.char_rotation_speed: Characteristic | None = None
        self._fan_speed_divisions: int | None = None
        if self.linked_fan_speed_number:
            if levels := _fan_speed_levels(states.get(self.linked_fan_speed_number)):
                self._fan_speed_divisions = levels.divisions
            self.char_rotation_speed = serv_humidifier_dehumidifier.configure_char(
                CHAR_ROTATION_SPEED,
                value=0,
                properties={
                    PROP_MIN_STEP: 100 / levels.divisions if levels else 1,
                },
            )

        self.async_update_state(state)

        serv_humidifier_dehumidifier.setter_callback = self._set_chars

        self.linked_humidity_sensor = self.config.get(CONF_LINKED_HUMIDITY_SENSOR)
        if self.linked_humidity_sensor:
            if humidity_state := states.get(self.linked_humidity_sensor):
                self._async_update_current_humidity(humidity_state)

    @callback
    @pyhap_callback  # type: ignore[untyped-decorator]
    @override
    def run(self) -> None:
        """Handle accessory driver started event.

        Run inside the Home Assistant event loop.
        """
        if self.linked_humidity_sensor:
            self._subscriptions.append(
                async_track_state_change_event(
                    self.hass,
                    [self.linked_humidity_sensor],
                    self.async_update_current_humidity_event,
                    job_type=HassJobType.Callback,
                )
            )

        if self.linked_water_level_sensor:
            self._subscriptions.append(
                async_track_state_change_event(
                    self.hass,
                    [self.linked_water_level_sensor],
                    self._async_update_water_level_event,
                    job_type=HassJobType.Callback,
                )
            )

        if self.linked_switches:
            self._subscriptions.append(
                async_track_state_change_event(
                    self.hass,
                    list(self.linked_switches.values()),
                    self._async_update_linked_switch_event,
                    job_type=HassJobType.Callback,
                )
            )

        if self.linked_fan_speed_number:
            self._subscriptions.append(
                async_track_state_change_event(
                    self.hass,
                    [self.linked_fan_speed_number],
                    self._async_update_fan_speed_event,
                    job_type=HassJobType.Callback,
                )
            )

        super().run()

    @callback
    def async_update_current_humidity_event(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Handle state change event listener callback."""
        self._async_update_current_humidity(event.data["new_state"])

    @callback
    def _async_update_current_humidity(self, new_state: State | None) -> None:
        """Handle linked humidity sensor state change to update HomeKit value."""
        if new_state is None:
            _LOGGER.error(
                (
                    "%s: Unable to update from linked humidity sensor %s: the entity"
                    " state is None"
                ),
                self.entity_id,
                self.linked_humidity_sensor,
            )
            return
        try:
            current_humidity = float(new_state.state)
        except ValueError as ex:
            _LOGGER.debug(
                "%s: Unable to update from linked humidity sensor %s: %s",
                self.entity_id,
                self.linked_humidity_sensor,
                ex,
            )
            return
        self._async_update_current_humidity_value(current_humidity)

    @callback
    def _async_update_current_humidity_value(self, current_humidity: float) -> None:
        """Handle linked humidity or built-in humidity."""
        if self.char_current_humidity.value != current_humidity:
            _LOGGER.debug(
                "%s: Linked humidity sensor %s changed to %d",
                self.entity_id,
                self.linked_humidity_sensor,
                current_humidity,
            )
            self.char_current_humidity.set_value(current_humidity)

    @callback
    def _async_update_water_level_event(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Handle linked water level sensor state change event."""
        self._async_update_water_level(event.data["new_state"])

    @callback
    def _async_update_water_level(self, new_state: State | None) -> None:
        """Handle linked water level sensor state change to update HomeKit value."""
        if new_state is None or new_state.state in IGNORED_STATES:
            return
        if (
            water_level := convert_to_float(new_state.state)
        ) is None or not math.isfinite(water_level):
            _LOGGER.debug(
                "%s: Unable to update from linked water level sensor %s: %s",
                self.entity_id,
                self.linked_water_level_sensor,
                new_state.state,
            )
            return
        water_level = min(100.0, max(0.0, water_level))
        if TYPE_CHECKING:
            assert self.char_water_level
        if self.char_water_level.value != water_level:
            _LOGGER.debug(
                "%s: Linked water level sensor %s changed to %d",
                self.entity_id,
                self.linked_water_level_sensor,
                water_level,
            )
            self.char_water_level.set_value(water_level)

    @callback
    def _async_update_linked_switch_event(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Handle linked switch state change event."""
        for char_name, entity_id in self.linked_switches.items():
            if entity_id == event.data["entity_id"]:
                self._async_update_linked_switch(char_name, event.data["new_state"])

    @callback
    def _async_update_linked_switch(
        self, char_name: str, new_state: State | None
    ) -> None:
        """Handle linked switch state change to update HomeKit value."""
        if new_state is None or new_state.state not in (STATE_ON, STATE_OFF):
            return
        self.char_linked_switches[char_name].set_value(
            1 if new_state.state == STATE_ON else 0
        )

    @callback
    def _async_update_fan_speed_event(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Handle linked fan speed number state change event."""
        new_state = event.data["new_state"]
        if (
            levels := _fan_speed_levels(new_state)
        ) is not None and levels.divisions != self._fan_speed_divisions:
            # minStep depends on the number of levels
            self.async_reload()
            return
        self._async_update_fan_speed(new_state)

    @callback
    def _async_update_fan_speed(self, new_state: State | None) -> None:
        """Handle linked fan speed number state change to update HomeKit value."""
        if (
            new_state is None
            or (value := convert_to_float(new_state.state)) is None
            or not math.isfinite(value)
            or (levels := _fan_speed_levels(new_state)) is None
        ):
            return
        index = min(levels.size - 1, max(0, round((value - levels.low) / levels.step)))
        self._async_show_fan_speed(levels, index)

    @callback
    def _async_show_fan_speed(self, levels: _FanSpeedLevels, index: int) -> None:
        """Show the level with the given index as RotationSpeed."""
        if TYPE_CHECKING:
            assert self.char_rotation_speed
        self.char_rotation_speed.set_value(
            (index + levels.first) * 100 / levels.divisions
        )

    def _set_fan_speed(self, percentage: float) -> None:
        """Set the linked fan speed number from a HomeKit percentage."""
        if TYPE_CHECKING:
            assert self.linked_fan_speed_number
        fan_speed_state = self.hass.states.get(self.linked_fan_speed_number)
        # HomeKit sends 0 with Active=0 when turning off
        if not percentage or (levels := _fan_speed_levels(fan_speed_state)) is None:
            self._async_update_fan_speed(fan_speed_state)
            return
        # Not snapped to minStep yet. Pick the nearest level, but never 0
        index = min(
            levels.size - 1,
            max(
                1 - levels.first,
                math.floor(percentage * levels.divisions / 100 + 0.5) - levels.first,
            ),
        )
        value = min(levels.high, round(levels.low + index * levels.step, 10))
        # pyhap may have snapped a low value to 0
        self._async_show_fan_speed(levels, index)
        self.async_call_service(
            split_entity_id(self.linked_fan_speed_number)[0],
            INPUT_NUMBER_SERVICE_SET_VALUE,
            {
                TargetKey.ENTITY_ID: self.linked_fan_speed_number,
                INPUT_NUMBER_ATTR_VALUE: value,
            },
            f"{CHAR_ROTATION_SPEED} to {percentage}{PERCENTAGE}",
        )

    async def _async_turn_on_and_set_fan_speed(
        self, percentage: float, value: str
    ) -> None:
        """Turn on the humidifier, then set the linked fan speed."""
        if await self.async_call_service_and_wait(
            HUMIDIFIER_DOMAIN,
            HumidifierService.TURN_ON,
            {TargetKey.ENTITY_ID: self.entity_id},
            value,
        ):
            self._set_fan_speed(percentage)

    def _set_chars(self, char_values: dict[str, Any]) -> None:
        """Set characteristics based on the data coming from HomeKit."""
        _LOGGER.debug("HumidifierDehumidifier _set_chars: %s", char_values)

        if CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER in char_values:
            hk_value = char_values[CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER]
            if self._hk_device_class != hk_value:
                _LOGGER.error(
                    "%s is not supported", CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER
                )

        for char_name, entity_id in self.linked_switches.items():
            if char_name in char_values:
                self.async_call_service(
                    split_entity_id(entity_id)[0],
                    SERVICE_TURN_ON if char_values[char_name] else SERVICE_TURN_OFF,
                    {TargetKey.ENTITY_ID: entity_id},
                    f"{char_name} to {char_values[char_name]}",
                )

        if CHAR_ACTIVE in char_values:
            if char_values[CHAR_ACTIVE] and CHAR_ROTATION_SPEED in char_values:
                # The device may ignore the speed until it is on
                self.hass.async_create_task(
                    self._async_turn_on_and_set_fan_speed(
                        char_values[CHAR_ROTATION_SPEED],
                        f"{CHAR_ACTIVE} to {char_values[CHAR_ACTIVE]}",
                    ),
                    eager_start=True,
                )
            else:
                self.async_call_service(
                    HUMIDIFIER_DOMAIN,
                    HumidifierService.TURN_ON
                    if char_values[CHAR_ACTIVE]
                    else HumidifierService.TURN_OFF,
                    {TargetKey.ENTITY_ID: self.entity_id},
                    f"{CHAR_ACTIVE} to {char_values[CHAR_ACTIVE]}",
                )

        if CHAR_ROTATION_SPEED in char_values and not char_values.get(CHAR_ACTIVE):
            self._set_fan_speed(char_values[CHAR_ROTATION_SPEED])

        if self._target_humidity_char_name in char_values:
            state = self.hass.states.get(self.entity_id)
            assert state
            min_humidity, max_humidity = self.get_humidity_range(state)
            humidity = round(char_values[self._target_humidity_char_name])

            if (humidity < min_humidity) or (humidity > max_humidity):
                humidity = min(max_humidity, max(min_humidity, humidity))
                # Update the HomeKit value to the clamped humidity,
                # so the user will get visual feedback that they
                # cannot set to a value below/above the min/max.
                self.char_target_humidity.set_value(humidity)

            self.async_call_service(
                HUMIDIFIER_DOMAIN,
                HumidifierService.SET_HUMIDITY,
                {
                    TargetKey.ENTITY_ID: self.entity_id,
                    HumidifierServiceArgument.HUMIDITY: humidity,
                },
                (
                    f"{self._target_humidity_char_name} to "
                    f"{char_values[self._target_humidity_char_name]}{PERCENTAGE}"
                ),
            )

    def get_humidity_range(self, state: State) -> tuple[int, int]:
        """Return min and max humidity range."""
        attributes = state.attributes
        min_humidity = max(
            round(
                attributes.get(
                    HumidifierEntityCapabilityAttribute.MIN_HUMIDITY,
                    DEFAULT_MIN_HUMIDITY,
                )
            ),
            0,
        )
        max_humidity = min(
            round(
                attributes.get(
                    HumidifierEntityCapabilityAttribute.MAX_HUMIDITY,
                    DEFAULT_MAX_HUMIDITY,
                )
            ),
            100,
        )
        return min_humidity, max_humidity

    @callback
    @override
    def async_update_state(self, new_state: State) -> None:
        """Update state without rechecking the device features."""
        is_active = new_state.state == STATE_ON
        attributes = new_state.attributes

        # Update active state
        self.char_active.set_value(is_active)

        # Set current state
        current_state = HC_STATE_INACTIVE
        if is_active:
            current_state = HC_HASS_TO_HOMEKIT_ACTION.get(
                attributes.get(HumidifierEntityStateAttribute.ACTION),
                self._default_active_state,
            )
            # Fall back when the action does not match the device class
            if current_state not in self._valid_current_states:
                current_state = self._default_active_state
        self.char_current_humidifier_dehumidifier.set_value(current_state)

        # Update target humidity
        target_humidity = attributes.get(HumidifierEntityStateAttribute.HUMIDITY)
        if isinstance(target_humidity, (int, float)):
            self.char_target_humidity.set_value(target_humidity)
        current_humidity = attributes.get(
            HumidifierEntityStateAttribute.CURRENT_HUMIDITY
        )
        if isinstance(current_humidity, (int, float)):
            self.char_current_humidity.set_value(current_humidity)

        self._async_update_linked_chars()

    @callback
    def _async_update_linked_chars(self) -> None:
        """Update linked characteristics, also after a failed service call."""
        states = self.hass.states
        if self.linked_water_level_sensor:
            self._async_update_water_level(states.get(self.linked_water_level_sensor))
        for char_name, entity_id in self.linked_switches.items():
            self._async_update_linked_switch(char_name, states.get(entity_id))
        if self.linked_fan_speed_number:
            self._async_update_fan_speed(states.get(self.linked_fan_speed_number))


class _FanSpeedLevels(NamedTuple):
    """Levels of a linked fan speed number."""

    low: float
    high: float
    step: float
    size: int

    @property
    def first(self) -> int:
        """Return 0 when the lowest level is 0%, else 1."""
        # For a number starting at 0, the value 0 means stopped
        return 0 if self.low == 0 and self.size > 1 else 1

    @property
    def divisions(self) -> int:
        """Return the number of percentage steps between 0% and 100%."""
        return self.size - 1 + self.first


def _fan_speed_levels(state: State | None) -> _FanSpeedLevels | None:
    """Return the levels of a linked fan speed number."""
    if state is None:
        return None
    attributes = state.attributes
    try:
        low = float(attributes[INPUT_NUMBER_CONF_MIN])
        high = float(attributes[INPUT_NUMBER_CONF_MAX])
        step = float(attributes.get(INPUT_NUMBER_CONF_STEP, 1))
    except KeyError, TypeError, ValueError:
        return None
    if not all(map(math.isfinite, (low, high, step))) or step <= 0 or high < low:
        return None
    if not math.isfinite(steps := (high - low) / step):
        return None
    # 1e-9 for float steps like 0.1
    return _FanSpeedLevels(low, high, step, math.floor(steps + 1e-9) + 1)
