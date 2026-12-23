"""Support for water heater devices."""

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

    from .entity import WaterHeaterEntity

DOMAIN: Final = "water_heater"

DEFAULT_MIN_TEMP = 110
DEFAULT_MAX_TEMP = 140

DATA_COMPONENT: HassKey[EntityComponent[WaterHeaterEntity]] = HassKey(DOMAIN)


class WaterHeaterCapabilityAttribute(StrEnum):
    """Capability attributes for water heater devices."""

    MIN_TEMP = "min_temp"
    MAX_TEMP = "max_temp"
    TARGET_TEMP_STEP = "target_temp_step"
    OPERATION_LIST = "operation_list"
    TEMPERATURE_UNIT = "temperature_unit"


class WaterHeaterStateAttribute(
    StrEnum,
    metaclass=EnumWithDeprecatedMembers,
    deprecated={
        "TEMPERATURE": ("WaterHeaterStateAttribute.TARGET_TEMPERATURE", "2027.3.0"),
        "TEMPERATURE_UNIT": (
            "WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT",
            "2027.6.0",
        ),
    },
):
    """State attributes for water heater entities."""

    CURRENT_TEMPERATURE = "current_temperature"
    TARGET_TEMPERATURE = "temperature"
    TEMPERATURE = "temperature"  # Deprecated, replaced with TARGET_TEMPERATURE
    TARGET_TEMP_HIGH = "target_temp_high"
    TARGET_TEMP_LOW = "target_temp_low"
    OPERATION_MODE = "operation_mode"
    AWAY_MODE = "away_mode"
    TEMPERATURE_UNIT = "temperature_unit"  # Deprecated, moved to capability attributes


STATE_ECO = "eco"
STATE_ELECTRIC = "electric"
STATE_PERFORMANCE = "performance"
STATE_HIGH_DEMAND = "high_demand"
STATE_HEAT_PUMP = "heat_pump"
STATE_GAS = "gas"


class WaterHeaterEntityFeature(IntFlag):
    """Supported features of the water heater entity."""

    TARGET_TEMPERATURE = 1
    OPERATION_MODE = 2
    AWAY_MODE = 4
    ON_OFF = 8


class WaterHeaterService(StrEnum):
    """Store keys for water heater services."""

    SET_AWAY_MODE = "set_away_mode"
    SET_OPERATION_MODE = "set_operation_mode"
    SET_TEMPERATURE = "set_temperature"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class WaterHeaterServiceArgument(StrEnum):
    """Store keys for water heater service arguments."""

    AWAY_MODE = "away_mode"
    OPERATION_MODE = "operation_mode"
    TEMPERATURE = "temperature"


_DEPRECATED_ATTR_AWAY_MODE = DeprecatedConstant(
    WaterHeaterStateAttribute.AWAY_MODE,
    "WaterHeaterStateAttribute.AWAY_MODE or WaterHeaterServiceArgument.AWAY_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_OPERATION_MODE = DeprecatedConstant(
    WaterHeaterServiceArgument.OPERATION_MODE,
    "WaterHeaterServiceArgument.OPERATION_MODE or WaterHeaterStateAttribute.OPERATION_MODE",
    "2028.2.0",
)
_DEPRECATED_SERVICE_SET_AWAY_MODE = DeprecatedConstantEnum(
    WaterHeaterService.SET_AWAY_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_OPERATION_MODE = DeprecatedConstantEnum(
    WaterHeaterService.SET_OPERATION_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SET_TEMPERATURE = DeprecatedConstantEnum(
    WaterHeaterService.SET_TEMPERATURE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
