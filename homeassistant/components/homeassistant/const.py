"""Constants for the Homeassistant integration."""

from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING

from homeassistant import core as ha
from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .exposed_entities import ExposedEntities

DOMAIN = ha.DOMAIN

CONTAINER_CORE_UPDATE_UNIQUE_ID = "home_assistant_core_container_update"

DATA_EXPOSED_ENTITIES: HassKey[ExposedEntities] = HassKey(f"{DOMAIN}.exposed_entities")
DATA_STOP_HANDLER = f"{DOMAIN}.stop_handler"


class HomeAssistantService(StrEnum):
    """Store keys for Home Assistant services."""

    CHECK_CONFIG = "check_config"
    RELOAD_ALL = "reload_all"
    RELOAD_CONFIG_ENTRY = "reload_config_entry"
    RELOAD_CORE_CONFIG = "reload_core_config"
    RELOAD_CUSTOM_TEMPLATES = "reload_custom_templates"
    RESTART = "restart"
    SAVE_PERSISTENT_STATES = "save_persistent_states"
    SET_LOCATION = "set_location"
    STOP = "stop"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"
    UPDATE_ENTITY = "update_entity"


class HomeAssistantServiceArgument(StrEnum):
    """Store keys for Home Assistant service arguments."""

    ELEVATION = "elevation"
    ENTRY_ID = "entry_id"
    LATITUDE = "latitude"
    LONGITUDE = "longitude"
    SAFE_MODE = "safe_mode"


_DEPRECATED_SERVICE_HOMEASSISTANT_STOP = DeprecatedConstantEnum(
    HomeAssistantService.STOP, "2028.2.0"
)
_DEPRECATED_SERVICE_HOMEASSISTANT_RESTART = DeprecatedConstantEnum(
    HomeAssistantService.RESTART, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
