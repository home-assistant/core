"""Provide configuration endpoints for automations."""

from homeassistant.components import automation
from homeassistant.core import HomeAssistant, callback

from .view import EditConfigView


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Set up the automation config API."""
    hass.http.register_view(
        EditConfigView(
            automation.DOMAIN,
            automation.async_get_config_editor(hass),
            structured_errors=True,
        )
    )
    return True
