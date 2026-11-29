"""Sensors for the Anova BLE integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from pyanova_ble import AnovaState, AnovaStatus

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AnovaBLEConfigEntry, AnovaBLECoordinator
from .entity import AnovaBLEEntity

PARALLEL_UPDATES = 0

STATUS_OPTIONS = {
    AnovaStatus.RUNNING: "running",
    AnovaStatus.STOPPED: "stopped",
    AnovaStatus.LOW_WATER: "low_water",
    AnovaStatus.POWER_LOSS: "power_loss",
    AnovaStatus.HEATER_ERROR: "heater_error",
    AnovaStatus.USER_CHANGE_PARAMETER: "user_change_parameter",
}


@dataclass(frozen=True, kw_only=True)
class AnovaSensorEntityDescription(SensorEntityDescription):
    """Describes an Anova sensor."""

    value_fn: Callable[[AnovaState], str | int | None]


SENSORS = (
    AnovaSensorEntityDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=list(STATUS_OPTIONS.values()),
        value_fn=lambda state: (
            None if state.status is None else STATUS_OPTIONS[state.status]
        ),
    ),
    AnovaSensorEntityDescription(
        key="timer_remaining",
        translation_key="timer_remaining",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda state: state.timer_minutes,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnovaBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Anova sensors."""
    async_add_entities(
        AnovaSensor(entry.runtime_data, description) for description in SENSORS
    )


class AnovaSensor(AnovaBLEEntity, SensorEntity):
    """A value read from the cooker."""

    entity_description: AnovaSensorEntityDescription

    def __init__(
        self,
        coordinator: AnovaBLECoordinator,
        description: AnovaSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> str | int | None:
        """Return the value."""
        return self.entity_description.value_fn(self.coordinator.data)
