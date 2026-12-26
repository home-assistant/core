"""The Bluetooth LE Tracker integration."""

from datetime import datetime, timedelta
from types import MappingProxyType

from lru import LRU

from homeassistant.components import bluetooth
from homeassistant.components.device_tracker.legacy import CONF_TRACK_NEW
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_EXCLUDED_ADDRESSES,
    CONF_TRACK_BATTERY,
    MIN_SEEN_NEW,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_DEVICE,
)
from .helpers import normalize_address

PLATFORMS = [Platform.DEVICE_TRACKER]
DEFAULT_SCAN_INTERVAL = 12


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a Bluetooth LE tracker."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    pending_internal_updates = 0
    configured_addresses = {
        normalize_address(subentry.unique_id) or subentry.unique_id
        for subentry in entry.get_subentries_of_type(SUBENTRY_DEVICE)
    }

    async def _async_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
        nonlocal pending_internal_updates
        nonlocal configured_addresses
        current_addresses = {
            normalize_address(subentry.unique_id) or subentry.unique_id
            for subentry in entry.get_subentries_of_type(SUBENTRY_DEVICE)
        }
        removed_addresses = configured_addresses - current_addresses
        added_addresses = current_addresses - configured_addresses
        configured_addresses = current_addresses
        if pending_internal_updates:
            pending_internal_updates -= 1
            return
        excluded_addresses = {
            normalize_address(address) or address
            for address in entry.options.get(CONF_EXCLUDED_ADDRESSES, [])
        }
        if removed_addresses:
            excluded_addresses.update(removed_addresses)
        if added_addresses:
            excluded_addresses.difference_update(added_addresses)
        if excluded_addresses != set(entry.options.get(CONF_EXCLUDED_ADDRESSES, [])):
            pending_internal_updates += 1
            hass.config_entries.async_update_entry(
                entry,
                options={
                    **entry.options,
                    CONF_EXCLUDED_ADDRESSES: sorted(excluded_addresses),
                },
            )
        await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_updated))

    if not entry.options[CONF_TRACK_NEW]:
        return

    seen: LRU[str, tuple[float, int, str]] = LRU(2048)
    excluded_addresses = {
        normalize_address(address) or address
        for address in entry.options.get(CONF_EXCLUDED_ADDRESSES, [])
    }

    @callback
    def _async_scan(now: datetime | None = None) -> None:
        nonlocal pending_internal_updates
        configured = {
            normalize_address(subentry.unique_id) or subentry.unique_id
            for subentry in entry.get_subentries_of_type(SUBENTRY_DEVICE)
        }
        for info in bluetooth.async_discovered_service_info(hass, False):
            address = info.address
            unique_id = normalize_address(address) or address
            if unique_id in configured or unique_id in excluded_addresses:
                continue
            previous_time, count, previous_name = seen.get(unique_id, (-1, 0, ""))
            if info.time == previous_time:
                continue
            count += 1
            name = (info.name or previous_name).strip("\x00")
            seen[unique_id] = (info.time, count, name)
            if count < MIN_SEEN_NEW:
                continue
            subentry = ConfigSubentry(
                subentry_type=SUBENTRY_DEVICE,
                unique_id=unique_id,
                title=name or address,
                data=MappingProxyType(
                    {
                        CONF_ADDRESS: address,
                        CONF_TRACK_BATTERY: False,
                    }
                ),
            )
            pending_internal_updates += 1
            hass.config_entries.async_add_subentry(entry, subentry)
            configured.add(unique_id)
            async_dispatcher_send(hass, SIGNAL_DEVICE_ADDED, subentry)

    entry.async_on_unload(
        async_track_time_interval(
            hass, _async_scan, timedelta(seconds=DEFAULT_SCAN_INTERVAL)
        )
    )
    _async_scan()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a Bluetooth LE tracker."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
