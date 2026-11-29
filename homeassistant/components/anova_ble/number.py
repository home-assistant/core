"""Number entities for the Anova BLE integration."""

from typing import override

from pyanova_ble import MAX_CALIBRATION, MIN_CALIBRATION, TIMER_MAX_MINUTES

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AnovaBLEConfigEntry, AnovaBLECoordinator
from .entity import AnovaBLEEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnovaBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Anova number entities."""
    async_add_entities(
        [
            AnovaTimerDurationNumber(entry.runtime_data),
            AnovaCalibrationNumber(entry.runtime_data),
        ]
    )


class AnovaTimerDurationNumber(AnovaBLEEntity, RestoreNumber):
    """How long the timer runs when started; kept in Home Assistant."""

    _attr_translation_key = "timer_duration"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = 1
    _attr_native_max_value = TIMER_MAX_MINUTES
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: AnovaBLECoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, "timer_duration")

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the duration."""
        await super().async_added_to_hass()
        if (
            last := await self.async_get_last_number_data()
        ) is not None and last.native_value is not None:
            self.coordinator.timer_minutes = int(last.native_value)

    @property
    @override
    def native_value(self) -> float:
        """Return the duration."""
        return self.coordinator.timer_minutes

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the duration used the next time the timer starts."""
        self.coordinator.timer_minutes = int(value)
        self.async_write_ha_state()


class AnovaCalibrationNumber(AnovaBLEEntity, NumberEntity):
    """Offset the cooker adds to its temperature reading."""

    _attr_translation_key = "calibration"
    _attr_entity_category = EntityCategory.CONFIG
    # A wrong value skews every cook.
    _attr_entity_registry_enabled_default = False
    _attr_native_min_value = MIN_CALIBRATION
    _attr_native_max_value = MAX_CALIBRATION
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: AnovaBLECoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, "calibration")

    @property
    @override
    def native_value(self) -> float:
        """Return the offset."""
        return self.coordinator.data.calibration

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the offset."""
        await self._async_command(self.coordinator.client.async_set_calibration(value))
