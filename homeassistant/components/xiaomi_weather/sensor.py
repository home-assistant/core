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


@dataclass(frozen=True, kw_only=True)
class XiaomiWeatherSensorDescription(SensorEntityDescription):
    """Describe an air quality measurement."""

    value_fn: Callable[[AirQuality], float | None]
    state_class: SensorStateClass = SensorStateClass.MEASUREMENT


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
    async_add_entities(
        XiaomiWeatherSensor(entry, description) for description in SENSORS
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
    def available(self) -> bool:
        """Return whether the current observation contains this measurement."""
        return super().available and self.native_value is not None

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current reading in the monitoring network's units."""
        if (quality := self.coordinator.data.air_quality) is None:
            return None
        # Only CNEMC observations have a known concentration unit.
        if (
            self.device_class != SensorDeviceClass.AQI
            and quality.source != "中国环境监测总站"
        ):
            return None
        return self.entity_description.value_fn(quality)
