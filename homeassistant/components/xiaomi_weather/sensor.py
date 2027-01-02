"""Air quality observations for Xiaomi Weather."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from xiaomi_weather import AirQuality

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfDensity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import XiaomiWeatherConfigEntry
from .entity import XiaomiWeatherEntity

PARALLEL_UPDATES = 0

# China National Environmental Monitoring Centre
SOURCE_CNEMC = "中国环境监测总站"


@dataclass(frozen=True, kw_only=True)
class XiaomiWeatherSensorDescription(SensorEntityDescription):
    """Describe an air quality measurement."""

    value_fn: Callable[[AirQuality], float | None]
    state_class: SensorStateClass = SensorStateClass.MEASUREMENT

    def get_value(self, quality: AirQuality | None) -> float | None:
        """Return a reading only when its unit is known."""
        if quality is None:
            return None
        # Xiaomi omits concentration units, so rely on the monitoring network.
        if (
            self.device_class != SensorDeviceClass.AQI
            and quality.source != SOURCE_CNEMC
        ):
            return None
        return self.value_fn(quality)


SENSORS = (
    XiaomiWeatherSensorDescription(
        key="aqi",
        device_class=SensorDeviceClass.AQI,
        value_fn=lambda data: data.aqi,
    ),
    XiaomiWeatherSensorDescription(
        key="pm25",
        device_class=SensorDeviceClass.PM25,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        value_fn=lambda data: data.pm25,
    ),
    XiaomiWeatherSensorDescription(
        key="pm10",
        device_class=SensorDeviceClass.PM10,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        value_fn=lambda data: data.pm10,
    ),
    XiaomiWeatherSensorDescription(
        key="co",
        device_class=SensorDeviceClass.CO,
        native_unit_of_measurement=UnitOfDensity.MILLIGRAMS_PER_CUBIC_METER,
        value_fn=lambda data: data.co,
    ),
    XiaomiWeatherSensorDescription(
        key="no2",
        device_class=SensorDeviceClass.NITROGEN_DIOXIDE,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        value_fn=lambda data: data.no2,
    ),
    XiaomiWeatherSensorDescription(
        key="o3",
        device_class=SensorDeviceClass.OZONE,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        value_fn=lambda data: data.o3,
    ),
    XiaomiWeatherSensorDescription(
        key="so2",
        device_class=SensorDeviceClass.SULPHUR_DIOXIDE,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        value_fn=lambda data: data.so2,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiWeatherConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up air quality sensors for the location."""
    quality = entry.runtime_data.data.air_quality
    async_add_entities(
        XiaomiWeatherSensor(entry, description)
        for description in SENSORS
        if description.get_value(quality) is not None
    )


class XiaomiWeatherSensor(XiaomiWeatherEntity, SensorEntity):
    """An air quality observation for a Xiaomi Weather location."""

    entity_description: XiaomiWeatherSensorDescription

    def __init__(
        self,
        entry: XiaomiWeatherConfigEntry,
        description: XiaomiWeatherSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current reading in the monitoring network's units."""
        return self.entity_description.get_value(self.coordinator.data.air_quality)
