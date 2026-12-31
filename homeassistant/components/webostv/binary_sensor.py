"""Support for LG webOS TV HDMI binary sensors."""

from typing import Final, override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WebOsTvConfigEntry
from .entity import WebOsTvEntity

PARALLEL_UPDATES = 0

_DESCRIPTIONS: Final = (
    BinarySensorEntityDescription(
        key="signal",
        translation_key="hdmi_signal",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
    BinarySensorEntityDescription(
        key="5v",
        translation_key="hdmi_5v",
        device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WebOsTvConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the LG webOS TV binary sensor platform."""
    coordinator = entry.runtime_data

    @callback
    def _async_add_sensors() -> None:
        """Add sensors for the HDMI ports reported on connection."""
        async_add_entities(
            HDMIStatus(entry, port, description)
            for port, info in coordinator.client.tv_state.hdmi_signal_info.items()
            # The TV includes a boolean returnValue alongside the port dictionaries.
            if isinstance(info, dict)
            for description in _DESCRIPTIONS
            if description.key in info
        )

    coordinator.async_on_connected(_async_add_sensors)


class HDMIStatus(WebOsTvEntity, BinarySensorEntity):
    """Represent an HDMI input's signal or 5 V power status."""

    def __init__(
        self,
        entry: WebOsTvConfigEntry,
        port: str,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize the HDMI binary sensor."""
        super().__init__(entry)
        self._port = port
        self.entity_description = description
        self._attr_unique_id = f"{entry.unique_id}_{port.lower()}_{description.key}"
        self._attr_translation_placeholders = {"port": port}

    @property
    @override
    def available(self) -> bool:
        """Return whether the TV reports this HDMI status."""
        return (
            super().available and self._client.tv_state.is_on and self.is_on is not None
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the HDMI input has a signal or 5 V power."""
        info = self._client.tv_state.hdmi_signal_info.get(self._port)
        key = self.entity_description.key
        if not isinstance(info, dict) or key not in info:
            return None
        value: str = info[key]
        return value.lower() == "true"
