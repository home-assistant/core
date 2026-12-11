"""Support for Palazzetti sensors."""

from dataclasses import dataclass
from typing import override

from pypalazzetti.temperature import TemperatureDescriptionKey

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfLength,
    UnitOfMass,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import STATUS_TO_HA
from .coordinator import PalazzettiConfigEntry, PalazzettiDataUpdateCoordinator
from .entity import PalazzettiEntity


@dataclass(frozen=True, kw_only=True)
class PropertySensorEntityDescription(SensorEntityDescription):
    """Describes a Palazzetti sensor entity.

    Read from a `PalazzettiClient` property.
    """

    client_property: str
    property_map: dict[StateType, str] | None = None
    presence_flag: str | None = None


PROPERTY_SENSOR_DESCRIPTIONS: list[PropertySensorEntityDescription] = [
    PropertySensorEntityDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        translation_key="status",
        client_property="status",
        property_map=STATUS_TO_HA,
        options=list(STATUS_TO_HA.values()),
    ),
    PropertySensorEntityDescription(
        key="pellet_quantity",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key="pellet_quantity",
        client_property="pellet_quantity",
    ),
    PropertySensorEntityDescription(
        key="pellet_level",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.CENTIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key="pellet_level",
        presence_flag="has_pellet_level",
        client_property="pellet_level",
    ),
]

TEMPERATURE_ENTITY_CONFIG: dict[
    TemperatureDescriptionKey, tuple[EntityCategory | None, bool]
] = {
    TemperatureDescriptionKey.ROOM_TEMP: (None, True),
    TemperatureDescriptionKey.TANK_WATER_TEMP: (None, True),
    TemperatureDescriptionKey.RETURN_WATER_TEMP: (EntityCategory.DIAGNOSTIC, True),
    TemperatureDescriptionKey.AIR_OUTLET_TEMP: (EntityCategory.DIAGNOSTIC, True),
    TemperatureDescriptionKey.WOOD_COMBUSTION_TEMP: (EntityCategory.DIAGNOSTIC, True),
    TemperatureDescriptionKey.T1_HYDRO_TEMP: (EntityCategory.DIAGNOSTIC, False),
    TemperatureDescriptionKey.T2_HYDRO_TEMP: (EntityCategory.DIAGNOSTIC, False),
}

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PalazzettiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Palazzetti sensor entities based on a config entry."""

    coordinator = entry.runtime_data
    known_temperatures: set[TemperatureDescriptionKey] = set()

    @callback
    def _async_add_temperature_sensors() -> None:
        if not coordinator.last_update_success:
            return
        new_sensors: list[PalazzettiSensor] = []
        for sensor in coordinator.client.list_temperatures():
            if sensor.description_key in known_temperatures:
                continue
            known_temperatures.add(sensor.description_key)
            entity_category, enabled_default = TEMPERATURE_ENTITY_CONFIG.get(
                sensor.description_key, (None, True)
            )
            new_sensors.append(
                PalazzettiSensor(
                    coordinator,
                    PropertySensorEntityDescription(
                        key=sensor.description_key.value,
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                        translation_key=sensor.description_key.value,
                        client_property=sensor.state_property,
                        entity_category=entity_category,
                        entity_registry_enabled_default=enabled_default,
                    ),
                )
            )
        if new_sensors:
            async_add_entities(new_sensors)

    _async_add_temperature_sensors()
    entry.async_on_unload(
        coordinator.async_add_listener(_async_add_temperature_sensors)
    )

    async_add_entities(
        PalazzettiSensor(coordinator, description)
        for description in PROPERTY_SENSOR_DESCRIPTIONS
        if not description.presence_flag
        or getattr(coordinator.client, description.presence_flag)
    )


class PalazzettiSensor(PalazzettiEntity, SensorEntity):
    """Define a Palazzetti sensor."""

    entity_description: PropertySensorEntityDescription

    def __init__(
        self,
        coordinator: PalazzettiDataUpdateCoordinator,
        description: PropertySensorEntityDescription,
    ) -> None:
        """Initialize Palazzetti sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}-{description.key}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state value of the sensor."""

        raw_value: StateType = getattr(
            self.coordinator.client, self.entity_description.client_property
        )

        if self.entity_description.property_map:
            return self.entity_description.property_map[raw_value]

        return raw_value
