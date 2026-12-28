"""Support for Yale Access Bluetooth selects."""

from typing import override

from yalexs_ble import ConnectionInfo, LockInfo, LockState
from yalexs_ble.const import AutoLockMode

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import YALEXSBLEConfigEntry
from .entity import YALEXSBLEEntity
from .models import YaleXSBLEData

AUTO_LOCK_WHEN_OPTIONS = {
    "instant": AutoLockMode.INSTANT,
    "on_timer": AutoLockMode.TIMER,
}


def _timing_option(seconds: int) -> str:
    """Return the translation key for a duration."""
    minutes, seconds = divmod(seconds, 60)
    if not minutes:
        return f"{seconds}_s"
    if not seconds:
        return f"{minutes}_min"
    return f"{minutes}_min_{seconds}_s"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: YALEXSBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Yale Access Bluetooth selects."""
    async_add_entities(
        [
            YaleXSBLEAutoLockWhenSelect(entry.runtime_data),
            YaleXSBLEAutoLockTimingSelect(entry.runtime_data),
            YaleXSBLERelockTimingSelect(entry.runtime_data),
        ]
    )


class YaleXSBLEAutoLockWhenSelect(YALEXSBLEEntity, SelectEntity):
    """Yale Access Bluetooth auto-lock when select."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "auto_lock_when"
    _attr_options = list(AUTO_LOCK_WHEN_OPTIONS)

    def __init__(self, data: YaleXSBLEData) -> None:
        """Initialize the select."""
        super().__init__(data)
        self._attr_unique_id = f"{self._device.address}_auto_lock_when"

    @callback
    @override
    def _async_update_state(
        self, new_state: LockState, lock_info: LockInfo, connection_info: ConnectionInfo
    ) -> None:
        """Update the state."""
        super()._async_update_state(new_state, lock_info, connection_info)
        if new_state.auto_lock is None or new_state.auto_lock.mode is AutoLockMode.OFF:
            self._attr_available = False
            self._attr_current_option = None
        elif new_state.auto_lock.mode is AutoLockMode.TIMER:
            self._attr_current_option = "on_timer"
        else:
            self._attr_current_option = "instant"

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the auto-lock mode."""
        await self._device.set_auto_lock_mode(AUTO_LOCK_WHEN_OPTIONS[option])


class YaleXSBLETimingSelect(YALEXSBLEEntity, SelectEntity):
    """Base class for Yale Access Bluetooth timing selects."""

    _attr_entity_category = EntityCategory.CONFIG
    _mode: AutoLockMode

    def __init__(self, data: YaleXSBLEData) -> None:
        """Initialize the select."""
        self._durations = {
            _timing_option(seconds): seconds
            for seconds in data.lock.auto_lock_durations
            if seconds
        }
        self._attr_options = list(self._durations)
        super().__init__(data)

    @callback
    @override
    def _async_update_state(
        self, new_state: LockState, lock_info: LockInfo, connection_info: ConnectionInfo
    ) -> None:
        """Update the state."""
        super()._async_update_state(new_state, lock_info, connection_info)
        if not (setting := new_state.auto_lock) or setting.mode is not self._mode:
            self._attr_available = False
            self._attr_current_option = None
            return
        option = _timing_option(setting.duration)
        self._attr_current_option = option if option in self._durations else None

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the timing."""
        await self._device.set_auto_lock_duration(self._durations[option])


class YaleXSBLEAutoLockTimingSelect(YaleXSBLETimingSelect):
    """Yale Access Bluetooth auto-lock timing select."""

    _attr_translation_key = "auto_lock_timing"
    _mode = AutoLockMode.TIMER

    def __init__(self, data: YaleXSBLEData) -> None:
        """Initialize the select."""
        super().__init__(data)
        self._attr_unique_id = f"{self._device.address}_auto_lock_timing"


class YaleXSBLERelockTimingSelect(YaleXSBLETimingSelect):
    """Yale Access Bluetooth re-lock timing select."""

    _attr_translation_key = "relock_timing"
    _mode = AutoLockMode.INSTANT

    def __init__(self, data: YaleXSBLEData) -> None:
        """Initialize the select."""
        super().__init__(data)
        self._attr_unique_id = f"{self._device.address}_relock_timing"
