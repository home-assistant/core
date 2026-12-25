"""Support for Fast.com internet speed testing sensor."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfDataRate, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import FastdotcomConfigEntry, FastdotcomDataUpdateCoordinator

DOWNLOAD_KEY = "download_speed"


@dataclass(frozen=True, kw_only=True)
class FastdotcomSensorEntityDescription(SensorEntityDescription):
    """Describes a Fast.com sensor."""

    value_fn: Callable[[dict[str, float]], float | None]


SENSORS: tuple[FastdotcomSensorEntityDescription, ...] = (
    FastdotcomSensorEntityDescription(
        key=DOWNLOAD_KEY,
        translation_key="download",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: data["download_speed"],
    ),
    # The library reports 0 for an upload or ping it could not measure
    FastdotcomSensorEntityDescription(
        key="upload_speed",
        translation_key="upload",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: data["upload_speed"] or None,
    ),
    FastdotcomSensorEntityDescription(
        key="unloaded_ping",
        translation_key="unloaded_ping",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data["unloaded_ping"] or None,
    ),
    FastdotcomSensorEntityDescription(
        key="loaded_ping",
        translation_key="loaded_ping",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data["loaded_ping"] or None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FastdotcomConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Fast.com sensors."""
    async_add_entities(
        SpeedtestSensor(entry.entry_id, entry.runtime_data, description)
        for description in SENSORS
    )


class SpeedtestSensor(CoordinatorEntity[FastdotcomDataUpdateCoordinator], SensorEntity):
    """Implementation of a Fast.com sensor."""

    entity_description: FastdotcomSensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        coordinator: FastdotcomDataUpdateCoordinator,
        description: FastdotcomSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        # The download sensor predates the others and is registered as the entry ID
        self._attr_unique_id = (
            entry_id
            if description.key == DOWNLOAD_KEY
            else f"{entry_id}_{description.key}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://www.fast.com",
        )

    @property
    @override
    def native_value(
        self,
    ) -> float | None:
        """Return the state of the sensor."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)
