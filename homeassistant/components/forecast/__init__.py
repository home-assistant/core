"""Integration to provide forecasts for sensors."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.typing import ConfigType

from .const import DATA_COMPONENT, DOMAIN, ForecastService, ForecastServiceArgument
from .entity import ForecastProviderEntity
from .helpers import async_get_forecast, async_has_forecast
from .models import (
    Forecast,
    ForecastPoint,
    ForecastSeries,
    ForecastUnavailableError,
    NoForecastError,
)
from .services import async_setup_services

__all__ = [
    "DATA_COMPONENT",
    "DOMAIN",
    "Forecast",
    "ForecastPoint",
    "ForecastProviderEntity",
    "ForecastSeries",
    "ForecastService",
    "ForecastServiceArgument",
    "ForecastUnavailableError",
    "NoForecastError",
    "async_get_forecast",
    "async_has_forecast",
]

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the forecast domain."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[ForecastProviderEntity](
        _LOGGER, DOMAIN, hass
    )
    await component.async_setup(config)
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""
    if not await hass.data[DATA_COMPONENT].async_setup_entry(entry):
        raise ConfigEntryError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="platform_setup_failed",
            translation_placeholders={"platform": entry.domain, "domain": DOMAIN},
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.data[DATA_COMPONENT].async_unload_entry(entry)
