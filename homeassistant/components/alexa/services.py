"""Actions for the Alexa integration."""

import asyncio
from enum import StrEnum

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers.reload import async_integration_yaml_config
from homeassistant.helpers.service import async_register_admin_service

from .const import CONF_SMART_HOME, DOMAIN
from .smart_home import DATA_SMART_HOME_VIEW, SMART_HOME_SCHEMA


class AlexaService(StrEnum):
    """Actions provided by Alexa."""

    RELOAD = "reload"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the Alexa Smart Home reload action."""
    reload_lock = asyncio.Lock()
    view = hass.data[DATA_SMART_HOME_VIEW]

    async def async_reload(_call: ServiceCall) -> None:
        """Reload the YAML Smart Home configuration."""
        async with reload_lock:
            config = await async_integration_yaml_config(
                hass, DOMAIN, raise_on_failure=True, raise_on_package_error=True
            )
            alexa_config = config.get(DOMAIN) or {}
            smart_home_config = alexa_config.get(CONF_SMART_HOME)
            if CONF_SMART_HOME in alexa_config and smart_home_config is None:
                smart_home_config = SMART_HOME_SCHEMA({})
            view.smart_home_config = await view.smart_home_config.async_replace(
                smart_home_config
            )

    async_register_admin_service(hass, DOMAIN, AlexaService.RELOAD, async_reload)
