"""Support for Alexa skill service end point."""

from typing import Any

import probatio

from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from . import flash_briefings, intent, services, smart_home
from .const import (
    CONF_AUDIO,
    CONF_DISPLAY_CATEGORIES,
    CONF_DISPLAY_URL,
    CONF_SMART_HOME,
    CONF_TEXT,
    CONF_TITLE,
    CONF_UID,
    DOMAIN,
)
from .smart_home import SMART_HOME_SCHEMA

CONF_FLASH_BRIEFINGS = "flash_briefings"

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: {
            CONF_FLASH_BRIEFINGS: {
                probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
                cv.string: probatio.All(
                    probatio.EnsureList(),
                    [
                        {
                            probatio.Optional(CONF_UID): cv.string,
                            probatio.Required(CONF_TITLE): cv.template,
                            probatio.Optional(CONF_AUDIO): cv.template,
                            probatio.Required(CONF_TEXT, default=""): cv.template,
                            probatio.Optional(CONF_DISPLAY_URL): cv.template,
                        }
                    ],
                ),
            },
            # probatio.Optional here would mean we couldn't distinguish between an empty
            # smart_home: and none at all.
            CONF_SMART_HOME: probatio.Any(SMART_HOME_SCHEMA, None),
        }
    },
    extra=probatio.ALLOW_EXTRA,
)

__all__ = [
    "CONF_DISPLAY_CATEGORIES",
    "DOMAIN",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Activate the Alexa component."""
    if DOMAIN not in config:
        return True

    config = config[DOMAIN]

    intent.async_setup(hass)

    if flash_briefings_config := config.get(CONF_FLASH_BRIEFINGS):
        flash_briefings.async_setup(hass, flash_briefings_config)

    # smart_home being absent is not the same as smart_home being None
    if CONF_SMART_HOME in config:
        smart_home_config: dict[str, Any] | None = config[CONF_SMART_HOME]
        smart_home_config = smart_home_config or SMART_HOME_SCHEMA({})
        await smart_home.async_setup(hass, smart_home_config)
        services.async_setup_services(hass)

    return True
