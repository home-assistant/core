"""Provides functionality to interact with fans."""

from datetime import timedelta
from functools import partial
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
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
    _DEPRECATED_ATTR_DIRECTION as _DEPRECATED_ATTR_DIRECTION,
    _DEPRECATED_ATTR_OSCILLATING as _DEPRECATED_ATTR_OSCILLATING,
    _DEPRECATED_ATTR_PERCENTAGE as _DEPRECATED_ATTR_PERCENTAGE,
    _DEPRECATED_ATTR_PERCENTAGE_STEP as _DEPRECATED_ATTR_PERCENTAGE_STEP,
    _DEPRECATED_ATTR_PRESET_MODE as _DEPRECATED_ATTR_PRESET_MODE,
    _DEPRECATED_ATTR_PRESET_MODES as _DEPRECATED_ATTR_PRESET_MODES,
    _DEPRECATED_SERVICE_DECREASE_SPEED as _DEPRECATED_SERVICE_DECREASE_SPEED,
    _DEPRECATED_SERVICE_INCREASE_SPEED as _DEPRECATED_SERVICE_INCREASE_SPEED,
    _DEPRECATED_SERVICE_OSCILLATE as _DEPRECATED_SERVICE_OSCILLATE,
    _DEPRECATED_SERVICE_SET_DIRECTION as _DEPRECATED_SERVICE_SET_DIRECTION,
    _DEPRECATED_SERVICE_SET_PERCENTAGE as _DEPRECATED_SERVICE_SET_PERCENTAGE,
    _DEPRECATED_SERVICE_SET_PRESET_MODE as _DEPRECATED_SERVICE_SET_PRESET_MODE,
    DATA_COMPONENT,
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    DOMAIN,
    FanEntityCapabilityAttribute,
    FanEntityFeature,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from .entity import FanEntity, FanEntityDescription, NotValidPresetModeError
from .services import async_setup_services

_DEPRECATED_SERVICE_TOGGLE = DeprecatedConstantEnum(FanService.TOGGLE, "2028.2.0")
_DEPRECATED_SERVICE_TURN_OFF = DeprecatedConstantEnum(FanService.TURN_OFF, "2028.2.0")
_DEPRECATED_SERVICE_TURN_ON = DeprecatedConstantEnum(FanService.TURN_ON, "2028.2.0")

_LOGGER = logging.getLogger(__name__)

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=30)

__all__ = [
    "ATTR_DIRECTION",
    "ATTR_OSCILLATING",
    "ATTR_PERCENTAGE",
    "ATTR_PERCENTAGE_STEP",
    "ATTR_PRESET_MODE",
    "ATTR_PRESET_MODES",
    "DIRECTION_FORWARD",
    "DIRECTION_REVERSE",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_DECREASE_SPEED",
    "SERVICE_INCREASE_SPEED",
    "SERVICE_OSCILLATE",
    "SERVICE_SET_DIRECTION",
    "SERVICE_SET_PERCENTAGE",
    "SERVICE_SET_PRESET_MODE",
    "SERVICE_TOGGLE",
    "SERVICE_TURN_OFF",
    "SERVICE_TURN_ON",
    "STATE_OFF",
    "STATE_ON",
    "FanEntity",
    "FanEntityCapabilityAttribute",
    "FanEntityDescription",
    "FanEntityFeature",
    "FanEntityStateAttribute",
    "FanService",
    "FanServiceArgument",
    "NotValidPresetModeError",
]

# mypy: disallow-any-generics


def is_on(hass: HomeAssistant, entity_id: str) -> bool:
    """Return if the fans are on based on the statemachine."""
    entity = hass.states.get(entity_id)
    assert entity
    return entity.state == STATE_ON


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Expose fan control via statemachine and services."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[FanEntity](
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
