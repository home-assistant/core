"""Support for Nanoleaf event entity."""

from typing import override

from homeassistant.components.event import (
    DOMAIN as EVENT_DOMAIN,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, PANEL_GESTURE_EVENT_TYPES, SIGNAL_PANEL_TAP, TOUCH_MODELS
from .coordinator import NanoleafConfigEntry, NanoleafCoordinator
from .entity import NanoleafEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NanoleafConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Nanoleaf event."""
    coordinator = entry.runtime_data
    if coordinator.nanoleaf.model not in TOUCH_MODELS:
        return

    # The touch panel IDs are not in the panel layout on every model, so a panel
    # gets its entity the first time it is tapped. Panels tapped before are
    # restored from the entity registry.
    serial_no = coordinator.nanoleaf.serial_no
    signal = SIGNAL_PANEL_TAP.format(serial_no)
    prefix = f"{serial_no}_panel_"
    registry = er.async_get(hass)
    async_add_entities(
        [
            NanoleafGestureEvent(coordinator),
            *(
                NanoleafPanelEvent(
                    coordinator, int(entity_entry.unique_id.removeprefix(prefix))
                )
                for entity_entry in er.async_entries_for_config_entry(
                    registry, entry.entry_id
                )
                if entity_entry.domain == EVENT_DOMAIN
                and entity_entry.unique_id.startswith(prefix)
            ),
        ]
    )

    @callback
    def _async_panel_tapped(panel_id: int, gesture: str) -> None:
        """Fire the panel's entity, creating it on the panel's first tap."""
        if registry.async_get_entity_id(EVENT_DOMAIN, DOMAIN, f"{prefix}{panel_id}"):
            async_dispatcher_send(hass, f"{signal}_{panel_id}", gesture)
            return
        async_add_entities([NanoleafPanelEvent(coordinator, panel_id, gesture)])

    entry.async_on_unload(async_dispatcher_connect(hass, signal, _async_panel_tapped))


class NanoleafGestureEvent(NanoleafEntity, EventEntity):
    """Representation of a Nanoleaf event entity."""

    _attr_event_types = [
        "single_tap",
        "double_tap",
        "swipe_up",
        "swipe_down",
        "swipe_left",
        "swipe_right",
    ]
    _attr_translation_key = "touch"

    def __init__(self, coordinator: NanoleafCoordinator) -> None:
        """Initialize the Nanoleaf event entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._nanoleaf.serial_no}_gesture"

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to Nanoleaf events."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"nanoleaf_gesture_{self._nanoleaf.serial_no}",
                self._async_handle_event,
            )
        )

    @callback
    def _async_handle_event(self, gesture: str) -> None:
        """Handle the event."""
        self._trigger_event(gesture)
        self.async_write_ha_state()


class NanoleafPanelEvent(NanoleafEntity, EventEntity):
    """Taps on one touch panel of a Nanoleaf device."""

    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = [*PANEL_GESTURE_EVENT_TYPES.values()]
    _attr_translation_key = "panel"

    def __init__(
        self,
        coordinator: NanoleafCoordinator,
        panel_id: int,
        first_gesture: str | None = None,
    ) -> None:
        """Initialize the panel event entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._nanoleaf.serial_no}_panel_{panel_id}"
        self._attr_translation_placeholders = {"panel_id": str(panel_id)}
        self._panel_id = panel_id
        self._first_gesture = first_gesture

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to taps on this panel and fire the tap that created it."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_PANEL_TAP.format(self._nanoleaf.serial_no)}_{self._panel_id}",
                self._async_handle_tap,
            )
        )
        if self._first_gesture is not None:
            # State writes are discarded until the entity is fully added
            self.async_on_remove(
                self.hass.loop.call_soon(
                    self._async_handle_tap, self._first_gesture
                ).cancel
            )
            self._first_gesture = None

    @callback
    def _async_handle_tap(self, gesture: str) -> None:
        """Handle a tap on this panel."""
        self._trigger_event(PANEL_GESTURE_EVENT_TYPES[gesture])
        self.async_write_ha_state()
