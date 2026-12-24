"""Support for Rabbit Air sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from rabbitair import Quality, State

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import RabbitAirConfigEntry, RabbitAirDataUpdateCoordinator
from .entity import RabbitAirBaseEntity


def _quality_value(quality: Quality | None) -> StateType:
    """Return the air quality state."""
    return None if quality is None else quality.name.lower()


AIR_QUALITY_OPTIONS = [quality.name.lower() for quality in Quality]


def _filter_life_value(state: State) -> StateType:
    """Return the remaining filter life, rounded down like in the Rabbit Air app."""
    if state.filter_life is None or not state.filter_timer:
        return None
    return state.filter_life * 100 // state.filter_timer


@dataclass(frozen=True, kw_only=True)
class RabbitAirSensorEntityDescription(SensorEntityDescription):
    """Describes a Rabbit Air sensor."""

    value_fn: Callable[[State], StateType]


SENSORS: tuple[RabbitAirSensorEntityDescription, ...] = (
    RabbitAirSensorEntityDescription(
        key="air_quality",
        translation_key="air_quality",
        device_class=SensorDeviceClass.ENUM,
        options=AIR_QUALITY_OPTIONS,
        value_fn=lambda state: _quality_value(state.quality),
    ),
    RabbitAirSensorEntityDescription(
        key="filter_life",
        translation_key="filter_life",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_filter_life_value,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RabbitAirConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Rabbit Air sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        RabbitAirSensor(coordinator, entry, description)
        for description in SENSORS
        if description.value_fn(coordinator.data) is not None
    )


class RabbitAirSensor(RabbitAirBaseEntity, SensorEntity):
    """Rabbit Air sensor."""

    entity_description: RabbitAirSensorEntityDescription

    def __init__(
        self,
        coordinator: RabbitAirDataUpdateCoordinator,
        entry: RabbitAirConfigEntry,
        description: RabbitAirSensorEntityDescription,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
