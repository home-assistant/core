"""Provides the constants needed for component."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import AlarmControlPanelEntity

DOMAIN: Final = "alarm_control_panel"
DATA_COMPONENT: HassKey[EntityComponent[AlarmControlPanelEntity]] = HassKey(DOMAIN)

CONF_DEFAULT_CODE = "default_code"


class AlarmControlPanelEntityStateAttribute(StrEnum):
    """State attributes for alarm control panel entities."""

    CODE_FORMAT = "code_format"
    CHANGED_BY = "changed_by"
    CODE_ARM_REQUIRED = "code_arm_required"


class AlarmControlPanelState(StrEnum):
    """Alarm control panel entity states."""

    DISARMED = "disarmed"
    ARMED_HOME = "armed_home"
    ARMED_AWAY = "armed_away"
    ARMED_NIGHT = "armed_night"
    ARMED_VACATION = "armed_vacation"
    ARMED_CUSTOM_BYPASS = "armed_custom_bypass"
    PENDING = "pending"
    ARMING = "arming"
    DISARMING = "disarming"
    TRIGGERED = "triggered"


class CodeFormat(StrEnum):
    """Code formats for the Alarm Control Panel."""

    TEXT = "text"
    NUMBER = "number"


class AlarmControlPanelEntityFeature(IntFlag):
    """Supported features of the alarm control panel entity."""

    ARM_HOME = 1
    ARM_AWAY = 2
    ARM_NIGHT = 4
    TRIGGER = 8
    ARM_CUSTOM_BYPASS = 16
    ARM_VACATION = 32


CONDITION_TRIGGERED: Final = "is_triggered"
CONDITION_DISARMED: Final = "is_disarmed"
CONDITION_ARMED_HOME: Final = "is_armed_home"
CONDITION_ARMED_AWAY: Final = "is_armed_away"
CONDITION_ARMED_NIGHT: Final = "is_armed_night"
CONDITION_ARMED_VACATION: Final = "is_armed_vacation"
CONDITION_ARMED_CUSTOM_BYPASS: Final = "is_armed_custom_bypass"


class AlarmControlPanelService(StrEnum):
    """Store keys for alarm control panel services."""

    ARM_AWAY = "alarm_arm_away"
    ARM_CUSTOM_BYPASS = "alarm_arm_custom_bypass"
    ARM_HOME = "alarm_arm_home"
    ARM_NIGHT = "alarm_arm_night"
    ARM_VACATION = "alarm_arm_vacation"
    DISARM = "alarm_disarm"
    TRIGGER = "alarm_trigger"


class AlarmControlPanelServiceArgument(StrEnum):
    """Store keys for alarm control panel service arguments."""

    CODE = "code"


_DEPRECATED_ATTR_CHANGED_BY = DeprecatedConstantEnum(
    AlarmControlPanelEntityStateAttribute.CHANGED_BY, "2028.2.0"
)
_DEPRECATED_ATTR_CODE_ARM_REQUIRED = DeprecatedConstantEnum(
    AlarmControlPanelEntityStateAttribute.CODE_ARM_REQUIRED, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
