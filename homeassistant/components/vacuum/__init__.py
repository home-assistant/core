"""Support for vacuum cleaner robots (botvacs)."""

from datetime import timedelta
from functools import partial
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    SERVICE_TOGGLE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_ON,
)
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
    _DEPRECATED_ATTR_FAN_SPEED as _DEPRECATED_ATTR_FAN_SPEED,
    _DEPRECATED_ATTR_PARAMS as _DEPRECATED_ATTR_PARAMS,
    _DEPRECATED_SERVICE_CLEAN_AREA as _DEPRECATED_SERVICE_CLEAN_AREA,
    _DEPRECATED_SERVICE_CLEAN_SPOT as _DEPRECATED_SERVICE_CLEAN_SPOT,
    _DEPRECATED_SERVICE_LOCATE as _DEPRECATED_SERVICE_LOCATE,
    _DEPRECATED_SERVICE_PAUSE as _DEPRECATED_SERVICE_PAUSE,
    _DEPRECATED_SERVICE_RETURN_TO_BASE as _DEPRECATED_SERVICE_RETURN_TO_BASE,
    _DEPRECATED_SERVICE_SEND_COMMAND as _DEPRECATED_SERVICE_SEND_COMMAND,
    _DEPRECATED_SERVICE_SET_FAN_SPEED as _DEPRECATED_SERVICE_SET_FAN_SPEED,
    _DEPRECATED_SERVICE_START as _DEPRECATED_SERVICE_START,
    _DEPRECATED_SERVICE_STOP as _DEPRECATED_SERVICE_STOP,
    DATA_COMPONENT,
    DOMAIN,
    VacuumActivity,
    VacuumEntityCapabilityAttribute,
    VacuumEntityFeature,
    VacuumEntityStateAttribute,
    VacuumService,
    VacuumServiceArgument,
)
from .entity import Segment, StateVacuumEntity, StateVacuumEntityDescription
from .room_settings import (
    RoomSetting,
    RoomSettingOption,
    RoomSettings,
    RoomSettingValue,
)
from .services import async_setup_services
from .websocket import async_register_websocket_handlers

_LOGGER = logging.getLogger(__name__)

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=20)

ATTR_CLEANED_AREA = "cleaned_area"
ATTR_STATUS = "status"

_DEPRECATED_ATTR_COMMAND = DeprecatedConstantEnum(
    VacuumServiceArgument.COMMAND, "2028.2.0"
)
_DEPRECATED_ATTR_FAN_SPEED_LIST = DeprecatedConstantEnum(
    VacuumEntityCapabilityAttribute.FAN_SPEED_LIST, "2028.2.0"
)

DEFAULT_NAME = "Vacuum cleaner robot"


__all__ = [
    "ATTR_CLEANED_AREA",
    "ATTR_COMMAND",
    "ATTR_FAN_SPEED",
    "ATTR_FAN_SPEED_LIST",
    "ATTR_PARAMS",
    "ATTR_STATUS",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_CLEAN_AREA",
    "SERVICE_CLEAN_SPOT",
    "SERVICE_LOCATE",
    "SERVICE_PAUSE",
    "SERVICE_RETURN_TO_BASE",
    "SERVICE_SEND_COMMAND",
    "SERVICE_SET_FAN_SPEED",
    "SERVICE_START",
    "SERVICE_STOP",
    "SERVICE_TOGGLE",
    "SERVICE_TURN_OFF",
    "SERVICE_TURN_ON",
    "RoomSetting",
    "RoomSettingOption",
    "RoomSettingValue",
    "RoomSettings",
    "Segment",
    "StateVacuumEntity",
    "StateVacuumEntityDescription",
    "VacuumActivity",
    "VacuumEntityCapabilityAttribute",
    "VacuumEntityFeature",
    "VacuumEntityStateAttribute",
    "VacuumService",
    "VacuumServiceArgument",
]

# mypy: disallow-any-generics


def is_on(hass: HomeAssistant, entity_id: str) -> bool:
    """Return if the vacuum is on based on the statemachine."""
    return hass.states.is_state(entity_id, STATE_ON)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the vacuum component."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[StateVacuumEntity](
        _LOGGER, DOMAIN, hass, SCAN_INTERVAL
    )

    await component.async_setup(config)

    async_register_websocket_handlers(hass)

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
