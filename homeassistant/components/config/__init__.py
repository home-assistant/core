"""Component to configure Home Assistant via an API."""

from typing import Any

from homeassistant.components import frontend
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import EventComponentLoaded

from . import (
    area_registry,
    auth,
    auth_provider_homeassistant,
    automation,
    category_registry,
    config_entries,
    core,
    device_registry,
    entity_registry,
    floor_registry,
    label_registry,
    scene,
    script,
)
from .const import DOMAIN
from .view import DATA_EDIT_CONFIG_VIEWS, BaseEditConfigView

SECTIONS = (
    area_registry,
    auth,
    auth_provider_homeassistant,
    automation,
    category_registry,
    config_entries,
    core,
    device_registry,
    entity_registry,
    floor_registry,
    label_registry,
    script,
    scene,
)


CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

__all__ = [
    "DOMAIN",
    "BaseEditConfigView",
    "async_get_edit_config_view",
]


@callback
def async_get_edit_config_view(
    hass: HomeAssistant, component: str
) -> BaseEditConfigView[Any] | None:
    """Return the view which edits the stored configs of a component.

    Returns None if the configs of the component cannot be edited.
    """
    return hass.data.get(DATA_EDIT_CONFIG_VIEWS, {}).get(component)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the config component."""
    frontend.async_register_built_in_panel(
        hass, "config", "config", "mdi:cog", require_admin=True
    )

    for panel in SECTIONS:
        if panel.async_setup(hass):
            name = panel.__name__.split(".")[-1]
            key = f"{DOMAIN}.{name}"
            hass.bus.async_fire(
                EVENT_COMPONENT_LOADED, EventComponentLoaded(component=key)
            )

    return True
