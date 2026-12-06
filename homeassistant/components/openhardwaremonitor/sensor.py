"""Support for Open Hardware Monitor Sensor Platform."""

from datetime import timedelta
import logging

import probatio
from pyopenhwmon import OHMClient, OHMError, Sensor

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import Throttle

_LOGGER = logging.getLogger(__name__)

STATE_MIN_VALUE = "minimal_value"
STATE_MAX_VALUE = "maximum_value"

MIN_TIME_BETWEEN_UPDATES = timedelta(seconds=15)
SCAN_INTERVAL = timedelta(seconds=30)

PARALLEL_UPDATES = 1

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Optional(CONF_PORT, default=8085): probatio.Port(),
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the Open Hardware Monitor platform."""
    data = OpenHardwareMonitorData(hass, config[CONF_HOST], config[CONF_PORT])
    try:
        await data.async_initialize()
    except OHMError as err:
        if err.transient:
            raise PlatformNotReady from err
        raise
    async_add_entities(data.devices)


class OpenHardwareMonitorDevice(SensorEntity):
    """Device used to display information from OpenHardwareMonitor."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, data: OpenHardwareMonitorData, sensor: Sensor) -> None:
        """Initialize an OpenHardwareMonitor sensor."""
        self._data = data
        self._path = sensor.path
        self._attr_name = " ".join(sensor.name_path)
        self._apply_sensor(sensor)

    def _apply_sensor(self, sensor: Sensor | None) -> None:
        """Apply the latest sensor reading to the entity."""
        if sensor is None:
            self._attr_native_value = None
            self._attr_native_unit_of_measurement = None
            self._attr_extra_state_attributes = {}
            return
        parts = sensor.name_path
        self._attr_native_value = sensor.value
        self._attr_native_unit_of_measurement = sensor.unit
        self._attr_extra_state_attributes = {
            "name": sensor.name,
            STATE_MIN_VALUE: (
                str(sensor.min_value) if sensor.min_value is not None else None
            ),
            STATE_MAX_VALUE: (
                str(sensor.max_value) if sensor.max_value is not None else None
            ),
            **{f"level_{i}": part for i, part in enumerate(parts[:-1])},
        }

    async def async_update(self) -> None:
        """Update the device from a new data snapshot."""
        await self._data.async_refresh()
        self._apply_sensor(self._data.get_sensor(self._path))


class OpenHardwareMonitorData:
    """Class used to pull data from OHM and create sensors."""

    def __init__(self, hass: HomeAssistant, host: str, port: int) -> None:
        """Initialize the Open Hardware Monitor data-handler."""
        self._client = OHMClient(
            host, port=port, session=async_get_clientsession(hass), timeout=30.0
        )
        self._sensors: dict[tuple[int, ...], Sensor] = {}
        self.devices: list[OpenHardwareMonitorDevice] = []

    async def async_initialize(self) -> None:
        """Fetch initial data and create the sensor entities."""
        await self.async_refresh()
        self.devices = [
            OpenHardwareMonitorDevice(self, sensor) for sensor in self._sensors.values()
        ]

    @Throttle(MIN_TIME_BETWEEN_UPDATES)
    async def async_refresh(self) -> None:
        """Download and parse data from OHM, keeping last-good data on transient errors."""
        try:
            data = await self._client.get_data()
        except OHMError as err:
            if err.transient:
                _LOGGER.debug("Unable to reach Open Hardware Monitor: %s", err)
            else:
                _LOGGER.warning("Open Hardware Monitor error: %s", err)
            if err.transient and self._sensors:
                return
            raise
        self._sensors = {sensor.path: sensor for sensor in data.sensors}

    def get_sensor(self, path: tuple[int, ...]) -> Sensor | None:
        """Return the latest sensor reading for a path."""
        return self._sensors.get(path)
