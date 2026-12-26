"""Sensor platform for Zinvolt integration."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import override

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import ZinvoltConfigEntry, ZinvoltData, ZinvoltDeviceCoordinator
from .entity import ZinvoltEntity


@dataclass(kw_only=True, frozen=True)
class ZinvoltBatteryStateDescription(SensorEntityDescription):
    """Sensor description for Zinvolt battery state."""

    value_fn: Callable[[ZinvoltData], float | None]
    create_when_used: bool = False


SENSORS: tuple[ZinvoltBatteryStateDescription, ...] = (
    ZinvoltBatteryStateDescription(
        key="state_of_charge",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda state: state.battery.current_power.state_of_charge,
    ),
    ZinvoltBatteryStateDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=(
            lambda state: (
                None
                if state.battery.current_power.power_socket_output is None
                else 0 - state.battery.current_power.power_socket_output
            )
        ),
    ),
    ZinvoltBatteryStateDescription(
        key="photovoltaic_power",
        translation_key="photovoltaic_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda state: state.battery.current_power.photovoltaic_power,
        create_when_used=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZinvoltConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize the entries."""
    entity_registry = er.async_get(hass)
    added: set[str] = set()

    def _should_add(
        coordinator: ZinvoltDeviceCoordinator,
        description: ZinvoltBatteryStateDescription,
        unique_id: str,
    ) -> bool:
        """Return if the sensor should be created."""
        if not description.create_when_used:
            return True
        if entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id):
            return True
        value = description.value_fn(coordinator.data)
        return value is not None and value > 0

    @callback
    def _add_new_entities(coordinator: ZinvoltDeviceCoordinator) -> None:
        """Add sensors that are not created yet."""
        new_entities: list[ZinvoltBatteryStateSensor] = []
        for description in SENSORS:
            unique_id = _unique_id(coordinator, description)
            if unique_id in added or not _should_add(
                coordinator, description, unique_id
            ):
                continue
            added.add(unique_id)
            new_entities.append(ZinvoltBatteryStateSensor(coordinator, description))
        if new_entities:
            async_add_entities(new_entities)

    for coordinator in entry.runtime_data.values():
        _add_new_entities(coordinator)
        entry.async_on_unload(
            coordinator.async_add_listener(partial(_add_new_entities, coordinator))
        )


def _unique_id(
    coordinator: ZinvoltDeviceCoordinator,
    description: ZinvoltBatteryStateDescription,
) -> str:
    """Return the unique ID for a sensor."""
    return f"{coordinator.data.battery.serial_number}.{description.key}"


class ZinvoltBatteryStateSensor(ZinvoltEntity, SensorEntity):
    """Zinvolt battery state sensor."""

    entity_description: ZinvoltBatteryStateDescription

    def __init__(
        self,
        coordinator: ZinvoltDeviceCoordinator,
        description: ZinvoltBatteryStateDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = _unique_id(coordinator, description)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
