"""Event entities for the keys of a Keyboard Remote device."""

from typing import override

from homeassistant.components.event import (
    ButtonEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import KeyboardRemoteConfigEntry, get_key_names
from .const import CONF_KEYS, DOMAIN, KEY_VALUE

PARALLEL_UPDATES = 0

# Autorepeat (key_hold) is not an edge of the key, so it is not mapped
KEY_VALUE_EVENT_TYPE = {
    KEY_VALUE["key_down"]: ButtonEventType.PRESS_START,
    KEY_VALUE["key_up"]: ButtonEventType.PRESS_END,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KeyboardRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up an event entity for each selected key."""
    codes = [int(code) for code in entry.options[CONF_KEYS]]
    names = await hass.async_add_executor_job(get_key_names, codes)
    entities = [KeyboardRemoteKeyEvent(entry, code, names[code]) for code in codes]

    # Keys the user deselected in the options
    unique_ids = {entity.unique_id for entity in entities}
    entity_registry = er.async_get(hass)
    for entity_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if entity_entry.unique_id not in unique_ids:
            entity_registry.async_remove(entity_entry.entity_id)

    async_add_entities(entities)


class KeyboardRemoteKeyEvent(EventEntity):
    """A key of an input device."""

    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = [ButtonEventType.PRESS_START, ButtonEventType.PRESS_END]
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, entry: KeyboardRemoteConfigEntry, code: int, name: str | None
    ) -> None:
        """Initialize the event entity of one key."""
        self._handler = entry.runtime_data
        self._code = code
        self._attr_unique_id = f"{entry.entry_id}_{code}"
        if name is not None:
            self._attr_name = name
        else:
            self._attr_translation_key = "unnamed_key"
            self._attr_translation_placeholders = {"code": str(code)}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name=entry.title
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the input device is connected."""
        return super().available and self._handler.is_monitoring

    @override
    async def async_added_to_hass(self) -> None:
        """Listen for the key and for the device connecting and disconnecting."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._handler.async_add_key_listener(self._async_handle_key)
        )
        self.async_on_remove(
            self._handler.async_add_connection_listener(self.async_write_ha_state)
        )

    @callback
    def _async_handle_key(self, code: int, value: int) -> None:
        if code != self._code:
            return
        if (event_type := KEY_VALUE_EVENT_TYPE.get(value)) is None:
            return
        self._trigger_event(event_type)
        self.async_write_ha_state()
