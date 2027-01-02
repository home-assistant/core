"""Number for Midea."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast, override

from midealocal.const import DeviceType
from midealocal.device import MideaDevice
from midealocal.devices.c2 import MideaC2Device

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfMass,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import MideaConfigEntry, MideaEntity, midea_api_call

PARALLEL_UPDATES = 0


@dataclass(kw_only=True, frozen=True)
class MideaNumberEntityDescription(NumberEntityDescription):
    """Description for a Midea number entity."""

    models: list[DeviceType]
    max_value_fn: Callable[[MideaDevice], float | None] | None = None
    value_fn: Callable[[MideaDevice], Any] | None = None
    # Create the entity even if the device has not reported a value yet.
    create_unset: bool = False


NUMBERS: list[MideaNumberEntityDescription] = [
    MideaNumberEntityDescription(
        key="dry_level",
        translation_key="dry_level",
        models=[DeviceType.C2],
        native_min_value=0,
        max_value_fn=lambda device: cast(MideaC2Device, device).max_dry_level,
        native_step=1,
    ),
    MideaNumberEntityDescription(
        key="water_temp_level",
        translation_key="water_temp_level",
        models=[DeviceType.C2],
        native_min_value=0,
        max_value_fn=lambda device: cast(MideaC2Device, device).max_water_temp_level,
        native_step=1,
    ),
    MideaNumberEntityDescription(
        key="seat_temp_level",
        translation_key="seat_temp_level",
        models=[DeviceType.C2],
        native_min_value=0,
        max_value_fn=lambda device: cast(MideaC2Device, device).max_seat_temp_level,
        native_step=1,
    ),
    MideaNumberEntityDescription(
        key="vacation_days",
        translation_key="vacation_days",
        models=[DeviceType.CD],
        device_class=NumberDeviceClass.DURATION,
        native_min_value=1,
        native_max_value=360,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.DAYS,
        entity_category=EntityCategory.CONFIG,
    ),
    MideaNumberEntityDescription(
        key="water_hardness",
        translation_key="water_hardness",
        models=[DeviceType.ED],
        native_min_value=0,
        native_max_value=65535,
        native_step=1,
        entity_category=EntityCategory.CONFIG,
    ),
    MideaNumberEntityDescription(
        key="flushing_days",
        translation_key="flushing_days",
        models=[DeviceType.ED],
        device_class=NumberDeviceClass.DURATION,
        native_min_value=0,
        native_max_value=99,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.DAYS,
        entity_category=EntityCategory.CONFIG,
    ),
    MideaNumberEntityDescription(
        key="leak_water_protection_value",
        translation_key="leak_water_protection_value",
        models=[DeviceType.ED],
        device_class=NumberDeviceClass.VOLUME,
        native_min_value=0,
        native_max_value=2550,
        native_step=50,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        entity_category=EntityCategory.CONFIG,
    ),
    MideaNumberEntityDescription(
        key="salt_setting",
        translation_key="salt_setting",
        models=[DeviceType.ED],
        device_class=NumberDeviceClass.WEIGHT,
        native_min_value=0,
        native_max_value=255,
        native_step=1,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
    ),
    MideaNumberEntityDescription(
        key="follow_me_temperature",
        translation_key="follow_me_temperature",
        models=[DeviceType.AC],
        device_class=NumberDeviceClass.TEMPERATURE,
        native_min_value=0,
        native_max_value=37,
        native_step=0.5,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        # Only known once sent: the device reports it as its indoor temperature.
        create_unset=True,
        # The unit drops back to its own sensor when follow me goes off.
        value_fn=lambda device: (
            device.get_attribute("follow_me_temperature")
            if device.get_attribute("follow_me")
            else None
        ),
    ),
    MideaNumberEntityDescription(
        key="heating_level",
        translation_key="heating_level",
        models=[DeviceType.FB],
        native_min_value=1,
        native_max_value=10,
        native_step=1,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MideaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up numbers for device."""
    device = config_entry.runtime_data

    async_add_entities(
        MideaNumber(device, description)
        for description in NUMBERS
        if device.device_type in description.models
        # None means the model doesn't support this attribute at all,
        # unlike select.py's key-presence check.
        and (
            device.attributes.get(description.key) is not None
            or (description.create_unset and description.key in device.attributes)
        )
    )


class MideaNumber(MideaEntity, NumberEntity):
    """Represent a Midea number."""

    entity_description: MideaNumberEntityDescription

    @property
    @override
    def native_max_value(self) -> float:
        """Return the maximum value, reading it off the device if dynamic."""
        if self.entity_description.max_value_fn is not None:
            value = self.entity_description.max_value_fn(self._device)
            if value is not None:
                return value
        return super().native_max_value

    @property
    @override
    def native_value(self) -> float | None:
        """Return the current value."""
        if self.entity_description.value_fn is not None:
            value = self.entity_description.value_fn(self._device)
        else:
            value = self._device.get_attribute(self.entity_description.key)
        if not isinstance(value, (int, float)):
            return None
        return float(value)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the value."""
        step = self.step
        value = round(value / step) * step
        with midea_api_call():
            self._device.set_attribute(
                attr=self.entity_description.key,
                value=int(value) if value.is_integer() else value,
            )
