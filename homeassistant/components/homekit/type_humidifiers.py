"""Class to hold all thermostat accessories."""

import logging
from typing import TYPE_CHECKING, Any, override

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
from homeassistant.const import (
    PERCENTAGE,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HassJobType,
    State,
    callback,
)
from homeassistant.helpers.event import async_track_state_change_event

from .accessories import TYPES, HomeAccessory
from .const import (
    CHAR_ACTIVE,
    CHAR_CURRENT_HUMIDIFIER_DEHUMIDIFIER,
    CHAR_CURRENT_HUMIDITY,
    CHAR_DEHUMIDIFIER_THRESHOLD_HUMIDITY,
    CHAR_HUMIDIFIER_THRESHOLD_HUMIDITY,
    CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER,
    CHAR_WATER_LEVEL,
    CONF_LINKED_HUMIDITY_SENSOR,
    CONF_LINKED_WATER_LEVEL_SENSOR,
    PROP_MAX_VALUE,
    PROP_MIN_STEP,
    PROP_MIN_VALUE,
    SERV_HUMIDIFIER_DEHUMIDIFIER,
)
from .util import convert_to_float

_LOGGER = logging.getLogger(__name__)

IGNORED_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN}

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
    HumidifierAction.OFF: HC_STATE_INACTIVE,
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
            if water_level_state := states.get(self.linked_water_level_sensor):
                self._async_update_water_level(water_level_state)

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
        if (water_level := convert_to_float(new_state.state)) is None:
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

    def _set_chars(self, char_values: dict[str, Any]) -> None:
        """Set characteristics based on the data coming from HomeKit."""
        _LOGGER.debug("HumidifierDehumidifier _set_chars: %s", char_values)

        if CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER in char_values:
            hk_value = char_values[CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER]
            if self._hk_device_class != hk_value:
                _LOGGER.error(
                    "%s is not supported", CHAR_TARGET_HUMIDIFIER_DEHUMIDIFIER
                )

        if CHAR_ACTIVE in char_values:
            self.async_call_service(
                HUMIDIFIER_DOMAIN,
                HumidifierService.TURN_ON
                if char_values[CHAR_ACTIVE]
                else HumidifierService.TURN_OFF,
                {TargetKey.ENTITY_ID: self.entity_id},
                f"{CHAR_ACTIVE} to {char_values[CHAR_ACTIVE]}",
            )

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
