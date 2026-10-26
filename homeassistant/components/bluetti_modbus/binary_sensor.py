"""Binary sensor platform for the BLUETTI Modbus integration."""

from dataclasses import dataclass
from enum import IntFlag
from typing import override

from bluetti_modbus_lib import InverterFault, InverterWarning

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BluettiModbusConfigEntry
from .entity import BluettiModbusEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class BluettiModbusBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a BLUETTI Modbus binary sensor."""

    field: str
    # None turns the sensor on for any bit, reserved ones included.
    code: IntFlag | None = None


def _code_descriptions(
    field: str, codes: type[IntFlag]
) -> tuple[BluettiModbusBinarySensorEntityDescription, ...]:
    return tuple(
        BluettiModbusBinarySensorEntityDescription(
            key=f"{field}_{code.name.lower()}",
            translation_key=code.name.lower(),
            field=field,
            code=code,
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        )
        for code in codes
        if code.name is not None
    )


BINARY_SENSOR_DESCRIPTIONS: tuple[BluettiModbusBinarySensorEntityDescription, ...] = (
    BluettiModbusBinarySensorEntityDescription(
        key="d_inverter_fault",
        translation_key="inverter_fault",
        field="d_inverter_fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    BluettiModbusBinarySensorEntityDescription(
        key="d_inverter_warning",
        translation_key="inverter_warning",
        field="d_inverter_warning",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
    *_code_descriptions("d_inverter_fault", InverterFault),
    *_code_descriptions("d_inverter_warning", InverterWarning),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BluettiModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up BLUETTI Modbus binary sensors from a config entry."""
    async_add_entities(
        BluettiModbusBinarySensor(entry=entry, description=description)
        for description in BINARY_SENSOR_DESCRIPTIONS
    )


class BluettiModbusBinarySensor(BluettiModbusEntity, BinarySensorEntity):
    """Defines a BLUETTI Modbus binary sensor."""

    entity_description: BluettiModbusBinarySensorEntityDescription

    def __init__(
        self,
        entry: BluettiModbusConfigEntry,
        description: BluettiModbusBinarySensorEntityDescription,
    ) -> None:
        """Initialize a BLUETTI Modbus binary sensor."""
        super().__init__(entry=entry, field_name=description.key)
        self.entity_description = description

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the device reports the fault or warning."""
        value = self.coordinator.data[self.entity_description.field]
        if self.entity_description.code is None:
            return bool(value)
        return self.entity_description.code in value
