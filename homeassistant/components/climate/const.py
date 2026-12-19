"""Provides the constants needed for component."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    EnumWithDeprecatedMembers,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import ClimateEntity

DOMAIN: Final = "climate"

DATA_COMPONENT: HassKey[EntityComponent[ClimateEntity]] = HassKey(DOMAIN)

DEFAULT_MIN_TEMP = 7
DEFAULT_MAX_TEMP = 35
DEFAULT_MIN_HUMIDITY = 30
DEFAULT_MAX_HUMIDITY = 99

CONF_HVAC_MODE = "hvac_mode"
CONF_PRESET_MODE = "preset_mode"


class HVACMode(StrEnum):
    """HVAC mode for climate devices."""

    # All activity disabled / Device is off/standby
    OFF = "off"

    # Heating
    HEAT = "heat"

    # Cooling
    COOL = "cool"

    # The device supports heating/cooling to a range
    HEAT_COOL = "heat_cool"

    # The temperature is set based on a schedule, learned behavior, AI or some
    # other related mechanism. User is not able to adjust the temperature
    AUTO = "auto"

    # Device is in Dry/Humidity mode
    DRY = "dry"

    # Only the fan is on, not fan and another mode like cool
    FAN_ONLY = "fan_only"


HVAC_MODES = [cls.value for cls in HVACMode]

# No preset is active
PRESET_NONE = "none"

# Device is running an energy-saving mode
PRESET_ECO = "eco"

# Device is in away mode
PRESET_AWAY = "away"

# Device turn all valve full up
PRESET_BOOST = "boost"

# Device is in comfort mode
PRESET_COMFORT = "comfort"

# Device is in home mode
PRESET_HOME = "home"

# Device is prepared for sleep
PRESET_SLEEP = "sleep"

# Device is reacting to activity (e.g. movement sensors)
PRESET_ACTIVITY = "activity"

# Possible fan state
FAN_ON = "on"
FAN_OFF = "off"
FAN_AUTO = "auto"
FAN_LOW = "low"
FAN_MEDIUM = "medium"
FAN_HIGH = "high"
FAN_TOP = "top"
FAN_MIDDLE = "middle"
FAN_FOCUS = "focus"
FAN_DIFFUSE = "diffuse"


# Possible swing state
SWING_ON = "on"
SWING_OFF = "off"
SWING_BOTH = "both"
SWING_VERTICAL = "vertical"
SWING_HORIZONTAL = "horizontal"

# Possible horizontal swing state
SWING_HORIZONTAL_ON = "on"
SWING_HORIZONTAL_OFF = "off"


class HVACAction(StrEnum):
    """HVAC action for climate devices."""

    COOLING = "cooling"
    DEFROSTING = "defrosting"
    DRYING = "drying"
    FAN = "fan"
    HEATING = "heating"
    IDLE = "idle"
    OFF = "off"
    PREHEATING = "preheating"


CURRENT_HVAC_ACTIONS = [cls.value for cls in HVACAction]


DEFAULT_MIN_TEMP = 7
DEFAULT_MAX_TEMP = 35
DEFAULT_MIN_HUMIDITY = 30
DEFAULT_MAX_HUMIDITY = 99


INTENT_SET_FAN_MODE = "HassClimateSetFanMode"
INTENT_SET_HVAC_MODE = "HassClimateSetHvacMode"
INTENT_SET_TEMPERATURE = "HassClimateSetTemperature"


class ClimateEntityCapabilityAttribute(StrEnum):
    """Capability attributes for climate entities."""

    HVAC_MODES = "hvac_modes"
    MIN_TEMP = "min_temp"
    MAX_TEMP = "max_temp"
    TARGET_TEMP_STEP = "target_temp_step"
    MIN_HUMIDITY = "min_humidity"
    MAX_HUMIDITY = "max_humidity"
    TARGET_HUMIDITY_STEP = "target_humidity_step"
    FAN_MODES = "fan_modes"
    PRESET_MODES = "preset_modes"
    SWING_MODES = "swing_modes"
    SWING_HORIZONTAL_MODES = "swing_horizontal_modes"
    TEMPERATURE_UNIT = "temperature_unit"


class ClimateEntityStateAttribute(
    StrEnum,
    metaclass=EnumWithDeprecatedMembers,
    deprecated={
        "TEMPERATURE": ("ClimateEntityStateAttribute.TARGET_TEMPERATURE", "2027.2.0"),
        "HUMIDITY": ("ClimateEntityStateAttribute.TARGET_HUMIDITY", "2027.2.0"),
        "TEMPERATURE_UNIT": (
            "ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT",
            "2027.6.0",
        ),
    },
):
    """State attributes for climate entities."""

    CURRENT_TEMPERATURE = "current_temperature"
    TARGET_TEMPERATURE = "temperature"
    TEMPERATURE = "temperature"  # Deprecated, replaced with TARGET_TEMPERATURE
    TARGET_TEMP_HIGH = "target_temp_high"
    TARGET_TEMP_LOW = "target_temp_low"
    CURRENT_HUMIDITY = "current_humidity"
    TARGET_HUMIDITY = "humidity"
    HUMIDITY = "humidity"  # Deprecated, replaced with TARGET_HUMIDITY
    FAN_MODE = "fan_mode"
    HVAC_ACTION = "hvac_action"
    PRESET_MODE = "preset_mode"
    SWING_MODE = "swing_mode"
    SWING_HORIZONTAL_MODE = "swing_horizontal_mode"
    TEMPERATURE_UNIT = "temperature_unit"  # Deprecated, moved to capability attributes


class ClimateEntityFeature(IntFlag):
    """Supported features of the climate entity."""

    TARGET_TEMPERATURE = 1
    TARGET_TEMPERATURE_RANGE = 2
    TARGET_HUMIDITY = 4
    FAN_MODE = 8
    PRESET_MODE = 16
    SWING_MODE = 32
    TURN_OFF = 128
    TURN_ON = 256
    SWING_HORIZONTAL_MODE = 512


class ClimateService(StrEnum):
    """Store keys for climate services."""

    SET_FAN_MODE = "set_fan_mode"
    SET_HUMIDITY = "set_humidity"
    SET_HVAC_MODE = "set_hvac_mode"
    SET_PRESET_MODE = "set_preset_mode"
    SET_SWING_HORIZONTAL_MODE = "set_swing_horizontal_mode"
    SET_SWING_MODE = "set_swing_mode"
    SET_TEMPERATURE = "set_temperature"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class ClimateServiceArgument(StrEnum):
    """Store keys for climate service arguments."""

    FAN_MODE = "fan_mode"
    HUMIDITY = "humidity"
    HVAC_MODE = "hvac_mode"
    PRESET_MODE = "preset_mode"
    SWING_HORIZONTAL_MODE = "swing_horizontal_mode"
    SWING_MODE = "swing_mode"
    TARGET_TEMP_HIGH = "target_temp_high"
    TARGET_TEMP_LOW = "target_temp_low"
    TEMPERATURE = "temperature"


_DEPRECATED_ATTR_CURRENT_HUMIDITY = DeprecatedConstantEnum(
    ClimateEntityStateAttribute.CURRENT_HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_CURRENT_TEMPERATURE = DeprecatedConstantEnum(
    ClimateEntityStateAttribute.CURRENT_TEMPERATURE, "2028.2.0"
)
_DEPRECATED_ATTR_FAN_MODE = DeprecatedConstant(
    ClimateEntityStateAttribute.FAN_MODE,
    "ClimateEntityStateAttribute.FAN_MODE or ClimateServiceArgument.FAN_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_FAN_MODES = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.FAN_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_HUMIDITY = DeprecatedConstant(
    ClimateEntityStateAttribute.TARGET_HUMIDITY,
    "ClimateEntityStateAttribute.TARGET_HUMIDITY or ClimateServiceArgument.HUMIDITY",
    "2028.2.0",
)
_DEPRECATED_ATTR_HVAC_ACTION = DeprecatedConstantEnum(
    ClimateEntityStateAttribute.HVAC_ACTION, "2028.2.0"
)
_DEPRECATED_ATTR_HVAC_MODE = DeprecatedConstantEnum(
    ClimateServiceArgument.HVAC_MODE, "2028.2.0"
)
_DEPRECATED_ATTR_HVAC_MODES = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.HVAC_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_MAX_HUMIDITY = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.MAX_HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_MAX_TEMP = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.MAX_TEMP, "2028.2.0"
)
_DEPRECATED_ATTR_MIN_HUMIDITY = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.MIN_HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_MIN_TEMP = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.MIN_TEMP, "2028.2.0"
)
_DEPRECATED_ATTR_PRESET_MODE = DeprecatedConstant(
    ClimateServiceArgument.PRESET_MODE,
    "ClimateServiceArgument.PRESET_MODE or ClimateEntityStateAttribute.PRESET_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_PRESET_MODES = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.PRESET_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_SWING_HORIZONTAL_MODE = DeprecatedConstant(
    ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE,
    "ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE or ClimateServiceArgument.SWING_HORIZONTAL_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_SWING_HORIZONTAL_MODES = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.SWING_HORIZONTAL_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_SWING_MODE = DeprecatedConstant(
    ClimateEntityStateAttribute.SWING_MODE,
    "ClimateEntityStateAttribute.SWING_MODE or ClimateServiceArgument.SWING_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_SWING_MODES = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.SWING_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET_HUMIDITY_STEP = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.TARGET_HUMIDITY_STEP, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET_TEMP_HIGH = DeprecatedConstant(
    ClimateServiceArgument.TARGET_TEMP_HIGH,
    "ClimateServiceArgument.TARGET_TEMP_HIGH or ClimateEntityStateAttribute.TARGET_TEMP_HIGH",
    "2028.2.0",
)
_DEPRECATED_ATTR_TARGET_TEMP_LOW = DeprecatedConstant(
    ClimateServiceArgument.TARGET_TEMP_LOW,
    "ClimateServiceArgument.TARGET_TEMP_LOW or ClimateEntityStateAttribute.TARGET_TEMP_LOW",
    "2028.2.0",
)
_DEPRECATED_ATTR_TARGET_TEMP_STEP = DeprecatedConstantEnum(
    ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_FAN_MODE = DeprecatedConstantEnum(
    ClimateService.SET_FAN_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_HUMIDITY = DeprecatedConstantEnum(
    ClimateService.SET_HUMIDITY, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_HVAC_MODE = DeprecatedConstantEnum(
    ClimateService.SET_HVAC_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_PRESET_MODE = DeprecatedConstantEnum(
    ClimateService.SET_PRESET_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_SWING_HORIZONTAL_MODE = DeprecatedConstantEnum(
    ClimateService.SET_SWING_HORIZONTAL_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_SWING_MODE = DeprecatedConstantEnum(
    ClimateService.SET_SWING_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_TEMPERATURE = DeprecatedConstantEnum(
    ClimateService.SET_TEMPERATURE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
