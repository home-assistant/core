"""Support for SamsungTV binary sensors."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SamsungTVConfigEntry, SamsungTVDataUpdateCoordinator
from .entity import SamsungTVEntity

# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0

ART_MODE_DESCRIPTION = BinarySensorEntityDescription(
    key="art_mode",
    translation_key="art_mode",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungTVConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SamsungTV binary sensors from a config entry."""
    coordinator = entry.runtime_data

    if not coordinator.bridge.art_mode_support_unknown:
        if coordinator.bridge.supports_art_mode:
            async_add_entities(
                [SamsungTVArtModeBinarySensor(coordinator, ART_MODE_DESCRIPTION)]
            )
        return

    # The TV was unreachable during setup, so its device info (which tells us
    # whether it is a Frame) is not known yet. Wait for the first update that
    # has it, then add the sensor if the TV supports art mode.
    added: set[str] = set()

    @callback
    def _async_add_when_supported() -> None:
        if added or coordinator.bridge.art_mode_support_unknown:
            return
        added.add(ART_MODE_DESCRIPTION.key)
        if coordinator.bridge.supports_art_mode:
            async_add_entities(
                [SamsungTVArtModeBinarySensor(coordinator, ART_MODE_DESCRIPTION)]
            )

    entry.async_on_unload(coordinator.async_add_listener(_async_add_when_supported))


class SamsungTVArtModeBinarySensor(SamsungTVEntity, BinarySensorEntity):
    """Binary sensor showing whether a Frame TV is in art mode."""

    def __init__(
        self,
        coordinator: SamsungTVDataUpdateCoordinator,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize the art mode binary sensor."""
        super().__init__(coordinator=coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{self._attr_unique_id}_{description.key}"
        self._attr_is_on = coordinator.art_mode

    @property
    @override
    def available(self) -> bool:
        """Return True if the art mode is known, also while the TV is off."""
        return self.coordinator.last_update_success and not self._bridge.auth_failed

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle data update."""
        self._attr_is_on = self.coordinator.art_mode
        self.async_write_ha_state()
