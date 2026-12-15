"""Component to allow setting text as platforms."""

from datetime import timedelta
from functools import partial
import logging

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
    _DEPRECATED_ATTR_MAX as _DEPRECATED_ATTR_MAX,
    _DEPRECATED_ATTR_MIN as _DEPRECATED_ATTR_MIN,
    _DEPRECATED_ATTR_PATTERN as _DEPRECATED_ATTR_PATTERN,
    _DEPRECATED_ATTR_VALUE as _DEPRECATED_ATTR_VALUE,
    _DEPRECATED_SERVICE_SET_VALUE as _DEPRECATED_SERVICE_SET_VALUE,
    DATA_COMPONENT,
    DOMAIN,
    TextEntityCapabilityAttribute,
    TextMode,
    TextService,
    TextServiceArgument,
)
from .entity import RestoreText, TextEntity, TextEntityDescription, TextExtraStoredData
from .services import async_setup_services

_DEPRECATED_ATTR_MODE = DeprecatedConstantEnum(
    TextEntityCapabilityAttribute.MODE, "2028.2.0"
)

_LOGGER = logging.getLogger(__name__)

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=30)

MIN_TIME_BETWEEN_SCANS = timedelta(seconds=10)


__all__ = [
    "ATTR_MAX",
    "ATTR_MIN",
    "ATTR_MODE",
    "ATTR_PATTERN",
    "ATTR_VALUE",
    "DOMAIN",
    "SERVICE_SET_VALUE",
    "RestoreText",
    "TextEntity",
    "TextEntityCapabilityAttribute",
    "TextEntityDescription",
    "TextExtraStoredData",
    "TextMode",
    "TextService",
    "TextServiceArgument",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Text entities."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[TextEntity](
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
