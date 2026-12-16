"""Support for Axis sensors."""

from collections.abc import Callable
from dataclasses import dataclass
import math
from typing import override

from axis.models.event import Event, EventTopic

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfDensity,
    UnitOfRatio,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AxisConfigEntry
from .entity import AxisEventDescription, AxisEventEntity
from .hub import AxisHub


@dataclass(frozen=True, kw_only=True)
class AxisSensorDescription(AxisEventDescription, SensorEntityDescription):
    """Axis sensor entity description."""

    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT


def _has_value(key: str) -> Callable[[AxisHub, Event], bool]:
    """Return a check for the value being reported by the event."""
    return lambda hub, event: key in event.values


ENTITY_DESCRIPTIONS = (
    AxisSensorDescription(
        key="AQI",
        device_class=SensorDeviceClass.AQI,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        supported_fn=_has_value("AQI"),
        suggested_display_precision=0,
    ),
    AxisSensorDescription(
        key="CO2",
        device_class=SensorDeviceClass.CO2,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        supported_fn=_has_value("CO2"),
        suggested_display_precision=0,
    ),
    AxisSensorDescription(
        key="HeatIndex",
        translation_key="heat_index",
        device_class=SensorDeviceClass.TEMPERATURE,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        supported_fn=_has_value("HeatIndex"),
        suggested_display_precision=0,
    ),
    AxisSensorDescription(
        key="Humidex",
        translation_key="humidex",
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        supported_fn=_has_value("Humidex"),
        suggested_display_precision=0,
    ),
    AxisSensorDescription(
        key="Humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=PERCENTAGE,
        supported_fn=_has_value("Humidity"),
        suggested_display_precision=1,
    ),
    AxisSensorDescription(
        key="NOx",
        translation_key="nox_index",
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        supported_fn=_has_value("NOx"),
        suggested_display_precision=0,
    ),
    AxisSensorDescription(
        key="PM1.0",
        device_class=SensorDeviceClass.PM1,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        supported_fn=_has_value("PM1.0"),
        suggested_display_precision=1,
    ),
    AxisSensorDescription(
        key="PM2.5",
        device_class=SensorDeviceClass.PM25,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        supported_fn=_has_value("PM2.5"),
        suggested_display_precision=1,
    ),
    AxisSensorDescription(
        key="PM4.0",
        device_class=SensorDeviceClass.PM4,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        supported_fn=_has_value("PM4.0"),
        suggested_display_precision=1,
    ),
    AxisSensorDescription(
        key="PM10.0",
        device_class=SensorDeviceClass.PM10,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        supported_fn=_has_value("PM10.0"),
        suggested_display_precision=1,
    ),
    AxisSensorDescription(
        key="Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        supported_fn=_has_value("Temperature"),
        suggested_display_precision=1,
    ),
    AxisSensorDescription(
        key="VOC",
        translation_key="voc_index",
        event_topic=EventTopic.AIR_QUALITY_METADATA,
        supported_fn=_has_value("VOC"),
        suggested_display_precision=0,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AxisConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Axis sensor platform."""
    config_entry.runtime_data.entity_loader.register_platform(
        async_add_entities, AxisSensor, ENTITY_DESCRIPTIONS
    )


class AxisSensor(AxisEventEntity, SensorEntity):
    """Representation of a value reported by an Axis event."""

    entity_description: AxisSensorDescription

    def __init__(
        self, hub: AxisHub, description: AxisSensorDescription, event: Event
    ) -> None:
        """Initialize the Axis sensor."""
        super().__init__(hub, description, event)
        self._attr_unique_id = f"{self._attr_unique_id}-{description.key}"
        self._attr_native_value = self._value(event)

    def _value(self, event: Event) -> float | None:
        """Return the value, rounded as the device reports float noise."""
        try:
            value = float(event.values.get(self.entity_description.key, ""))
        except ValueError:
            return None
        return round(value, 2) if math.isfinite(value) else None

    @callback
    @override
    def async_event_callback(self, event: Event) -> None:
        """Update the sensor value when it changes."""
        if (value := self._value(event)) != self._attr_native_value:
            self._attr_native_value = value
            self.async_write_ha_state()
