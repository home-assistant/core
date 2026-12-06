"""Constants for the Forecast integration."""

from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import ForecastProviderEntity
    from .helpers import ForecastSubscriptions

DOMAIN: Final = "forecast"
DATA_COMPONENT: HassKey[EntityComponent[ForecastProviderEntity[Any]]] = HassKey(DOMAIN)
DATA_SUBSCRIPTIONS: HassKey[ForecastSubscriptions] = HassKey(f"{DOMAIN}_subscriptions")


class ForecastService(StrEnum):
    """Store keys for forecast services."""

    GET_FORECAST = "get_forecast"


class ForecastServiceArgument(StrEnum):
    """Store keys for forecast service arguments."""

    END_TIME = "end_time"
    ENTITY_ID = "entity_id"
    PROVIDER = "provider"
    START_TIME = "start_time"
