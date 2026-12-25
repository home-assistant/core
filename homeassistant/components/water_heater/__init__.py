"""Support for water heater devices."""

from datetime import timedelta
from functools import partial
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.typing import ConfigType

from .const import (
    _DEPRECATED_ATTR_AWAY_MODE as _DEPRECATED_ATTR_AWAY_MODE,
    _DEPRECATED_ATTR_OPERATION_MODE as _DEPRECATED_ATTR_OPERATION_MODE,
    _DEPRECATED_SERVICE_SET_AWAY_MODE as _DEPRECATED_SERVICE_SET_AWAY_MODE,
    _DEPRECATED_SERVICE_SET_OPERATION_MODE as _DEPRECATED_SERVICE_SET_OPERATION_MODE,
    _DEPRECATED_SERVICE_SET_TEMPERATURE as _DEPRECATED_SERVICE_SET_TEMPERATURE,
    DATA_COMPONENT,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DOMAIN,
    WaterHeaterCapabilityAttribute,
    WaterHeaterEntityFeature,
    WaterHeaterService,
    WaterHeaterServiceArgument,
    WaterHeaterStateAttribute,
)
from .entity import WaterHeaterEntity, WaterHeaterEntityDescription
from .services import async_setup_services

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=60)


STATE_ECO = "eco"
STATE_ELECTRIC = "electric"
STATE_PERFORMANCE = "performance"
STATE_HIGH_DEMAND = "high_demand"
STATE_HEAT_PUMP = "heat_pump"
STATE_GAS = "gas"


_DEPRECATED_ATTR_CURRENT_TEMPERATURE = DeprecatedConstantEnum(
    WaterHeaterStateAttribute.CURRENT_TEMPERATURE, "2028.2.0"
)
_DEPRECATED_ATTR_MAX_TEMP = DeprecatedConstantEnum(
    WaterHeaterCapabilityAttribute.MAX_TEMP, "2028.2.0"
)
_DEPRECATED_ATTR_MIN_TEMP = DeprecatedConstantEnum(
    WaterHeaterCapabilityAttribute.MIN_TEMP, "2028.2.0"
)
_DEPRECATED_ATTR_OPERATION_LIST = DeprecatedConstantEnum(
    WaterHeaterCapabilityAttribute.OPERATION_LIST, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET_TEMP_HIGH = DeprecatedConstantEnum(
    WaterHeaterStateAttribute.TARGET_TEMP_HIGH, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET_TEMP_LOW = DeprecatedConstantEnum(
    WaterHeaterStateAttribute.TARGET_TEMP_LOW, "2028.2.0"
)
_DEPRECATED_ATTR_TARGET_TEMP_STEP = DeprecatedConstantEnum(
    WaterHeaterCapabilityAttribute.TARGET_TEMP_STEP, "2028.2.0"
)
_DEPRECATED_ATTR_TEMPERATURE = DeprecatedConstant(
    WaterHeaterServiceArgument.TEMPERATURE,
    "WaterHeaterServiceArgument.TEMPERATURE or WaterHeaterStateAttribute.TARGET_TEMPERATURE",
    "2028.2.0",
)
_DEPRECATED_SERVICE_TURN_OFF = DeprecatedConstantEnum(
    WaterHeaterService.TURN_OFF, "2028.2.0"
)
_DEPRECATED_SERVICE_TURN_ON = DeprecatedConstantEnum(
    WaterHeaterService.TURN_ON, "2028.2.0"
)


_LOGGER = logging.getLogger(__name__)


__all__ = [
    "ATTR_AWAY_MODE",
    "ATTR_CURRENT_TEMPERATURE",
    "ATTR_MAX_TEMP",
    "ATTR_MIN_TEMP",
    "ATTR_OPERATION_LIST",
    "ATTR_OPERATION_MODE",
    "ATTR_TARGET_TEMP_HIGH",
    "ATTR_TARGET_TEMP_LOW",
    "ATTR_TARGET_TEMP_STEP",
    "ATTR_TEMPERATURE",
    "DEFAULT_MAX_TEMP",
    "DEFAULT_MIN_TEMP",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_SET_AWAY_MODE",
    "SERVICE_SET_OPERATION_MODE",
    "SERVICE_SET_TEMPERATURE",
    "SERVICE_TURN_OFF",
    "SERVICE_TURN_ON",
    "STATE_ECO",
    "STATE_ELECTRIC",
    "STATE_GAS",
    "STATE_HEAT_PUMP",
    "STATE_HIGH_DEMAND",
    "STATE_OFF",
    "STATE_ON",
    "STATE_PERFORMANCE",
    "WaterHeaterCapabilityAttribute",
    "WaterHeaterEntity",
    "WaterHeaterEntityDescription",
    "WaterHeaterEntityFeature",
    "WaterHeaterService",
    "WaterHeaterServiceArgument",
    "WaterHeaterStateAttribute",
]

# mypy: disallow-any-generics


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up water_heater devices."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[WaterHeaterEntity](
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
