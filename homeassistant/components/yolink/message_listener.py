"""Dispatch YoLink device reports."""

from typing import Any, override

from yolink.const import ATTR_DEVICE_SMART_REMOTER, ATTR_DEVICE_SWITCH
from yolink.device import YoLinkDevice
from yolink.message_listener import MessageListener

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import CONF_LONG_PRESS, CONF_SHORT_PRESS, DOMAIN, YOLINK_EVENT
from .coordinator import YoLinkConfigEntry


class YoLinkHomeMessageListener(MessageListener):
    """Dispatch device reports and fire button events."""

    def __init__(self, hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
        """Initialize the YoLink home message listener."""
        self._hass = hass
        self._entry = entry

    @override
    def on_message(self, device: YoLinkDevice, data: dict[str, Any]) -> None:
        """Handle a YoLink device report."""
        if self._entry.state is not ConfigEntryState.LOADED or not (
            device_coordinator := self._entry.runtime_data.device_coordinators.get(
                device.id
            )
        ):
            return

        device_coordinator.async_handle_report(data)
        if (
            device_coordinator.device.type
            in (ATTR_DEVICE_SMART_REMOTER, ATTR_DEVICE_SWITCH)
            and (event := data.get("event")) is not None
        ):
            device_registry = dr.async_get(self._hass)
            device_entry = device_registry.async_get_device_by_identifier(
                (DOMAIN, device.id), self._entry.entry_id
            )
            if device_entry is None:
                return
            press_type = (
                CONF_SHORT_PRESS if event["type"] == "Press" else CONF_LONG_PRESS
            )
            self._hass.bus.async_fire(
                YOLINK_EVENT,
                {
                    CONF_TYPE: f"button_{event['keyMask']}_{press_type}",
                    CONF_DEVICE_ID: device_entry.id,
                },
            )
