"""Actions for Xiaomi Weather."""

from enum import StrEnum

from homeassistant.components.weather import DOMAIN as WEATHER_DOMAIN
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.helpers import service

from .const import DOMAIN


class XiaomiWeatherService(StrEnum):
    """Xiaomi Weather actions."""

    GET_ALERTS = "get_alerts"
    GET_AIR_QUALITY_FORECAST = "get_air_quality_forecast"
    GET_MINUTE_FORECAST = "get_minute_forecast"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register actions targeting Xiaomi Weather entities."""
    for action in XiaomiWeatherService:
        service.async_register_platform_entity_service(
            hass,
            DOMAIN,
            action,
            entity_domain=WEATHER_DOMAIN,
            schema=None,
            func=f"async_{action}",
            supports_response=SupportsResponse.ONLY,
        )
