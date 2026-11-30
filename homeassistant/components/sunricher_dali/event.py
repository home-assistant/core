"""Platform for Sunricher DALI event entities."""

from typing import override

from PySrDaliGateway import CallbackEventType, Device
from PySrDaliGateway.const import PANEL_CONFIGS
from PySrDaliGateway.types import PanelEventType, PanelStatus

from homeassistant.components.event import (
    ATTR_PRESS_COUNT,
    ButtonEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DaliDeviceEntity
from .types import DaliCenterConfigEntry

PARALLEL_UPDATES = 0

_SUPPORTED_PANEL_TYPES = frozenset({"0302", "0304", "0306", "0308"})

_PANEL_EVENT_MAP: dict[PanelEventType, ButtonEventType] = {
    PanelEventType.PRESS: ButtonEventType.SINGLE_PRESS,
    PanelEventType.DOUBLE_PRESS: ButtonEventType.MULTI_PRESS,
    PanelEventType.HOLD: ButtonEventType.LONG_PRESS_START,
    PanelEventType.RELEASE: ButtonEventType.LONG_PRESS_END,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DaliCenterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Sunricher DALI event entities from config entry."""
    entities = [
        SunricherDaliPanelButtonEvent(hass, device, entry, button_number)
        for device in entry.runtime_data.devices
        if device.dev_type in _SUPPORTED_PANEL_TYPES
        for button_number in range(
            1, PANEL_CONFIGS[device.dev_type]["button_count"] + 1
        )
    ]

    if entities:
        async_add_entities(entities)


class SunricherDaliPanelButtonEvent(DaliDeviceEntity, EventEntity):
    """Representation of a button on a Sunricher DALI-2 push-button panel."""

    _attr_device_class = EventDeviceClass.BUTTON
    _attr_translation_key = "button"
    _attr_event_types: list[str] = [
        ButtonEventType.SINGLE_PRESS,
        ButtonEventType.MULTI_PRESS,
        ButtonEventType.LONG_PRESS_START,
        ButtonEventType.LONG_PRESS_END,
    ]

    def __init__(
        self,
        hass: HomeAssistant,
        device: Device,
        entry: DaliCenterConfigEntry,
        button_number: int,
    ) -> None:
        """Initialize the panel button event entity."""
        super().__init__(hass, device, entry)
        self._button_number = button_number
        self._attr_unique_id = f"{device.unique_id}_button_{button_number}"
        self._attr_translation_placeholders = {"button_number": str(button_number)}

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity addition to Home Assistant."""
        await super().async_added_to_hass()

        self.async_on_remove(
            self._device.register_listener(
                CallbackEventType.PANEL_STATUS, self._handle_panel_status
            )
        )

    @callback
    def _handle_panel_status(self, status: PanelStatus) -> None:
        """Handle panel button status events."""
        if status["key_no"] != self._button_number:
            return
        if (event_type := _PANEL_EVENT_MAP.get(status["event_type"])) is None:
            return

        event_attributes = (
            {ATTR_PRESS_COUNT: 2} if event_type is ButtonEventType.MULTI_PRESS else None
        )
        self._trigger_event(event_type, event_attributes)
        self.async_write_ha_state()
