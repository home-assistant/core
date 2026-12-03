"""Switch to control the night time setting of an LG soundbar."""

from functools import partial
from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LGSoundbarConfigEntry, TemescalBridge
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LGSoundbarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switch from a config entry created in the integrations UI."""
    bridge = config_entry.runtime_data
    unique_id = config_entry.unique_id or config_entry.entry_id
    added = False

    @callback
    def async_add_switch_when_confirmed() -> None:
        """Create the switch on the event loop once support is confirmed."""
        nonlocal added
        if added or not bridge.night_time_confirmed:
            return
        # A report between registering the listener and the immediate check
        # can schedule this twice; the guard makes creation one-shot.
        added = True
        bridge.remove_listener(add_switch_when_confirmed)
        async_add_entities([LGNightTimeSwitch(bridge, unique_id)])

    def add_switch_when_confirmed(response: dict[str, Any] | None = None) -> None:
        """Schedule the confirmation check on the event loop.

        Registered as the bridge listener, which temescal invokes on its
        receiver thread, and also called directly for a device that has
        already confirmed.
        """
        hass.add_job(async_add_switch_when_confirmed)

    # Register before checking the flag so a report between the two cannot
    # be lost; the flag is sticky, so an already-confirmed device creates
    # the switch on this immediate call.
    config_entry.async_on_unload(
        partial(bridge.remove_listener, add_switch_when_confirmed)
    )
    bridge.add_listener(add_switch_when_confirmed)
    add_switch_when_confirmed(None)


class LGNightTimeSwitch(SwitchEntity):
    """Representation of the night time setting of an LG soundbar."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "night_time"

    def __init__(self, bridge: TemescalBridge, unique_id: str) -> None:
        """Initialize the switch."""
        self._bridge = bridge
        self._attr_unique_id = f"{unique_id}_night_time"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)}, name=bridge.host
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register the callback after hass is ready for it."""
        # Registered first so it also runs when the addition is aborted.
        self.async_on_remove(partial(self._bridge.remove_listener, self.handle_event))
        self._bridge.add_listener(self.handle_event)

    def handle_event(self, response: dict[str, Any]) -> None:
        """Handle responses from the speakers."""
        self.schedule_update_ha_state()

    def update(self) -> None:
        """Ask the device to report its current state.

        Called by Home Assistant on forced refreshes; state changes otherwise
        arrive through the device's event stream.
        """
        self._bridge.refresh()

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether night time is enabled."""
        return self._bridge.night_time_state

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Enable night time."""
        self._bridge.set_night_time(True)

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Disable night time."""
        self._bridge.set_night_time(False)
