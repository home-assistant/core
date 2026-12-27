"""Component to interface with locks that can be controlled remotely."""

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
    _DEPRECATED_ATTR_CHANGED_BY as _DEPRECATED_ATTR_CHANGED_BY,
    CONF_DEFAULT_CODE,
    DATA_COMPONENT,
    DOMAIN,
    LockEntityFeature,
    LockEntityStateAttribute,
    LockService,
    LockServiceArgument,
    LockState,
)
from .entity import LockEntity, LockEntityDescription
from .services import async_setup_services

_DEPRECATED_ATTR_CODE = DeprecatedConstantEnum(LockServiceArgument.CODE, "2028.2.0")
_DEPRECATED_ATTR_CODE_FORMAT = DeprecatedConstantEnum(
    LockEntityStateAttribute.CODE_FORMAT, "2028.2.0"
)
_DEPRECATED_SERVICE_LOCK = DeprecatedConstantEnum(LockService.LOCK, "2028.2.0")
_DEPRECATED_SERVICE_OPEN = DeprecatedConstantEnum(LockService.OPEN, "2028.2.0")
_DEPRECATED_SERVICE_UNLOCK = DeprecatedConstantEnum(LockService.UNLOCK, "2028.2.0")

_LOGGER = logging.getLogger(__name__)

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=30)

MIN_TIME_BETWEEN_SCANS = timedelta(seconds=10)


__all__ = [
    "ATTR_CHANGED_BY",
    "ATTR_CODE",
    "ATTR_CODE_FORMAT",
    "CONF_DEFAULT_CODE",
    "DOMAIN",
    "ENTITY_ID_FORMAT",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_LOCK",
    "SERVICE_OPEN",
    "SERVICE_UNLOCK",
    "LockEntity",
    "LockEntityDescription",
    "LockEntityFeature",
    "LockEntityStateAttribute",
    "LockService",
    "LockServiceArgument",
    "LockState",
]

# mypy: disallow-any-generics


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Track states and offer events for locks."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[LockEntity](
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
