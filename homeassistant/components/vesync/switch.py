"""Support for VeSync switches."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Any, Final, override

from pyvesync.base_devices import (
    VeSyncBaseDevice,
    VeSyncBaseToggleDevice,
    VeSyncFanBase,
    VeSyncHumidifier,
    VeSyncPurifier,
)
from pyvesync.const import DeviceStatus, HumidifierFeatures
from pyvesync.device_container import DeviceContainer

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .common import (
    is_fan,
    is_humidifier,
    is_outlet,
    is_purifier,
    is_wall_switch,
    rgetattr,
)
from .const import DOMAIN, VS_DISCOVERY
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator
from .entity import VeSyncBaseEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


def _toggle_switch(device: VeSyncBaseDevice[Any], *args: Any) -> Awaitable[bool]:
    """Toggle power on."""
    if isinstance(device, VeSyncBaseToggleDevice):
        if args and args[0] is True and hasattr(device, "turn_on"):
            return device.turn_on()
        if args and args[0] is False and hasattr(device, "turn_off"):
            return device.turn_off()
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="power_not_supported"
    )


def _toggle_display(device: VeSyncBaseDevice[Any], *args: Any) -> Awaitable[bool]:
    """Toggle display on."""
    if isinstance(
        device, (VeSyncFanBase, VeSyncHumidifier, VeSyncPurifier)
    ) and hasattr(device, "toggle_display"):
        return device.toggle_display(*args)
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="display_not_supported"
    )


def _toggle_child_lock(device: VeSyncBaseDevice[Any], *args: Any) -> Awaitable[bool]:
    """Toggle child lock on."""
    if isinstance(device, (VeSyncHumidifier, VeSyncPurifier)) and hasattr(
        device, "toggle_child_lock"
    ):
        return device.toggle_child_lock(*args)
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="child_lock_not_supported"
    )


def _toggle_auto_stop(device: VeSyncBaseDevice[Any], *args: Any) -> Awaitable[bool]:
    """Toggle automatic stop on."""
    match device:
        case VeSyncHumidifier() as sw if hasattr(sw, "toggle_automatic_stop"):
            return sw.toggle_automatic_stop(*args)
        case _:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auto_stop_not_supported"
            )


def _toggle_drying_mode_on_power_off(
    device: VeSyncBaseDevice[Any], target: bool
) -> Awaitable[bool]:
    """Toggle auto drying mode on purifier devices."""
    match device:
        case VeSyncHumidifier() as sw if hasattr(sw, "toggle_drying_mode"):
            return sw.toggle_drying_mode(target)
        case _:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="drying_mode_not_supported"
            )


def _toggle_light_detection(
    device: VeSyncBaseDevice[Any], target: bool
) -> Awaitable[bool]:
    """Toggle light detection on purifier devices."""
    match device:
        case VeSyncPurifier() as sw if hasattr(sw, "toggle_light_detection"):
            return sw.toggle_light_detection(target)
        case _:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="light_detection_not_supported",
            )


def _toggle_mute(device: VeSyncBaseDevice[Any], target: bool) -> Awaitable[bool]:
    """Toggle mute on fan devices."""
    match device:
        case VeSyncFanBase() as sw if hasattr(sw, "toggle_mute"):
            return sw.toggle_mute(target)
        case _:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="mute_not_supported"
            )


@dataclass(frozen=True, kw_only=True)
class VeSyncSwitchEntityDescription(SwitchEntityDescription):
    """A class that describes custom switch entities."""

    is_on: Callable[[VeSyncBaseDevice[Any]], bool]
    exists_fn: Callable[[VeSyncBaseDevice[Any]], bool]
    on_fn: Callable[[VeSyncBaseDevice[Any]], Awaitable[bool]]
    off_fn: Callable[[VeSyncBaseDevice[Any]], Awaitable[bool]]


SENSOR_DESCRIPTIONS: Final[tuple[VeSyncSwitchEntityDescription, ...]] = (
    VeSyncSwitchEntityDescription(
        key="device_status",
        is_on=lambda device: device.state.device_status == DeviceStatus.ON,
        # Other types of wall switches support dimming.  Those use light.py platform.
        exists_fn=lambda device: is_wall_switch(device) or is_outlet(device),
        name=None,
        on_fn=lambda device: _toggle_switch(device, True),
        off_fn=lambda device: _toggle_switch(device, False),
    ),
    VeSyncSwitchEntityDescription(
        key="display",
        is_on=lambda device: device.state.display_set_status == DeviceStatus.ON,
        exists_fn=(
            lambda device: rgetattr(device, "state.display_set_status") is not None
        ),
        translation_key="display",
        entity_category=EntityCategory.CONFIG,
        on_fn=lambda device: _toggle_display(device, True),
        off_fn=lambda device: _toggle_display(device, False),
    ),
    VeSyncSwitchEntityDescription(
        key="child_lock",
        is_on=lambda device: device.state.child_lock,
        exists_fn=(lambda device: rgetattr(device, "state.child_lock") is not None),
        translation_key="child_lock",
        entity_category=EntityCategory.CONFIG,
        on_fn=lambda device: _toggle_child_lock(device, True),
        off_fn=lambda device: _toggle_child_lock(device, False),
    ),
    VeSyncSwitchEntityDescription(
        key="auto_off_config",
        is_on=lambda device: device.state.automatic_stop_config,
        exists_fn=(
            lambda device: rgetattr(device, "state.automatic_stop_config") is not None
        ),
        translation_key="auto_off_config",
        entity_category=EntityCategory.CONFIG,
        on_fn=lambda device: _toggle_auto_stop(device, True),
        off_fn=lambda device: _toggle_auto_stop(device, False),
    ),
    VeSyncSwitchEntityDescription(
        key="drying_mode_power_off",
        is_on=lambda device: device.state.drying_mode_auto_switch == DeviceStatus.ON,
        exists_fn=(
            lambda device: (
                is_humidifier(device)
                and HumidifierFeatures.DRYING_MODE in device.features
            )
        ),
        translation_key="drying_mode_power_off",
        on_fn=lambda device: _toggle_drying_mode_on_power_off(device, True),
        off_fn=lambda device: _toggle_drying_mode_on_power_off(device, False),
        entity_category=EntityCategory.CONFIG,
    ),
    VeSyncSwitchEntityDescription(
        key="light_detection",
        is_on=lambda device: device.state.light_detection_switch == DeviceStatus.ON,
        exists_fn=(
            lambda device: is_purifier(device) and device.supports_light_detection
        ),
        translation_key="light_detection",
        on_fn=lambda device: _toggle_light_detection(device, True),
        off_fn=lambda device: _toggle_light_detection(device, False),
        entity_category=EntityCategory.CONFIG,
    ),
    VeSyncSwitchEntityDescription(
        key="mute",
        is_on=lambda device: device.state.mute_status == DeviceStatus.ON,
        exists_fn=lambda device: is_fan(device) and device.supports_mute,
        translation_key="mute",
        on_fn=lambda device: _toggle_mute(device, True),
        off_fn=lambda device: _toggle_mute(device, False),
        entity_category=EntityCategory.CONFIG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: VesyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switch platform."""

    coordinator = config_entry.runtime_data

    @callback
    def discover(devices: DeviceContainer) -> None:
        """Add new devices to platform."""
        _setup_entities(devices, async_add_entities, coordinator)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass, VS_DISCOVERY.format(config_entry.entry_id), discover
        )
    )

    _setup_entities(
        config_entry.runtime_data.manager.devices,
        async_add_entities,
        coordinator,
    )


