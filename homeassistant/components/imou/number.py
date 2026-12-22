"""Support for Imou number entities."""

from typing import override

from pyimouapi.const import PARAM_STATE
from pyimouapi.ha_device import ImouHaDevice

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, imou_device_identifier
from .coordinator import ImouConfigEntry, ImouDataUpdateCoordinator
from .entity import ImouEntity
from .helpers import async_wrap_imou_command

PARALLEL_UPDATES = 0

PARAM_COUNT_DOWN_SWITCH = "count_down_switch"

NUMBER_TYPES: tuple[NumberEntityDescription, ...] = (
    NumberEntityDescription(
        key=PARAM_COUNT_DOWN_SWITCH,
        translation_key=PARAM_COUNT_DOWN_SWITCH,
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        native_min_value=0,
        native_max_value=1440,
        native_step=1,
        mode=NumberMode.BOX,
    ),
)


def _iter_numbers(
    coordinator: ImouDataUpdateCoordinator,
) -> list[tuple[NumberEntityDescription, ImouHaDevice]]:
    """Return (description, device) pairs for supported number entities."""
    return [
        (description, device)
        for device in coordinator.devices
        for description in NUMBER_TYPES
        if description.key in device.texts
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ImouConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Imou number entities."""
    coordinator = entry.runtime_data

    def _add_numbers(new_devices: list[ImouHaDevice]) -> None:
        device_keys = {imou_device_identifier(device) for device in new_devices}
        async_add_entities(
            ImouCountdownNumber(coordinator, description, device)
            for description, device in _iter_numbers(coordinator)
            if imou_device_identifier(device) in device_keys
        )

    entry.async_on_unload(coordinator.register_new_device_callback(_add_numbers))
    _add_numbers(coordinator.devices)


class ImouCountdownNumber(ImouEntity, NumberEntity):
    """Plug switch delay in minutes reported by the cloud."""

    entity_description: NumberEntityDescription

    @property
    @override
    def native_value(self) -> float | None:
        """Return remaining countdown minutes reported by the device."""
        raw = self.device.texts.get(self.entity_description.key, {}).get(PARAM_STATE)
        if raw is None:
            return None
        try:
            return float(max(0, int(raw)))
        except TypeError, ValueError:
            return None

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write countdown minutes to the device."""
        if not value.is_integer():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_countdown_minutes",
                translation_placeholders={"value": str(value)},
            )
        await self._async_set_countdown(int(value))

    @async_wrap_imou_command("set_text_value_failed")
    async def _async_set_countdown(self, minutes: int) -> None:
        """Call the vendor library and publish the written value."""
        await self.coordinator.device_manager.async_set_text_value(
            self.device,
            self.entity_description.key,
            str(minutes),
        )
        self.async_write_ha_state()
