"""Support for Bizkaibus, Biscay (Basque Country, Spain) Bus service."""

import logging

from bizkaibus import (
    BizkaibusAPI,
    BizkaibusConnectionError,
    BizkaibusLanguages,
    BizkaibusParseError,
    BizkaibusStopNotFoundError,
)
import probatio

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
)
from homeassistant.const import CONF_NAME, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

_LOGGER = logging.getLogger(__name__)

CONF_STOP_ID = "stopid"
CONF_ROUTE = "route"

DEFAULT_NAME = "Next bus"

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_STOP_ID): cv.string,
        probatio.Required(CONF_ROUTE): cv.string,
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the Bizkaibus public transport sensor."""
    try:
        api = await BizkaibusAPI.create(
            BizkaibusLanguages.ES,
            config[CONF_STOP_ID],
            session=async_get_clientsession(hass),
        )
    except BizkaibusStopNotFoundError:
        _LOGGER.error("Bizkaibus stop %s does not exist", config[CONF_STOP_ID])
        return
    except (BizkaibusConnectionError, BizkaibusParseError) as err:
        raise PlatformNotReady from err

    async_add_entities(
        [BizkaibusSensor(api, config[CONF_ROUTE], config[CONF_NAME])], True
    )


class BizkaibusSensor(SensorEntity):
    """The class for handling the data."""

    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, api: BizkaibusAPI, route: str, name: str) -> None:
        """Initialize the sensor."""
        self._api = api
        self._route = route
        self._attr_name = name

    async def async_update(self) -> None:
        """Get the latest data from the webservice."""
        try:
            arrival = await self._api.get_next_arrivals(self._route)
        except BizkaibusConnectionError, BizkaibusParseError:
            self._attr_available = False
            return
        self._attr_available = True
        self._attr_native_value = (
            arrival.nearest_arrival.time if arrival is not None else None
        )