@callback
def _setup_entities(
    devices: DeviceContainer,
    async_add_entities: AddConfigEntryEntitiesCallback,
    coordinator: VeSyncDataCoordinator,
) -> None:
    """Check if device is online and add entity."""
    async_add_entities(
        VeSyncSwitchEntity(dev, description, coordinator)
        for dev in devices
        for description in SENSOR_DESCRIPTIONS
        if description.exists_fn(dev)
    )


class VeSyncSwitchEntity(SwitchEntity, VeSyncBaseEntity[VeSyncBaseDevice[Any]]):
    """VeSync switch entity class."""

    entity_description: VeSyncSwitchEntityDescription

    def __init__(
        self,
        device: VeSyncBaseDevice[Any],
        description: VeSyncSwitchEntityDescription,
        coordinator: VeSyncDataCoordinator,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(device, coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{super().unique_id}-{description.key}"
        if is_outlet(self.device):
            self._attr_device_class = SwitchDeviceClass.OUTLET
        elif is_wall_switch(self.device):
            self._attr_device_class = SwitchDeviceClass.SWITCH

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the entity value to represent the entity state."""
        return self.entity_description.is_on(self.device)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self._async_send_command(self.entity_description.off_fn(self.device))

        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self._async_send_command(self.entity_description.on_fn(self.device))

        self.async_write_ha_state()
