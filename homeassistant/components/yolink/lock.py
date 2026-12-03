"""YoLink Lock V1/V2."""

from typing import Any, cast, override

from yolink.const import ATTR_DEVICE_LOCK_V2
from yolink.device_feature import DeviceFeature
from yolink.devices import YoLinkLock, YoLinkLockV2

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import YoLinkConfigEntry, YoLinkCoordinator
from .entity import YoLinkEntity


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: YoLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up YoLink lock from a config entry."""
    device_coordinators = config_entry.runtime_data.device_coordinators
    entities = [
        YoLinkLockEntity(config_entry, device_coordinator)
        for device_coordinator in device_coordinators.values()
        if device_coordinator.device.supports_any_feature(DeviceFeature.LOCK)
    ]
    async_add_entities(entities)


class YoLinkLockEntity(YoLinkEntity, LockEntity):
    """YoLink Lock Entity."""

    _attr_name = None

    def __init__(
        self,
        config_entry: YoLinkConfigEntry,
        coordinator: YoLinkCoordinator,
    ) -> None:
        """Init YoLink Lock."""
        super().__init__(config_entry, coordinator)
        self._device = cast(YoLinkLock | YoLinkLockV2, coordinator.device)
        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        self._attr_unique_id = self._unique_id("_lock_state")  # pylint: disable=home-assistant-entity-unique-id-redundant-platform

    @callback
    @override
    def update_entity_state(self, state: dict[str, Any]) -> None:
        """Update HA Entity State."""
        state_value = state.get("state")
        if state_value is not None:
            if self.coordinator.device.type == ATTR_DEVICE_LOCK_V2:
                self._attr_is_locked = (
                    state_value["lock"] == "locked" if state_value is not None else None
                )
            else:
                self._attr_is_locked = (
                    state_value == "locked" if state_value is not None else None
                )
            self.async_write_ha_state()

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock device."""
        await self.coordinator.async_execute(self._device.lock())
        self._attr_is_locked = True
        self.async_write_ha_state()

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock device."""
        await self.coordinator.async_execute(self._device.unlock())
        self._attr_is_locked = False
        self.async_write_ha_state()
