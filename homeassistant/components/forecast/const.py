"""Constants for the Forecast integration."""

from typing import TYPE_CHECKING, Final

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import ForecastProviderEntity

DOMAIN: Final = "forecast"
DATA_COMPONENT: HassKey[EntityComponent[ForecastProviderEntity]] = HassKey(DOMAIN)
