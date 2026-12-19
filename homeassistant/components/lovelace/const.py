"""Constants for Lovelace."""

from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING

import probatio

from homeassistant.const import CONF_ICON, CONF_MODE, CONF_TYPE, CONF_URL
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.typing import VolDictType
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from . import LovelaceData

DOMAIN = "lovelace"
LOVELACE_DATA: HassKey[LovelaceData] = HassKey(DOMAIN)

DEFAULT_ICON = "mdi:view-dashboard"

MODE_YAML = "yaml"
MODE_STORAGE = "storage"
MODE_AUTO = "auto-gen"

LOVELACE_CONFIG_FILE = "ui-lovelace.yaml"
CONF_ALLOW_SINGLE_WORD = "allow_single_word"
CONF_URL_PATH = "url_path"
CONF_RESOURCE_TYPE_WS = "res_type"

RESOURCE_TYPES = ["js", "css", "module", "html"]

RESOURCE_FIELDS = {
    CONF_TYPE: probatio.In(RESOURCE_TYPES),
    CONF_URL: cv.string,
}

RESOURCE_SCHEMA = probatio.Schema(RESOURCE_FIELDS)

RESOURCE_CREATE_FIELDS: VolDictType = {
    probatio.Required(CONF_RESOURCE_TYPE_WS): probatio.In(RESOURCE_TYPES),
    probatio.Required(CONF_URL): cv.string,
}

RESOURCE_UPDATE_FIELDS: VolDictType = {
    probatio.Optional(CONF_RESOURCE_TYPE_WS): probatio.In(RESOURCE_TYPES),
    probatio.Optional(CONF_URL): cv.string,
}


class LovelaceService(StrEnum):
    """Store keys for Lovelace services."""

    RELOAD_RESOURCES = "reload_resources"


RESOURCE_RELOAD_SERVICE_SCHEMA = probatio.Schema({})

CONF_RESOURCE_MODE = "resource_mode"
CONF_TITLE = "title"
CONF_REQUIRE_ADMIN = "require_admin"
CONF_SHOW_IN_SIDEBAR = "show_in_sidebar"

DASHBOARD_BASE_CREATE_FIELDS: VolDictType = {
    probatio.Optional(CONF_REQUIRE_ADMIN, default=False): cv.boolean,
    probatio.Optional(CONF_ICON): cv.icon,
    probatio.Required(CONF_TITLE): cv.string,
    probatio.Optional(CONF_SHOW_IN_SIDEBAR, default=True): cv.boolean,
}


DASHBOARD_BASE_UPDATE_FIELDS: VolDictType = {
    probatio.Optional(CONF_REQUIRE_ADMIN): cv.boolean,
    probatio.Optional(CONF_ICON): probatio.Any(cv.icon, None),
    probatio.Optional(CONF_TITLE): cv.string,
    probatio.Optional(CONF_SHOW_IN_SIDEBAR): cv.boolean,
}


STORAGE_DASHBOARD_CREATE_FIELDS: VolDictType = {
    **DASHBOARD_BASE_CREATE_FIELDS,
    probatio.Required(CONF_URL_PATH): cv.string,
    # For now we write "storage" as all modes.
    # In future we can adjust this to be other modes.
    probatio.Optional(CONF_MODE, default=MODE_STORAGE): MODE_STORAGE,
    # Set to allow adding dashboard without hyphen
    probatio.Optional(CONF_ALLOW_SINGLE_WORD): bool,
}

STORAGE_DASHBOARD_UPDATE_FIELDS: VolDictType = {
    **DASHBOARD_BASE_UPDATE_FIELDS,
    probatio.Optional(CONF_URL_PATH): probatio.All(cv.string, probatio.Length(min=1)),
    probatio.Optional(CONF_ALLOW_SINGLE_WORD): bool,
}


class ConfigNotFound(HomeAssistantError):
    """When no config available."""


_DEPRECATED_EVENT_LOVELACE_UPDATED = DeprecatedConstant(
    "lovelace_updated", "homeassistant.const.EVENT_LOVELACE_UPDATED", "2028.2.0"
)
_DEPRECATED_SERVICE_RELOAD_RESOURCES = DeprecatedConstantEnum(
    LovelaceService.RELOAD_RESOURCES, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
