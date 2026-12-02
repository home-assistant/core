"""Services for FRITZ!Box SmartHome integration."""

from enum import StrEnum

import probatio

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import service

from .const import DOMAIN


class FritzboxService(StrEnum):
    """Fritzbox services."""

    SET_WINDOW_OPEN = "set_window_open"
    SET_WINDOW_CLOSE = "set_window_close"


class FritzboxServiceArgument(StrEnum):
    """Fritzbox services arguments."""

    DURATION = "duration"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Actions setup handler."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        FritzboxService.SET_WINDOW_OPEN,
        entity_domain=Platform.CLIMATE,
        schema={
            probatio.Required(FritzboxServiceArgument.DURATION): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=24 * 60 * 60)
            )
        },
        func="async_set_window_open",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        FritzboxService.SET_WINDOW_CLOSE,
        entity_domain=Platform.CLIMATE,
        schema=None,
        func="async_set_window_close",
    )
