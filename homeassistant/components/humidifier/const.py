"""Provides the constants needed for component."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

import probatio

from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import HumidifierEntity

DOMAIN: Final = "humidifier"
DATA_COMPONENT: HassKey[EntityComponent[HumidifierEntity]] = HassKey(DOMAIN)

MODE_NORMAL = "normal"
MODE_ECO = "eco"
MODE_AWAY = "away"
MODE_BOOST = "boost"
MODE_COMFORT = "comfort"
MODE_HOME = "home"
MODE_SLEEP = "sleep"
MODE_AUTO = "auto"
MODE_BABY = "baby"


class HumidifierAction(StrEnum):
    """Actions for humidifier devices."""

    HUMIDIFYING = "humidifying"
    DRYING = "drying"
    IDLE = "idle"
    OFF = "off"


DEFAULT_MIN_HUMIDITY = 0
DEFAULT_MAX_HUMIDITY = 100


class HumidifierEntityCapabilityAttribute(StrEnum):
    """Capability attributes for humidifier entities."""

    MIN_HUMIDITY = "min_humidity"
    MAX_HUMIDITY = "max_humidity"
    TARGET_HUMIDITY_STEP = "target_humidity_step"
    AVAILABLE_MODES = "available_modes"


class HumidifierEntityStateAttribute(StrEnum):
    """State attributes for humidifier entities."""

    ACTION = "action"
    CURRENT_HUMIDITY = "current_humidity"
    HUMIDITY = "humidity"
    MODE = "mode"


class HumidifierEntityFeature(IntFlag):
    """Supported features of the humidifier entity."""

    MODES = 1


class HumidifierDeviceClass(StrEnum):
    """Device class for humidifiers."""

    HUMIDIFIER = "humidifier"
    DEHUMIDIFIER = "dehumidifier"


DEVICE_CLASSES_SCHEMA = probatio.All(
    probatio.Lower, probatio.Coerce(HumidifierDeviceClass)
)


class HumidifierService(StrEnum):
    """Store keys for humidifier services."""

    SET_HUMIDITY = "set_humidity"
    SET_MODE = "set_mode"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class HumidifierServiceArgument(StrEnum):
    """Store keys for humidifier service arguments."""

    HUMIDITY = "humidity"
    MODE = "mode"


_DEPRECATED_ATTR_ACTION = DeprecatedConstantEnum(
    HumidifierEntityStateAttribute.ACTION, "2028.2.0"
)
_DEPRECATED_ATTR_AVAILABLE_MODES = DeprecatedConstantEnum(
    HumidifierEntityCapabilityAttribute.AVAILABLE_MODES, "2028.2.0"
)
_DEPRECATED_ATTR_CURRENT_HUMIDITY = DeprecatedConstantEnum(
    HumidifierEntityStateAttribute.CURRENT_HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_HUMIDITY = DeprecatedConstant(
    HumidifierEntityStateAttribute.HUMIDITY,
    "HumidifierEntityStateAttribute.HUMIDITY or HumidifierServiceArgument.HUMIDITY",
    "2028.2.0",
)
_DEPRECATED_ATTR_MAX_HUMIDITY = DeprecatedConstantEnum(
    HumidifierEntityCapabilityAttribute.MAX_HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_MIN_HUMIDITY = DeprecatedConstantEnum(
    HumidifierEntityCapabilityAttribute.MIN_HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET_HUMIDITY_STEP = DeprecatedConstantEnum(
    HumidifierEntityCapabilityAttribute.TARGET_HUMIDITY_STEP, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_HUMIDITY = DeprecatedConstantEnum(
    HumidifierService.SET_HUMIDITY, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_MODE = DeprecatedConstantEnum(
    HumidifierService.SET_MODE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
