"""Support for Danfoss Air HRV sensors."""

from dataclasses import dataclass
import logging

from pydanfossair.commands import ReadCommand

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, REVOLUTIONS_PER_MINUTE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import DOMAIN, DanfossAir

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class DanfossAirSensorEntityDescription(SensorEntityDescription):
    """Describe a Danfoss Air sensor."""

    command: ReadCommand


SENSORS = (
    DanfossAirSensorEntityDescription(
        key="exhaust_temperature",
        name="Danfoss Air Exhaust Temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        command=ReadCommand.exhaustTemperature,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DanfossAirSensorEntityDescription(
        key="outdoor_temperature",
        name="Danfoss Air Outdoor Temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        command=ReadCommand.outdoorTemperature,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DanfossAirSensorEntityDescription(
        key="supply_temperature",
        name="Danfoss Air Supply Temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        command=ReadCommand.supplyTemperature,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DanfossAirSensorEntityDescription(
        key="extract_temperature",
        name="Danfoss Air Extract Temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        command=ReadCommand.extractTemperature,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DanfossAirSensorEntityDescription(
        key="remaining_filter",
        name="Danfoss Air Remaining Filter",
        native_unit_of_measurement=PERCENTAGE,
        command=ReadCommand.filterPercent,
    ),
    DanfossAirSensorEntityDescription(
        key="humidity",
        name="Danfoss Air Humidity",
        native_unit_of_measurement=PERCENTAGE,
        command=ReadCommand.humidity,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DanfossAirSensorEntityDescription(
        key="fan_step",
        name="Danfoss Air Fan Step",
        native_unit_of_measurement=PERCENTAGE,
        command=ReadCommand.fan_speed_percent,
    ),
    DanfossAirSensorEntityDescription(
        key="exhaust_fan_speed",
        name="Danfoss Air Exhaust Fan Speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        command=ReadCommand.exhaust_fan_speed,
    ),
    DanfossAirSensorEntityDescription(
        key="supply_fan_speed",
        name="Danfoss Air Supply Fan Speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        command=ReadCommand.supply_fan_speed,
    ),
    DanfossAirSensorEntityDescription(
        key="dial_battery",
        name="Danfoss Air Dial Battery",
        native_unit_of_measurement=PERCENTAGE,
        command=ReadCommand.battery_percent,
        device_class=SensorDeviceClass.BATTERY,
    ),
)


def setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the available Danfoss Air sensors etc."""
    data = hass.data[DOMAIN]

    add_entities(
        (DanfossAirSensor(data, description) for description in SENSORS),
        True,
    )


class DanfossAirSensor(SensorEntity):
    """Representation of a Danfoss Air sensor."""

    entity_description: DanfossAirSensorEntityDescription

    def __init__(
        self, data: DanfossAir, description: DanfossAirSensorEntityDescription
    ) -> None:
        """Initialize the Danfoss Air sensor."""
        self._data = data
        self.entity_description = description

    def update(self) -> None:
        """Update the new state of the sensor.

        This is done through the DanfossAir object that does the actual
        communication with the Air CCM.
        """
        self._data.update()
        self._attr_available = self._data.available

        self._attr_native_value = self._data.get_value(self.entity_description.command)
        if self._attr_native_value is None:
            _LOGGER.debug("Could not get data for %s", self.entity_description.command)
