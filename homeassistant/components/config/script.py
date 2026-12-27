"""Provide configuration endpoints for scripts."""

from homeassistant.components import script
from homeassistant.core import HomeAssistant, callback

from .view import EditConfigView


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Set up the script config API."""
    hass.http.register_view(
        EditConfigView(
            script.DOMAIN, script.async_get_config_editor(hass), structured_errors=True
        )
    )
    return True
