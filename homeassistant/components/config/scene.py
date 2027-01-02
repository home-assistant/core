"""Provide configuration endpoints for scenes."""

from homeassistant.components import scene
from homeassistant.core import HomeAssistant, callback

from .view import EditConfigView


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Set up the scene config API."""
    hass.http.register_view(
        EditConfigView(scene.DOMAIN, scene.async_get_config_editor(hass))
    )
    return True
