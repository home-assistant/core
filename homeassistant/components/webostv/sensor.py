"""Support for LG webOS TV sensors."""

from typing import override

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WebOsTvConfigEntry
from .entity import WebOsTvEntity

PARALLEL_UPDATES = 0

SCREEN_STATES = {
    "Active": "active",
    "Screen Saver": "screen_saver",
    "Screen Off": "screen_off",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WebOsTvConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the LG webOS TV sensor platform."""
    async_add_entities([LgWebOSScreenStateSensorEntity(entry)])


class LgWebOSScreenStateSensorEntity(WebOsTvEntity, SensorEntity):
    """Representation of a LG webOS TV screen state sensor."""

    _attr_translation_key = "screen_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(SCREEN_STATES.values())
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry: WebOsTvConfigEntry) -> None:
        """Initialize the screen state sensor entity."""
        super().__init__(entry)
        self._attr_unique_id = f"{entry.unique_id}_screen_state"

    @property
    @override
    def available(self) -> bool:
        """Return true if the TV is on and reports its power state."""
        return (
            super().available
            and self._client.tv_state.is_on
            and bool(self._client.tv_state.power_state)
        )

    @property
    @override
    def native_value(self) -> str | None:
        """Return the screen state."""
        state = self._client.tv_state.power_state.get("state")
        return SCREEN_STATES.get(state) if isinstance(state, str) else None
