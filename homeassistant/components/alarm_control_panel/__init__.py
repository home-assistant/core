"""Component to interface with an alarm control panel."""

from datetime import timedelta
from functools import partial
import logging
from typing import Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.typing import ConfigType

from .const import (
    _DEPRECATED_ATTR_CHANGED_BY as _DEPRECATED_ATTR_CHANGED_BY,
    _DEPRECATED_ATTR_CODE_ARM_REQUIRED as _DEPRECATED_ATTR_CODE_ARM_REQUIRED,
    CONF_DEFAULT_CODE,
    DATA_COMPONENT,
    DOMAIN,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelEntityStateAttribute,
    AlarmControlPanelService,
    AlarmControlPanelServiceArgument,
    AlarmControlPanelState,
    CodeFormat,
)
from .entity import AlarmControlPanelEntity, AlarmControlPanelEntityDescription
from .services import async_setup_services

_DEPRECATED_ATTR_CODE = DeprecatedConstantEnum(
    AlarmControlPanelServiceArgument.CODE, "2028.2.0"
)
_DEPRECATED_ATTR_CODE_FORMAT = DeprecatedConstantEnum(
    AlarmControlPanelEntityStateAttribute.CODE_FORMAT, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_ARM_AWAY = DeprecatedConstantEnum(
    AlarmControlPanelService.ARM_AWAY, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_ARM_CUSTOM_BYPASS = DeprecatedConstantEnum(
    AlarmControlPanelService.ARM_CUSTOM_BYPASS, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_ARM_HOME = DeprecatedConstantEnum(
    AlarmControlPanelService.ARM_HOME, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_ARM_NIGHT = DeprecatedConstantEnum(
    AlarmControlPanelService.ARM_NIGHT, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_ARM_VACATION = DeprecatedConstantEnum(
    AlarmControlPanelService.ARM_VACATION, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_DISARM = DeprecatedConstantEnum(
    AlarmControlPanelService.DISARM, "2028.2.0"
)
_DEPRECATED_SERVICE_ALARM_TRIGGER = DeprecatedConstantEnum(
    AlarmControlPanelService.TRIGGER, "2028.2.0"
)

_LOGGER: Final = logging.getLogger(__name__)

ENTITY_ID_FORMAT: Final = DOMAIN + ".{}"
PLATFORM_SCHEMA: Final = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE: Final = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL: Final = timedelta(seconds=30)

__all__ = [
    "ATTR_CHANGED_BY",
    "ATTR_CODE",
    "ATTR_CODE_ARM_REQUIRED",
    "ATTR_CODE_FORMAT",
    "CONF_DEFAULT_CODE",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_ALARM_ARM_AWAY",
    "SERVICE_ALARM_ARM_CUSTOM_BYPASS",
    "SERVICE_ALARM_ARM_HOME",
    "SERVICE_ALARM_ARM_NIGHT",
    "SERVICE_ALARM_ARM_VACATION",
    "SERVICE_ALARM_DISARM",
    "SERVICE_ALARM_TRIGGER",
    "AlarmControlPanelEntity",
    "AlarmControlPanelEntityDescription",
    "AlarmControlPanelEntityFeature",
    "AlarmControlPanelEntityStateAttribute",
    "AlarmControlPanelService",
    "AlarmControlPanelServiceArgument",
    "AlarmControlPanelState",
    "CodeFormat",
]

# mypy: disallow-any-generics


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the alarm control panel component."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[AlarmControlPanelEntity](
        _LOGGER, DOMAIN, hass, SCAN_INTERVAL
    )

    await component.async_setup(config)

    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""
    if not await hass.data[DATA_COMPONENT].async_setup_entry(entry):
        raise ConfigEntryError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="platform_setup_failed",
            translation_placeholders={"platform": entry.domain, "domain": DOMAIN},
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.data[DATA_COMPONENT].async_unload_entry(entry)


__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
