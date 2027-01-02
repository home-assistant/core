"""Switch to control the night time setting of an LG soundbar."""

from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LGSoundbarConfigEntry, TemescalBridge
from .const import KEY_NIGHT_TIME, MSG_SETTING_VIEW_INFO
from .entity import LGSoundbarEntity


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LGSoundbarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switch from a config entry created in the integrations UI."""
    bridge = config_entry.runtime_data
    unique_id = config_entry.unique_id or config_entry.entry_id
    added = False
    stopped = False

    @callback
    def async_add_switch_when_confirmed() -> None:
        """Create the switch on the event loop once support is confirmed."""
        nonlocal added
        if (
            added
            or stopped
            or config_entry.state
            not in (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.LOADED)
            or not bridge.night_time_confirmed
        ):
            return
        # A report between registering the listener and the immediate check
        # can schedule this twice; the guard makes creation one-shot.
        added = True
        bridge.remove_listener(add_switch_when_confirmed)
        async_add_entities([LGNightTimeSwitch(bridge, unique_id)])

    def add_switch_when_confirmed(response: dict[str, Any]) -> None:
        """Schedule discovery on the event loop after support is confirmed."""
        if bridge.night_time_confirmed:
            hass.add_job(async_add_switch_when_confirmed)

    @callback
    def stop_discovery() -> None:
        """Stop discovery when the entry unloads."""
        nonlocal stopped
        stopped = True
        bridge.remove_listener(add_switch_when_confirmed)

    # Register before checking so an intervening report cannot be missed.
    config_entry.async_on_unload(stop_discovery)
    bridge.add_listener(add_switch_when_confirmed)
    async_add_switch_when_confirmed()


class LGNightTimeSwitch(LGSoundbarEntity, SwitchEntity):
    """Representation of the night time setting of an LG soundbar."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "night_time"

    def __init__(self, bridge: TemescalBridge, unique_id: str) -> None:
        """Initialize the switch."""
        super().__init__(bridge, unique_id)
        self._attr_unique_id = f"{unique_id}_night_time"

    @override
    def handle_event(self, response: dict[str, Any]) -> None:
        """Handle responses from the speakers."""
        data = response.get("data") or {}
        if response.get("msg") == MSG_SETTING_VIEW_INFO and KEY_NIGHT_TIME in data:
            self.schedule_update_ha_state()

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
