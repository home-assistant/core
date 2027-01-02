"""Platform for Control4 thermostat sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import Control4ConfigEntry, Control4RuntimeData
from .const import (
    CONTROL4_CATEGORY_COMFORT,
    CONTROL4_CURRENT_TEMPERATURE_C,
    CONTROL4_CURRENT_TEMPERATURE_F,
    CONTROL4_HUMIDITY,
    CONTROL4_SCALE,
)
from .entity import Control4Entity, Control4EntityInfo, iter_proxies


@dataclass(frozen=True, kw_only=True)
class Control4SensorEntityDescription(SensorEntityDescription):
    """Describes a Control4 thermostat sensor."""

    value_fn: Callable[[dict[str, Any]], float | None]
    unit_fn: Callable[[dict[str, Any]], str]


def _is_fahrenheit(data: dict[str, Any]) -> bool:
    """Return if the thermostat is set to Fahrenheit."""
    return data.get(CONTROL4_SCALE) == "FAHRENHEIT"


SENSORS: tuple[Control4SensorEntityDescription, ...] = (
    Control4SensorEntityDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get(
            CONTROL4_CURRENT_TEMPERATURE_F
            if _is_fahrenheit(data)
            else CONTROL4_CURRENT_TEMPERATURE_C
        ),
        unit_fn=lambda data: (
            UnitOfTemperature.FAHRENHEIT
            if _is_fahrenheit(data)
            else UnitOfTemperature.CELSIUS
        ),
    ),
    Control4SensorEntityDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get(CONTROL4_HUMIDITY),
        unit_fn=lambda _: PERCENTAGE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Control4ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Control4 thermostat sensors from a config entry."""
    runtime_data = entry.runtime_data
    data = runtime_data.climate_coordinator.data

    async_add_entities(
        Control4Sensor(runtime_data, description, proxy)
        for proxy in iter_proxies(hass, runtime_data, CONTROL4_CATEGORY_COMFORT)
        for description in SENSORS
        if description.value_fn(data.get(proxy.idx, {})) is not None
    )


class Control4Sensor(Control4Entity, SensorEntity):
    """Reading of a Control4 thermostat."""

    entity_description: Control4SensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        runtime_data: Control4RuntimeData,
        description: Control4SensorEntityDescription,
        proxy: Control4EntityInfo,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(runtime_data, runtime_data.climate_coordinator, proxy)
        # Let the device class name the entity
        del self._attr_name
        self.entity_description = description
        self._attr_unique_id = (
            f"{runtime_data.controller_unique_id}_{proxy.idx}_{description.key}"
        )

    @property
    def _thermostat_data(self) -> dict[str, Any]:
        """Return the thermostat data from the coordinator."""
        return self.coordinator.data.get(self._idx, {})

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and bool(self._thermostat_data)

    @property
    @override
    def native_unit_of_measurement(self) -> str:
        """Return the unit of the reading."""
        return self.entity_description.unit_fn(self._thermostat_data)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the reading."""
        return self.entity_description.value_fn(self._thermostat_data)
