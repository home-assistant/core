"""Support for SamsungTV binary sensors."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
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
    _ArtModeSensorAdder(entry, coordinator, async_add_entities)


class _ArtModeSensorAdder:
    """Add the art mode sensor once Frame support is known, then stop listening."""

    def __init__(
        self,
        entry: SamsungTVConfigEntry,
        coordinator: SamsungTVDataUpdateCoordinator,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Start listening for coordinator updates."""
        self._coordinator = coordinator
        self._async_add_entities = async_add_entities
        self._remove_listener: CALLBACK_TYPE | None = coordinator.async_add_listener(
            self._async_check
        )
        entry.async_on_unload(self._async_stop)

    @callback
    def _async_stop(self) -> None:
        """Remove the coordinator listener if it is still registered."""
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None

    @callback
    def _async_check(self) -> None:
        """Add the sensor when Frame support becomes known."""
        if self._coordinator.bridge.art_mode_support_unknown:
            return
        self._async_stop()
        if self._coordinator.bridge.supports_art_mode:
            self._async_add_entities(
                [SamsungTVArtModeBinarySensor(self._coordinator, ART_MODE_DESCRIPTION)]
            )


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
