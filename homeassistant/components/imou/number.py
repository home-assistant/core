"""Support for Imou number entities."""

from typing import override

from pyimouapi.ha_device import ImouHaDevice

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    COUNT_DOWN_MAX_MINUTES,
    PARAM_COUNT_DOWN_SWITCH,
    imou_device_identifier,
)
from .coordinator import ImouConfigEntry, ImouDataUpdateCoordinator
from .countdown import parse_countdown_minutes
from .entity import ImouEntity
from .helpers import async_wrap_imou_command

PARALLEL_UPDATES = 0

NUMBER_TYPES: tuple[NumberEntityDescription, ...] = (
    NumberEntityDescription(
        key=PARAM_COUNT_DOWN_SWITCH,
        translation_key=PARAM_COUNT_DOWN_SWITCH,
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        native_min_value=0,
        native_max_value=COUNT_DOWN_MAX_MINUTES,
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
    """Plug switch delay in minutes; remaining counts down on this Home Assistant."""

    entity_description: NumberEntityDescription

    @property
    @override
    def native_value(self) -> float:
        """Return remaining minutes from the local clock, else the device value."""
        tracker = self.coordinator.countdown
        if tracker.tracks(self._device_key):
            return float(tracker.remaining_minutes(self._device_key))
        return float(parse_countdown_minutes(self.device))

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write minutes to the device and start the local remaining clock."""
        await self._async_set_countdown(int(value))

    @override
    async def async_added_to_hass(self) -> None:
        """Continue a countdown that the last status refresh already reported."""
        await super().async_added_to_hass()
        self.coordinator.countdown.seed_if_idle(
            self.hass, self.coordinator, self.device
        )

    @async_wrap_imou_command("set_text_value_failed")
    async def _async_set_countdown(self, minutes: int) -> None:
        """Call the vendor library and arm the local clock."""
        await self.coordinator.device_manager.async_set_text_value(
            self.device,
            PARAM_COUNT_DOWN_SWITCH,
            str(minutes),
        )
        self.coordinator.countdown.start_minutes(
            self.hass, self.coordinator, self._device_key, minutes
        )
        self.async_write_ha_state()
