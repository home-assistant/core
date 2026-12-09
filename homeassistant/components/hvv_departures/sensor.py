"""Sensor platform for hvv."""

from datetime import timedelta
import logging
from typing import Any

from aiohttp import ClientConnectorError, ClientSession
from pygti.exceptions import GTIError, GTIUnauthorizedError
from pygti.models import DLRequest, GTITime, SDName, SDNameType

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import ATTR_ID, CONF_OFFSET
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import Throttle
from homeassistant.util.dt import get_time_zone, utcnow

from .const import (
    ATTRIBUTION,
    CONF_FILTER,
    CONF_REAL_TIME,
    CONF_STATION,
    DOMAIN,
    MANUFACTURER,
)
from .hub import GTIHub, HVVConfigEntry

MIN_TIME_BETWEEN_UPDATES = timedelta(minutes=1)
MAX_LIST = 20
MAX_TIME_OFFSET = 360

ATTR_DEPARTURE = "departure"
ATTR_LINE = "line"
ATTR_ORIGIN = "origin"
ATTR_DIRECTION = "direction"
ATTR_TYPE = "type"
ATTR_DELAY = "delay"
ATTR_NEXT = "next"
ATTR_CANCELLED = "cancelled"
ATTR_EXTRA = "extra"

PARALLEL_UPDATES = 0
BERLIN_TIME_ZONE = get_time_zone("Europe/Berlin")

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HVVConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor platform."""
    hub = config_entry.runtime_data

    session = aiohttp_client.async_get_clientsession(hass)

    sensor = HVVDepartureSensor(hass, config_entry, session, hub)
    async_add_entities([sensor], True)


class HVVDepartureSensor(SensorEntity):
    """HVVDepartureSensor class."""

    _attr_attribution = ATTRIBUTION
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "departures"
    _attr_has_entity_name = True
    _attr_available = False

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: HVVConfigEntry,
        session: ClientSession,
        hub: GTIHub,
    ) -> None:
        """Initialize."""
        self.config_entry = config_entry
        self.station_name = self.config_entry.data[CONF_STATION]["name"]
        self._last_error: type[Exception] | Exception | None = None
        self._attr_extra_state_attributes = {}

        self.gti = hub.gti

        station_id = config_entry.data[CONF_STATION]["id"]
        station_type = config_entry.data[CONF_STATION]["type"]
        self._attr_unique_id = f"{config_entry.entry_id}-{station_id}-{station_type}"
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={
                (  # type: ignore[arg-type]
                    DOMAIN,
                    config_entry.entry_id,
                    config_entry.data[CONF_STATION]["id"],
                    config_entry.data[CONF_STATION]["type"],
                )
            },
            manufacturer=MANUFACTURER,
            name=config_entry.data[CONF_STATION]["name"],
        )

    @Throttle(MIN_TIME_BETWEEN_UPDATES)
    async def async_update(self, **kwargs: Any) -> None:
        """Update the sensor."""
        departure_time = utcnow() + timedelta(
            minutes=self.config_entry.options.get(CONF_OFFSET, 0)
        )

        departure_time_tz_berlin = departure_time.astimezone(BERLIN_TIME_ZONE)

        station = self.config_entry.data[CONF_STATION]

        request = DLRequest(
            station=SDName(id=station["id"], type=SDNameType(station["type"])),
            time=GTITime(
                date=departure_time_tz_berlin.strftime("%d.%m.%Y"),
                time=departure_time_tz_berlin.strftime("%H:%M"),
            ),
            maxList=MAX_LIST,
            maxTimeOffset=MAX_TIME_OFFSET,
            useRealtime=self.config_entry.options.get(CONF_REAL_TIME, False),
            filter=self.config_entry.options.get(CONF_FILTER),
        )

        try:
            data = await self.gti.departureList(request)
        except GTIUnauthorizedError as error:
            if self._last_error != GTIUnauthorizedError:
                _LOGGER.error("Authentication failed: %r", error)
                self._last_error = GTIUnauthorizedError
            self._attr_available = False
            return
        except GTIError as error:
            if self._last_error != GTIError:
                _LOGGER.warning("GTI API error: %r", error)
                self._last_error = GTIError
            self._attr_available = False
            return
        except ClientConnectorError as error:
            if self._last_error != ClientConnectorError:
                _LOGGER.warning("Network unavailable: %r", error)
                self._last_error = ClientConnectorError
            self._attr_available = False
            return
        # pylint: disable-next=home-assistant-broad-exception-caught
        except Exception as error:  # noqa: BLE001
            if self._last_error != error:
                _LOGGER.error("Error occurred while fetching data: %r", error)
                self._last_error = error
            self._attr_available = False
            return

        if not data.departures:
            self._attr_available = False
            return

        if self._last_error == ClientConnectorError:
            _LOGGER.debug("Network available again")

        self._last_error = None

        departure = data.departures[0]
        line = departure.line
        delay = departure.delay if departure.delay is not None else 0
        cancelled = departure.cancelled if departure.cancelled is not None else False
        extra = departure.extra if departure.extra is not None else False
        self._attr_available = True
        self._attr_native_value = (
            departure_time
            + timedelta(
                minutes=departure.timeOffset if departure.timeOffset is not None else 0
            )
            + timedelta(seconds=delay)
        )

        self._attr_extra_state_attributes.update(
            {
                ATTR_LINE: line.name,
                ATTR_ORIGIN: line.origin,
                ATTR_DIRECTION: line.direction,
                ATTR_TYPE: line.type.shortInfo,
                ATTR_ID: line.id,
                ATTR_DELAY: delay,
                ATTR_CANCELLED: cancelled,
                ATTR_EXTRA: extra,
            }
        )

        departures = []
        for departure in data.departures:
            line = departure.line
            delay = departure.delay if departure.delay is not None else 0
            cancelled = (
                departure.cancelled if departure.cancelled is not None else False
            )
            extra = departure.extra if departure.extra is not None else False
            departures.append(
                {
                    ATTR_DEPARTURE: departure_time
                    + timedelta(
                        minutes=departure.timeOffset
                        if departure.timeOffset is not None
                        else 0
                    )
                    + timedelta(seconds=delay),
                    ATTR_LINE: line.name,
                    ATTR_ORIGIN: line.origin,
                    ATTR_DIRECTION: line.direction,
                    ATTR_TYPE: line.type.shortInfo,
                    ATTR_ID: line.id,
                    ATTR_DELAY: delay,
                    ATTR_CANCELLED: cancelled,
                    ATTR_EXTRA: extra,
                }
            )
        self._attr_extra_state_attributes[ATTR_NEXT] = departures
