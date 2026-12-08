"""Support for Imou switch controls."""

from typing import Any, cast, override

from pyimouapi.const import PARAM_MOTION_DETECT, PARAM_STATE
from pyimouapi.ha_device import ImouHaDevice

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    PARAM_AB_ALARM_SOUND,
    PARAM_ALARM_PIR,
    PARAM_AUDIO_ENCODE_CONTROL,
    PARAM_CLOSE_CAMERA,
    PARAM_FRAME_REVERSE,
    PARAM_HEADER_DETECT,
    PARAM_LIGHT,
    PARAM_LINKAGE_SIREN,
    PARAM_LINKAGE_WHITE_LIGHT,
    PARAM_PET_DETECT,
    PARAM_PLAY_SOUND,
    PARAM_PLUG_SWITCH,
    PARAM_SMART_TRACK,
    PARAM_WHITE_LIGHT,
    PARAM_WIDE_DYNAMIC,
    imou_device_identifier,
)
from .coordinator import ImouConfigEntry, ImouDataUpdateCoordinator
from .entity import ImouEntity
from .helpers import async_wrap_imou_command

PARALLEL_UPDATES = 0

SWITCH_TYPES: tuple[SwitchEntityDescription, ...] = (
    SwitchEntityDescription(
        key=PARAM_AB_ALARM_SOUND,
        translation_key=PARAM_AB_ALARM_SOUND,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_ALARM_PIR,
        translation_key=PARAM_ALARM_PIR,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_AUDIO_ENCODE_CONTROL,
        translation_key=PARAM_AUDIO_ENCODE_CONTROL,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_CLOSE_CAMERA,
        translation_key=PARAM_CLOSE_CAMERA,
    ),
    SwitchEntityDescription(
        key=PARAM_FRAME_REVERSE,
        translation_key=PARAM_FRAME_REVERSE,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_HEADER_DETECT,
        translation_key=PARAM_HEADER_DETECT,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_LIGHT,
        translation_key=PARAM_LIGHT,
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_LINKAGE_SIREN,
        translation_key=PARAM_LINKAGE_SIREN,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_LINKAGE_WHITE_LIGHT,
        translation_key=PARAM_LINKAGE_WHITE_LIGHT,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_MOTION_DETECT,
        translation_key=PARAM_MOTION_DETECT,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_PET_DETECT,
        translation_key=PARAM_PET_DETECT,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_PLAY_SOUND,
        translation_key=PARAM_PLAY_SOUND,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_SMART_TRACK,
        translation_key=PARAM_SMART_TRACK,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_PLUG_SWITCH,
        translation_key=PARAM_PLUG_SWITCH,
        device_class=SwitchDeviceClass.SWITCH,
    ),
    SwitchEntityDescription(
        key=PARAM_WIDE_DYNAMIC,
        translation_key=PARAM_WIDE_DYNAMIC,
        entity_category=EntityCategory.CONFIG,
    ),
    SwitchEntityDescription(
        key=PARAM_WHITE_LIGHT,
        translation_key=PARAM_WHITE_LIGHT,
    ),
)


def _iter_switches(
    coordinator: ImouDataUpdateCoordinator,
) -> list[tuple[SwitchEntityDescription, ImouHaDevice]]:
    """Return (description, device) pairs for supported switches."""
    return [
        (description, device)
        for device in coordinator.devices
        for description in SWITCH_TYPES
        if description.key in device.switches
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ImouConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Imou switch entities."""
    coordinator = entry.runtime_data

    def _add_switches(new_devices: list[ImouHaDevice]) -> None:
        device_keys = {imou_device_identifier(device) for device in new_devices}
        async_add_entities(
            ImouSwitch(coordinator, description, device)
            for description, device in _iter_switches(coordinator)
            if imou_device_identifier(device) in device_keys
        )

    entry.async_on_unload(coordinator.register_new_device_callback(_add_switches))
    _add_switches(coordinator.devices)


class ImouSwitch(ImouEntity, SwitchEntity):
    """Imou switch entity."""

    entity_description: SwitchEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return True if the switch is on."""
        return cast(bool | None, self.device.switches[self._entity_type][PARAM_STATE])

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_switch_operation(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_switch_operation(False)

    @async_wrap_imou_command("switch_operation_failed")
    async def _async_switch_operation(self, enable: bool) -> None:
        """Call the vendor library to change switch state."""
        await self.coordinator.device_manager.async_switch_operation(
            self.device,
            self._entity_type,
            enable,
        )
        await self.coordinator.async_request_refresh()
