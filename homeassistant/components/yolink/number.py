"""YoLink device number type config settings."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast, override

from yolink.const import ATTR_DEVICE_SPEAKER_HUB
from yolink.device import YoLinkDevice
from yolink.device_feature import DeviceFeature
from yolink.devices import YoLinkSpeakerHub

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import YoLinkConfigEntry, YoLinkCoordinator
from .entity import YoLinkEntity

OPTIONS_VOLUME = "options_volume"


@dataclass(frozen=True, kw_only=True)
class YoLinkNumberTypeConfigEntityDescription(NumberEntityDescription):
    """YoLink NumberEntity description."""

    exists_fn: Callable[[YoLinkDevice], bool]
    should_update_entity: Callable
    value: Callable


def get_volume_value(state: dict[str, Any]) -> int | None:
    """Get volume option."""
    if (options := state.get("options")) is not None:
        return options.get("volume")
    return None


DEVICE_CONFIG_DESCRIPTIONS: tuple[YoLinkNumberTypeConfigEntityDescription, ...] = (
    YoLinkNumberTypeConfigEntityDescription(
        key=OPTIONS_VOLUME,
        translation_key="config_volume",
        native_min_value=1,
        native_max_value=16,
        mode=NumberMode.SLIDER,
        native_step=1.0,
        exists_fn=lambda device: (
            device.type == ATTR_DEVICE_SPEAKER_HUB
            and device.supports_any_feature(DeviceFeature.VOLUME)
        ),
        should_update_entity=lambda value: value is not None,
        value=get_volume_value,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: YoLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up device number type config option entity from a config entry."""
    device_coordinators = config_entry.runtime_data.device_coordinators
    async_add_entities(
        YoLinkNumberTypeConfigEntity(
            config_entry,
            device_coordinator,
            description,
        )
        for device_coordinator in device_coordinators.values()
        for description in DEVICE_CONFIG_DESCRIPTIONS
        if description.exists_fn(device_coordinator.device)
    )


class YoLinkNumberTypeConfigEntity(YoLinkEntity, NumberEntity):
    """YoLink number type config Entity."""

    entity_description: YoLinkNumberTypeConfigEntityDescription

    def __init__(
        self,
        config_entry: YoLinkConfigEntry,
        coordinator: YoLinkCoordinator,
        description: YoLinkNumberTypeConfigEntityDescription,
    ) -> None:
        """Init YoLink device number type config entities."""
        super().__init__(config_entry, coordinator)
        self.entity_description = description
        self._attr_unique_id = self._unique_id(f" {description.key}")

    @callback
    @override
    def update_entity_state(self, state: dict) -> None:
        """Update HA Entity State."""
        if (
            attr_val := self.entity_description.value(state)
        ) is None and self.entity_description.should_update_entity(attr_val) is False:
            return
        self._attr_native_value = attr_val
        self.async_write_ha_state()

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        if (
            self.coordinator.device.type == ATTR_DEVICE_SPEAKER_HUB
            and self.entity_description.key == OPTIONS_VOLUME
        ):
            device = cast(YoLinkSpeakerHub, self.coordinator.device)
            await self.coordinator.async_execute(device.set_volume(value))
            self._attr_native_value = value
            self.async_write_ha_state()
