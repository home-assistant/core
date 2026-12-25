"""Support for De Lijn (Flemish public transport) information."""

from datetime import UTC, datetime
import logging
from typing import Any

import probatio
from pydelijn import DeLijnClient, DeLijnError, Passage

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

ATTRIBUTION = "Data provided by data.delijn.be"

CONF_NEXT_DEPARTURE = "next_departure"
CONF_STOP_ID = "stop_id"
CONF_NUMBER_OF_DEPARTURES = "number_of_departures"

DEFAULT_NAME = "De Lijn"

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): cv.string,
        probatio.Required(CONF_NEXT_DEPARTURE): [
            {
                probatio.Required(CONF_STOP_ID): cv.string,
                probatio.Optional(
                    CONF_NUMBER_OF_DEPARTURES, default=5
                ): cv.positive_int,
            }
        ],
    }
)

AUTO_ATTRIBUTES = (
    "line_number_public",
    "line_transport_type",
    "final_destination",
    "due_at_schedule",
    "due_at_realtime",
    "is_realtime",
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Create the sensor."""
    client = DeLijnClient(config[CONF_API_KEY], async_get_clientsession(hass))

    async_add_entities(
        (
            DeLijnPublicTransportSensor(
                client,
                nextpassage[CONF_STOP_ID],
                nextpassage[CONF_NUMBER_OF_DEPARTURES],
            )
            for nextpassage in config[CONF_NEXT_DEPARTURE]
        ),
        True,
    )


def _utc_isoformat(value: datetime | None) -> str | None:
    """Format a datetime as an ISO string in UTC."""
    return value.astimezone(UTC).isoformat() if value is not None else None


def _hex_without_hash(value: str | None) -> str | None:
    """Strip the leading hash from a hex colour."""
    return value.removeprefix("#") if value is not None else None


def _passage_to_dict(index: int, passage: Passage, now: datetime) -> dict[str, Any]:
    """Convert a passage to the attribute dict exposed by the sensor."""
    line = passage.line
    due_at = passage.due_at
    return {
        "passage": index,
        "line_number": int(line.number) if line.number.isdigit() else line.number,
        "direction": passage.direction,
        "final_destination": passage.destination,
        "due_at_schedule": _utc_isoformat(passage.due_at_schedule),
        "due_at_realtime": _utc_isoformat(passage.due_at_realtime),
        "due_in_min": int((due_at - now).total_seconds() / 60) if due_at else None,
        "is_realtime": passage.is_realtime,
        "cancelled": passage.cancelled,
        "line_number_public": line.public_number,
        "line_desc": line.description,
        "line_transport_type": (
            line.transport_type.upper() if line.transport_type is not None else None
        ),
        "line_number_colourFront": line.colour_front_code,
        "line_number_colourFrontHex": _hex_without_hash(line.colour_front_hex),
        "line_number_colourBack": line.colour_back_code,
        "line_number_colourBackHex": _hex_without_hash(line.colour_back_hex),
        "line_number_colourFrontBorder": line.colour_front_border_code,
        "line_number_colourFrontBorderHex": _hex_without_hash(
            line.colour_front_border_hex
        ),
        "line_number_colourBackBorder": line.colour_back_border_code,
        "line_number_colourBackBorderHex": _hex_without_hash(
            line.colour_back_border_hex
        ),
    }


class DeLijnPublicTransportSensor(SensorEntity):
    """Representation of a De Lijn stop sensor."""

    _attr_attribution = ATTRIBUTION
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:bus"

    def __init__(
        self, client: DeLijnClient, stop_id: str, number_of_departures: int
    ) -> None:
        """Initialize the sensor."""
        self._client = client
        self._stop_id = stop_id
        self._number_of_departures = number_of_departures
        self._attr_name = None
        self._attr_extra_state_attributes = {}

    async def async_update(self) -> None:
        """Get the latest data from the De Lijn API."""
        try:
            passages = await self._client.get_passages(
                self._stop_id, self._number_of_departures
            )
            if self._attr_name is None:
                stop = await self._client.get_stop(self._stop_id)
                self._attr_name = f"{stop.name}, {stop.municipality}"
        except DeLijnError as err:
            self._attr_available = False
            _LOGGER.error("De Lijn error for stop %s: %s", self._stop_id, err)
            return

        self._attr_extra_state_attributes["stopname"] = self._attr_name

        if not passages:
            self._attr_available = False
            return

        now = dt_util.utcnow()
        next_passages = [
            _passage_to_dict(index, passage, now)
            for index, passage in enumerate(passages[: self._number_of_departures])
        ]
        first = next_passages[0]
        self._attr_native_value = passages[0].due_at

        for key in AUTO_ATTRIBUTES:
            self._attr_extra_state_attributes[key] = first[key]
        self._attr_extra_state_attributes["next_passages"] = next_passages

        self._attr_available = True
