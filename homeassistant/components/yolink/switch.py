"""YoLink Switch."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from yolink.device import YoLinkDevice
from yolink.devices import (
    YoLinkManipulator,
    YoLinkMultiOutlet,
    YoLinkOutlet,
    YoLinkSwitch,
)

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import YoLinkConfigEntry, YoLinkCoordinator
from .entity import YoLinkEntity


@dataclass(frozen=True)
class YoLinkSwitchEntityDescription(SwitchEntityDescription):
    """YoLink SwitchEntityDescription."""

    exists_fn: Callable[[YoLinkDevice], bool] = lambda _: True
    plug_index_fn: Callable[[YoLinkDevice], int | None] = lambda _: None


DEVICE_TYPES: tuple[YoLinkSwitchEntityDescription, ...] = (
    YoLinkSwitchEntityDescription(
        key="outlet_state",
        device_class=SwitchDeviceClass.OUTLET,
        name=None,
        exists_fn=lambda device: isinstance(device, YoLinkOutlet),
    ),
    YoLinkSwitchEntityDescription(
        key="manipulator_state",
        translation_key="manipulator_state",
        name=None,
        exists_fn=lambda device: isinstance(device, YoLinkManipulator),
    ),
    YoLinkSwitchEntityDescription(
        key="switch_state",
        name=None,
        device_class=SwitchDeviceClass.SWITCH,
        exists_fn=lambda device: isinstance(device, YoLinkSwitch),
    ),
    YoLinkSwitchEntityDescription(
        key="multi_outlet_usb_ports",
        translation_key="usb_ports",
        device_class=SwitchDeviceClass.OUTLET,
        exists_fn=lambda device: (
            isinstance(device, YoLinkMultiOutlet) and device.has_usb_ports
        ),
        plug_index_fn=lambda _: 0,
    ),
    YoLinkSwitchEntityDescription(
        key="multi_outlet_plug_1",
        translation_key="plug_1",
        device_class=SwitchDeviceClass.OUTLET,
        exists_fn=lambda device: isinstance(device, YoLinkMultiOutlet),
        plug_index_fn=lambda device: (
            1 if isinstance(device, YoLinkMultiOutlet) and device.has_usb_ports else 0
        ),
    ),
    YoLinkSwitchEntityDescription(
        key="multi_outlet_plug_2",
        translation_key="plug_2",
        device_class=SwitchDeviceClass.OUTLET,
        exists_fn=lambda device: isinstance(device, YoLinkMultiOutlet),
        plug_index_fn=lambda device: (
            2 if isinstance(device, YoLinkMultiOutlet) and device.has_usb_ports else 1
        ),
    ),
    YoLinkSwitchEntityDescription(
        key="multi_outlet_plug_3",
        translation_key="plug_3",
        device_class=SwitchDeviceClass.OUTLET,
        exists_fn=lambda device: (
            isinstance(device, YoLinkMultiOutlet) and device.outlet_count >= 3
        ),
        plug_index_fn=lambda _: 3,
    ),
    YoLinkSwitchEntityDescription(
        key="multi_outlet_plug_4",
        translation_key="plug_4",
        device_class=SwitchDeviceClass.OUTLET,
        exists_fn=lambda device: (
            isinstance(device, YoLinkMultiOutlet) and device.outlet_count >= 4
        ),
        plug_index_fn=lambda _: 4,
    ),
)

type SwitchDevice = YoLinkManipulator | YoLinkMultiOutlet | YoLinkOutlet | YoLinkSwitch


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: YoLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up YoLink switch from a config entry."""
    device_coordinators = config_entry.runtime_data.device_coordinators
    async_add_entities(
        YoLinkSwitchEntity(config_entry, coordinator, device, description)
        for coordinator in device_coordinators.values()
        if isinstance(
            device := coordinator.device,
            (YoLinkManipulator, YoLinkMultiOutlet, YoLinkOutlet, YoLinkSwitch),
        )
        for description in DEVICE_TYPES
        if description.exists_fn(device)
    )


class YoLinkSwitchEntity(YoLinkEntity, SwitchEntity):
    """YoLink Switch Entity."""

    entity_description: YoLinkSwitchEntityDescription

    def __init__(
        self,
        config_entry: YoLinkConfigEntry,
        coordinator: YoLinkCoordinator,
        device: SwitchDevice,
        description: YoLinkSwitchEntityDescription,
    ) -> None:
        """Init YoLink switch."""
        super().__init__(config_entry, coordinator)
        self._device = device
        self._plug_index = description.plug_index_fn(device)
        self.entity_description = description
        self._attr_unique_id = self._unique_id(f" {self.entity_description.key}")

    def _get_state(
        self, state_value: str | list[str] | None, plug_index: int | None
    ) -> bool | None:
        """Parse state value."""
        if isinstance(state_value, list) and plug_index is not None:
            return state_value[plug_index] == "open"
        return state_value == "open" if state_value is not None else None

    @callback
    @override
    def update_entity_state(self, state: dict[str, str | list[str]]) -> None:
        """Update HA Entity State."""
        if (state_value := state.get("state")) is not None:
            self._attr_is_on = self._get_state(state_value, self._plug_index)
            self.async_write_ha_state()

    async def call_state_change(self, state: str) -> None:
        """Call setState api to change switch state."""
        await self.coordinator.async_execute(
            self._device.set_state(state, self._plug_index)
        )
        self._attr_is_on = self._get_state(state, self._plug_index)
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self.call_state_change("open")

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self.call_state_change("close")
