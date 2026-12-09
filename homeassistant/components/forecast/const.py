"""Constants for the Forecast integration."""

from enum import StrEnum
from typing import TYPE_CHECKING, Final

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import ForecastProviderEntity

DOMAIN: Final = "forecast"
DATA_COMPONENT: HassKey[EntityComponent[ForecastProviderEntity]] = HassKey(DOMAIN)


class ForecastService(StrEnum):
    """Store keys for forecast services."""

    GET_FORECAST = "get_forecast"


class ForecastServiceArgument(StrEnum):
    """Store keys for forecast service arguments."""

    END_TIME = "end_time"
    ENTITY_ID = "entity_id"
    START_TIME = "start_time"
