"""Support for Satel Integra sensors."""

from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_ENABLE_TEMPERATURE_SENSOR, CONF_ZONE_NUMBER, SUBENTRY_TYPE_ZONE
from .coordinator import (
    SatelConfigEntry,
    SatelIntegraClockCoordinator,
    SatelIntegraTemperaturesCoordinator,
)
from .entity import SatelIntegraBaseEntity, SatelIntegraEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: SatelConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Satel Integra sensors."""
    runtime_data = config_entry.runtime_data

    async_add_entities(
        [
            SatelIntegraClockOffsetSensor(
                runtime_data.coordinator_clock, config_entry.entry_id
            )
        ]
    )

    temperature_subentries = filter(
        lambda subentry: subentry.data[CONF_ENABLE_TEMPERATURE_SENSOR],
        config_entry.get_subentries_of_type(SUBENTRY_TYPE_ZONE),
    )

    for subentry in temperature_subentries:
        zone_num: int = subentry.data[CONF_ZONE_NUMBER]

        async_add_entities(
            [
                SatelIntegraTemperatureSensor(
                    runtime_data.coordinator_temperatures,
                    config_entry.entry_id,
                    subentry,
                    zone_num,
                )
            ],
            config_subentry_id=subentry.subentry_id,
        )


class SatelIntegraTemperatureSensor(
    SatelIntegraEntity[SatelIntegraTemperaturesCoordinator], SensorEntity
):
    """Representation of a Satel Integra temperature sensor."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: SatelIntegraTemperaturesCoordinator,
        config_entry_id: str,
        subentry: ConfigSubentry,
        device_number: int,
    ) -> None:
        """Initialize the temperature sensor."""
        super().__init__(
            coordinator,
            config_entry_id,
            subentry,
            device_number,
        )

        self._attr_unique_id = f"{self.unique_id}_temperature"

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state."""
        return self.coordinator.data.get(self._device_number)


class SatelIntegraClockOffsetSensor(
    SatelIntegraBaseEntity[SatelIntegraClockCoordinator], SensorEntity
):
    """Representation of the offset of the alarm panel clock."""

    _attr_translation_key = "clock_offset"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: SatelIntegraClockCoordinator, config_entry_id: str
    ) -> None:
        """Initialize the clock offset sensor."""
        super().__init__(coordinator, config_entry_id)
        self._attr_unique_id = f"{config_entry_id}_clock_offset"

    @override
    async def async_added_to_hass(self) -> None:
        """Read the panel clock once the sensor is added."""
        await super().async_added_to_hass()
        await self.coordinator.async_request_refresh()

    @property
    @override
    def native_value(self) -> float | None:
        """Return the offset in seconds."""
        return self.coordinator.data
