"""Config flow for the Home Assistant iOS integration."""

from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class IOSFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Home Assistant iOS."""

    VERSION = 1
