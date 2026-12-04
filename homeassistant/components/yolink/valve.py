"""YoLink Valve."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast, override

from yolink.const import (
    ATTR_DEVICE_MODEL_A,
    ATTR_DEVICE_MULTI_WATER_METER_CONTROLLER,
    ATTR_DEVICE_SPRINKLER,
    ATTR_DEVICE_SPRINKLER_V2,
    ATTR_DEVICE_WATER_METER_CONTROLLER,
)
from yolink.device import YoLinkDevice
from yolink.device_feature import DeviceFeature
from yolink.devices import (
    YoLinkSprinkler,
    YoLinkSprinklerV2,
    YoLinkWaterMeterController,
    YoLinkWaterMeterMultiController,
)

from homeassistant.components.valve import (
    ValveDeviceClass,
    ValveEntity,
    ValveEntityDescription,
    ValveEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import YoLinkConfigEntry, YoLinkCoordinator
from .entity import YoLinkEntity


@dataclass(frozen=True)
class YoLinkValveEntityDescription(ValveEntityDescription):
    """YoLink ValveEntityDescription."""

    exists_fn: Callable[[YoLinkDevice], bool] = lambda _: True
    value: Callable = lambda state: state
    channel_index: int | None = None
    should_update_entity: Callable = lambda state: True
    is_available: Callable[[YoLinkDevice, dict[str, Any]], bool] = (
        lambda device, state: True
    )


def sprinkler_valve_available(device: YoLinkDevice, data: dict[str, Any]) -> bool:
    """Check if sprinkler valve is available."""
    if device.type == ATTR_DEVICE_SPRINKLER_V2:
        return True
    if (state := data.get("state")) is not None and (
        mode := state.get("mode")
    ) is not None:
        return mode == "manual"
    return False


DEVICE_TYPES: tuple[YoLinkValveEntityDescription, ...] = (
    YoLinkValveEntityDescription(
        key="valve_state",
        translation_key="meter_valve_state",
        device_class=ValveDeviceClass.WATER,
        value=lambda value: value != "open" if value is not None else None,
        exists_fn=lambda device: (
            device.type == ATTR_DEVICE_WATER_METER_CONTROLLER
            and device.supports_any_feature(DeviceFeature.VALVE)
        ),
        should_update_entity=lambda value: value is not None,
    ),
    YoLinkValveEntityDescription(
        key="valve_1_state",
        translation_key="meter_valve_1_state",
        device_class=ValveDeviceClass.WATER,
        value=lambda value: value != "open" if value is not None else None,
        exists_fn=lambda device: (
            device.type == ATTR_DEVICE_MULTI_WATER_METER_CONTROLLER
            and device.supports_any_feature(DeviceFeature.VALVE)
        ),
        should_update_entity=lambda value: value is not None,
        channel_index=0,
    ),
    YoLinkValveEntityDescription(
        key="valve_2_state",
        translation_key="meter_valve_2_state",
        device_class=ValveDeviceClass.WATER,
        value=lambda value: value != "open" if value is not None else None,
        exists_fn=lambda device: (
            device.type == ATTR_DEVICE_MULTI_WATER_METER_CONTROLLER
            and device.supports_any_feature(DeviceFeature.VALVE)
        ),
        should_update_entity=lambda value: value is not None,
        channel_index=1,
    ),
    YoLinkValveEntityDescription(
        key="valve",
        translation_key="sprinkler_valve",
        device_class=ValveDeviceClass.WATER,
        value=lambda value: value is False if value is not None else None,
        exists_fn=lambda device: (
            device.type in (ATTR_DEVICE_SPRINKLER, ATTR_DEVICE_SPRINKLER_V2)
            and device.supports_any_feature(DeviceFeature.VALVE)
        ),
        should_update_entity=lambda value: value is not None,
        is_available=sprinkler_valve_available,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: YoLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up YoLink valve from a config entry."""
    device_coordinators = config_entry.runtime_data.device_coordinators
    async_add_entities(
        YoLinkValveEntity(config_entry, device_coordinator, description)
        for device_coordinator in device_coordinators.values()
        for description in DEVICE_TYPES
        if description.exists_fn(device_coordinator.device)
    )


class YoLinkValveEntity(YoLinkEntity, ValveEntity):
    """YoLink Valve Entity."""

    entity_description: YoLinkValveEntityDescription

    def __init__(
        self,
        config_entry: YoLinkConfigEntry,
        coordinator: YoLinkCoordinator,
        description: YoLinkValveEntityDescription,
    ) -> None:
        """Init YoLink valve."""
        super().__init__(config_entry, coordinator)
        self._attr_supported_features = (
            ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE
        )
        self.entity_description = description
        self._attr_unique_id = self._unique_id(f" {self.entity_description.key}")

    @callback
    @override
    def update_entity_state(self, state: dict[str, str | list[str]]) -> None:
        """Update HA Entity State."""
        if (
            attr_val := self.entity_description.value(
                state.get(self.entity_description.key)
            )
        ) is None and self.entity_description.should_update_entity(attr_val) is False:
            return
        if self.entity_description.is_available(self.coordinator.device, state) is True:
            self._attr_is_closed = attr_val
            self._attr_available = True
        else:
            self._attr_available = False
        self.async_write_ha_state()

    async def _async_set_valve(self, opened: bool) -> None:
        """Change valve state."""
        device = self.coordinator.device
        if (
            device.is_support_mode_switching()
            and device.current_net_type == ATTR_DEVICE_MODEL_A
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="valve_inoperable_currently"
            )
        if (channel := self.entity_description.channel_index) is not None:
            multi_meter = cast(YoLinkWaterMeterMultiController, device)
            await self.coordinator.async_execute(multi_meter.set_valve(channel, opened))
        else:
            valve = cast(
                YoLinkSprinkler | YoLinkSprinklerV2 | YoLinkWaterMeterController, device
            )
            await self.coordinator.async_execute(valve.set_valve(opened))
        self._attr_is_closed = not opened
        self.async_write_ha_state()

    @override
    async def async_open_valve(self) -> None:
        """Open the valve."""
        await self._async_set_valve(True)

    @override
    async def async_close_valve(self) -> None:
        """Close valve."""
        await self._async_set_valve(False)

    @property
    @override
    def available(self) -> bool:
        """Return true is device is available."""
        return self._attr_available and super().available
