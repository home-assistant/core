"""The Bluetooth LE Tracker integration."""

from datetime import datetime, timedelta
from types import MappingProxyType

from lru import LRU

from homeassistant.components import bluetooth
from homeassistant.components.device_tracker import CONF_SCAN_INTERVAL, CONF_TRACK_NEW
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_TRACK_BATTERY,
    CONF_TRACK_BATTERY_INTERVAL,
    DEFAULT_BATTERY_INTERVAL_HOURS,
    MIN_SEEN_NEW,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_DEVICE,
)

PLATFORMS = [Platform.DEVICE_TRACKER, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a Bluetooth LE tracker."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    pending_internal_updates = 0

    async def _async_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
        nonlocal pending_internal_updates
        if pending_internal_updates:
            pending_internal_updates -= 1
            return
        await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_updated))

    if not entry.options[CONF_TRACK_NEW]:
        return

    seen: LRU[str, tuple[float, int, str]] = LRU(2048)

    @callback
    def _async_scan(now: datetime | None = None) -> None:
        nonlocal pending_internal_updates
        configured = {
            subentry.unique_id
            for subentry in entry.get_subentries_of_type(SUBENTRY_DEVICE)
        }
        for info in bluetooth.async_discovered_service_info(hass, False):
            address = info.address
            if address in configured:
                continue
            previous_time, count, previous_name = seen.get(address, (-1, 0, ""))
            if info.time == previous_time:
                continue
            count += 1
            name = (info.name or previous_name).strip("\x00")
            seen[address] = (info.time, count, name)
            if count < MIN_SEEN_NEW:
                continue
            subentry = ConfigSubentry(
                subentry_type=SUBENTRY_DEVICE,
                unique_id=address,
                title=name or address,
                data=MappingProxyType(
                    {
                        CONF_ADDRESS: address,
                        CONF_TRACK_BATTERY: False,
                        CONF_TRACK_BATTERY_INTERVAL: DEFAULT_BATTERY_INTERVAL_HOURS,
                    }
                ),
            )
            pending_internal_updates += 1
            hass.config_entries.async_add_subentry(entry, subentry)
            configured.add(address)
            async_dispatcher_send(hass, SIGNAL_DEVICE_ADDED, subentry)

    entry.async_on_unload(
        async_track_time_interval(
            hass, _async_scan, timedelta(seconds=entry.options[CONF_SCAN_INTERVAL])
        )
    )
    _async_scan()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a Bluetooth LE tracker."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
