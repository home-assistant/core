"""Component to interface with various sirens/chimes."""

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
    _DEPRECATED_ATTR_AVAILABLE_TONES as _DEPRECATED_ATTR_AVAILABLE_TONES,
    _DEPRECATED_ATTR_DURATION as _DEPRECATED_ATTR_DURATION,
    _DEPRECATED_ATTR_TONE as _DEPRECATED_ATTR_TONE,
    _DEPRECATED_ATTR_VOLUME_LEVEL as _DEPRECATED_ATTR_VOLUME_LEVEL,
    DATA_COMPONENT,
    DOMAIN,
    SirenEntityCapabilityAttribute,
    SirenEntityFeature,
    SirenService,
    SirenServiceArgument,
)
from .entity import SirenEntity, SirenEntityDescription
from .services import (
    TURN_ON_SCHEMA,
    SirenTurnOnServiceParameters,
    async_setup_services,
    process_turn_on_params,
)

_DEPRECATED_SERVICE_TOGGLE = DeprecatedConstantEnum(SirenService.TOGGLE, "2028.2.0")
_DEPRECATED_SERVICE_TURN_OFF = DeprecatedConstantEnum(SirenService.TURN_OFF, "2028.2.0")
_DEPRECATED_SERVICE_TURN_ON = DeprecatedConstantEnum(SirenService.TURN_ON, "2028.2.0")

_LOGGER = logging.getLogger(__name__)

PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=60)


__all__ = [
    "ATTR_AVAILABLE_TONES",
    "ATTR_DURATION",
    "ATTR_TONE",
    "ATTR_VOLUME_LEVEL",
    "DOMAIN",
    "PLATFORM_SCHEMA",
    "PLATFORM_SCHEMA_BASE",
    "SERVICE_TOGGLE",
    "SERVICE_TURN_OFF",
    "SERVICE_TURN_ON",
    "STATE_OFF",
    "STATE_ON",
    "TURN_ON_SCHEMA",
    "SirenEntity",
    "SirenEntityCapabilityAttribute",
    "SirenEntityDescription",
    "SirenEntityFeature",
    "SirenService",
    "SirenServiceArgument",
    "SirenTurnOnServiceParameters",
    "process_turn_on_params",
]

# mypy: disallow-any-generics


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up siren devices."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[SirenEntity](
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
