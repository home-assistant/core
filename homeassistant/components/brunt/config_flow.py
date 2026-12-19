"""Config flow for brunt integration."""

from homeassistant.config_entries import ConfigFlow

from . import DOMAIN


class BruntConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Brunt."""

    VERSION = 1
