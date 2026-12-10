"""Support to interface with universal remote control devices."""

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
    _DEPRECATED_ATTR_ACTIVITY as _DEPRECATED_ATTR_ACTIVITY,
    _DEPRECATED_ATTR_ACTIVITY_LIST as _DEPRECATED_ATTR_ACTIVITY_LIST,
    _DEPRECATED_ATTR_ALTERNATIVE as _DEPRECATED_ATTR_ALTERNATIVE,
    _DEPRECATED_ATTR_COMMAND_TYPE as _DEPRECATED_ATTR_COMMAND_TYPE,
    _DEPRECATED_ATTR_CURRENT_ACTIVITY as _DEPRECATED_ATTR_CURRENT_ACTIVITY,
    _DEPRECATED_ATTR_DELAY_SECS as _DEPRECATED_ATTR_DELAY_SECS,
    _DEPRECATED_ATTR_DEVICE as _DEPRECATED_ATTR_DEVICE,
    _DEPRECATED_ATTR_HOLD_SECS as _DEPRECATED_ATTR_HOLD_SECS,
    _DEPRECATED_ATTR_NUM_REPEATS as _DEPRECATED_ATTR_NUM_REPEATS,
    _DEPRECATED_ATTR_TIMEOUT as _DEPRECATED_ATTR_TIMEOUT,
    _DEPRECATED_SERVICE_DELETE_COMMAND as _DEPRECATED_SERVICE_DELETE_COMMAND,
    _DEPRECATED_SERVICE_LEARN_COMMAND as _DEPRECATED_SERVICE_LEARN_COMMAND,
    _DEPRECATED_SERVICE_SEND_COMMAND as _DEPRECATED_SERVICE_SEND_COMMAND,
    DATA_COMPONENT,
    DEFAULT_DELAY_SECS,
    DEFAULT_HOLD_SECS,
    DEFAULT_NUM_REPEATS,
    DOMAIN,
    SERVICE_SYNC,
    RemoteEntityFeature,
    RemoteEntityStateAttribute,
    RemoteService,
    RemoteServiceArgument,
)
from .entity import RemoteEntity, RemoteEntityDescription
from .services import async_setup_services

_DEPRECATED_ATTR_COMMAND = DeprecatedConstantEnum(
    RemoteServiceArgument.COMMAND, "2028.2.0"
)
_DEPRECATED_SERVICE_TOGGLE = DeprecatedConstantEnum(RemoteService.TOGGLE, "2028.2.0")
_DEPRECATED_SERVICE_TURN_OFF = DeprecatedConstantEnum(
    RemoteService.TURN_OFF, "2028.2.0"
)
_DEPRECATED_SERVICE_TURN_ON = DeprecatedConstantEnum(RemoteService.TURN_ON, "2028.2.0")

_LOGGER = logging.getLogger(__name__)

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=30)

MIN_TIME_BETWEEN_SCANS = timedelta(seconds=10)

__all__ = [
    "ATTR_ACTIVITY",
    "ATTR_ACTIVITY_LIST",
    "ATTR_ALTERNATIVE",
    "ATTR_COMMAND",
    "ATTR_COMMAND_TYPE",
    "ATTR_CURRENT_ACTIVITY",
    "ATTR_DELAY_SECS",
    "ATTR_DEVICE",
    "ATTR_HOLD_SECS",
    "ATTR_NUM_REPEATS",
    "ATTR_TIMEOUT",
    "DEFAULT_DELAY_SECS",
    "DEFAULT_HOLD_SECS",
    "DEFAULT_NUM_REPEATS",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_DELETE_COMMAND",
    "SERVICE_LEARN_COMMAND",
    "SERVICE_SEND_COMMAND",
    "SERVICE_SYNC",
    "SERVICE_TOGGLE",
    "SERVICE_TURN_OFF",
    "SERVICE_TURN_ON",
    "STATE_OFF",
    "STATE_ON",
    "RemoteEntity",
    "RemoteEntityDescription",
    "RemoteEntityFeature",
    "RemoteEntityStateAttribute",
    "RemoteService",
    "RemoteServiceArgument",
]


def is_on(hass: HomeAssistant, entity_id: str) -> bool:
    """Return if the remote is on based on the statemachine."""
    return hass.states.is_state(entity_id, STATE_ON)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Track states and offer events for remotes."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[RemoteEntity](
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
