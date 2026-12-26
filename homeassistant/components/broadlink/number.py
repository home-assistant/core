"""Support for Broadlink number entities."""

from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfFrequency, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import BROADLINK_DATA, DOMAIN, RF_LEARN_DEFAULT_CUSTOM_MHZ
from .device import BroadlinkDevice
from .entity import BroadlinkEntity
from .helpers import validate_rf_learn_frequency


@dataclass(frozen=True, kw_only=True)
class BroadlinkNumberEntityDescription(NumberEntityDescription):
    """Describes a Broadlink thermostat advanced setting."""

    data_key: str


NUMBER_TYPES: tuple[BroadlinkNumberEntityDescription, ...] = (
    BroadlinkNumberEntityDescription(
        key="min_temp",
        translation_key="min_temp",
        data_key="svl",
        device_class=NumberDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=5,
        native_max_value=99,
        native_step=1,
        mode=NumberMode.BOX,
    ),
    BroadlinkNumberEntityDescription(
        key="max_temp",
        translation_key="max_temp",
        data_key="svh",
        device_class=NumberDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=5,
        native_max_value=99,
        native_step=1,
        mode=NumberMode.BOX,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Broadlink number entities."""
    device = hass.data[BROADLINK_DATA].devices[config_entry.entry_id]

    if device.api.type == "RM4PRO":
        async_add_entities([BroadlinkRfLearnCustomFrequency(device)])
    elif device.api.type == "HYS":
        async_add_entities(
            BroadlinkThermostatNumber(device, description)
            for description in NUMBER_TYPES
        )


class BroadlinkThermostatNumber(BroadlinkEntity, NumberEntity):
    """Representation of a Broadlink thermostat advanced setting."""

    _attr_has_entity_name = True
    entity_description: BroadlinkNumberEntityDescription

    def __init__(
        self, device: BroadlinkDevice, description: BroadlinkNumberEntityDescription
    ) -> None:
        """Initialize the number entity."""
        super().__init__(device)
        self.entity_description = description
        self._attr_unique_id = f"{device.unique_id}-{description.key}"

    @override
    def _update_state(self, data: dict[str, Any]) -> None:
        """Update the state of the entity."""
        self._attr_native_value = data.get(self.entity_description.data_key)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the value on the device."""
        async with self._device.settings_lock:
            # The device only accepts the advanced settings as a whole block, so
            # resend its current values with the one being changed replaced. Read
            # them fresh, as the coordinator data may predate a mode change.
            data = await self._device.async_request(self._device.api.get_full_status)
            settings = {
                # Register 2 holds both nibbles; get_full_status splits them.
                "loop_mode": (data["loop_mode"] << 4) | data["auto_mode"],
                "sensor": data["sensor"],
                "osv": data["osv"],
                "dif": data["dif"],
                "svh": data["svh"],
                "svl": data["svl"],
                "adj": data["room_temp_adj"],
                "fre": data["fre"],
                "poweron": data["poweron"],
            }
            settings[self.entity_description.data_key] = round(value)
            if settings["svl"] > settings["svh"]:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="setpoint_limits_inverted",
                    translation_placeholders={
                        "min_temp": str(settings["svl"]),
                        "max_temp": str(settings["svh"]),
                    },
                )
            await self._device.async_request(self._device.api.set_advanced, **settings)
        await self._coordinator.async_request_refresh()


class BroadlinkRfLearnCustomFrequency(BroadlinkEntity, RestoreNumber):
    """The carrier RF learning listens on when its frequency is set to custom."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.FREQUENCY
    _attr_native_unit_of_measurement = UnitOfFrequency.MEGAHERTZ
    # The outermost frequencies an RM4 pro was measured receiving on. A value
    # in the gap between its two bands is refused when it is set.
    _attr_native_min_value = 305.0
    _attr_native_max_value = 438.0
    _attr_native_step = 0.001
    _attr_mode = NumberMode.BOX
    _attr_native_value = RF_LEARN_DEFAULT_CUSTOM_MHZ
    _attr_translation_key = "rf_learn_custom_frequency"

    def __init__(self, device: BroadlinkDevice) -> None:
        """Initialize the number."""
        super().__init__(device)

        self._attr_unique_id = f"{device.unique_id}-rf_learn_custom_frequency"

    @property
    @override
    def available(self) -> bool:
        """Return True: the value is kept here, not on the device."""
        return True

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last value."""
        await super().async_added_to_hass()
        if (
            last := await self.async_get_last_number_data()
        ) is not None and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._device.rf_learn_custom_frequency = self._attr_native_value

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change the custom carrier. Nothing is sent to the device."""
        validate_rf_learn_frequency(value)
        self._device.rf_learn_custom_frequency = value
        self._attr_native_value = value
        self.async_write_ha_state()
