"""The OpenWrt (ubus) integration."""

import logging

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import UbusConfigEntry, UbusDataUpdateCoordinator
from .hub import hub_manager

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.DEVICE_TRACKER]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the OpenWrt (ubus) integration."""
    # Consolidate one-router-per-entry installs before any entry is set
    # up, so an entry the migration removes is never set up for.
    await hub_manager(hass).async_migrate()
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """React to a change of the entry.

    Core does not reload an entry when its subentries are added, removed
    or changed, so a router change polls right away instead; an option
    change needs no poll, as the presence is recomputed against the new
    options and published.
    """
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    if coordinator.subentries_changed():
        # A removed or rehosted router's stale presence is reconciled
        # and published right away, instead of standing until the
        # tick's final reconcile; the publication reads the options
        # live, so a combined change rides the same publication.
        coordinator.async_reconcile_subentry_change()
        coordinator.async_schedule_subentry_refresh(hass, entry)
    else:
        # The keep-home window and the retention live in the options,
        # so an options-only change recomputes the presence against
        # them and publishes, signalling the trackers and re-arming
        # the expirations on the new deadlines.
        coordinator.async_recompute_presence()


async def async_setup_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Set up the OpenWrt (ubus) entry as the hub, or merge it into one.

    The manager claims the hub for this entry or merges it into the
    reserved one; only an entry which became the hub gets a coordinator.
    """
    manager = hub_manager(hass)
    if await manager.async_entry_setup(entry):
        # This entry was merged into the reserved hub; its routers are
        # tracked there, so this setup is done.
        return
    coordinator = UbusDataUpdateCoordinator(hass, entry)
    # A coordinator only polls while it has a listener; the entity
    # updates are driven by the presence signal, not by it.
    entry.async_on_unload(coordinator.async_add_listener(_async_keep_polling))
    # The update listener must be registered before the first refresh:
    # a router added while the first refresh polls would otherwise wait
    # a full interval for the periodic tick.
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    # The platforms set up before the first refresh, so the trackers
    # are created from its publication.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # A router whose first poll fails does not fail entry setup: it is
    # marked unhealthy and polling continues until it recovers. With
    # polling disabled no interval tick retries a submit the in-flight
    # poll's skip missed, so the entry-owned follow-up runs the first
    # refresh and chases the miss once the poll settles.
    if entry.pref_disable_polling:
        coordinator.async_schedule_subentry_refresh(hass, entry)
    else:
        await coordinator.async_refresh()


def _async_keep_polling() -> None:
    """Keep the coordinator polling; the presence signal drives the updates."""


async def async_unload_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Unload a config entry."""
    # A merged entry set up no platforms and never assigned
    # runtime_data; forwarding the unload would only log spurious
    # platform-unload warnings.
    if getattr(entry, "runtime_data", None) is None:
        return
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Release the hub identity when the hub entry is removed."""
    hub_manager(hass).async_entry_removed(entry)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: UbusConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allow removing a client device which is not currently connected."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    if config_entry.state is not ConfigEntryState.LOADED:
        return True
    coordinator: UbusDataUpdateCoordinator = config_entry.runtime_data
    presence = coordinator.data_or_none
    if presence is None:
        return True
    return all(
        presence.latest_stamp(dr.format_mac(connection), coordinator.consider_home())
        is None
        for connection_type, connection in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    )


async def async_migrate_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Migrate a version-1 entry to the hub-and-subentry schema."""
    hub_manager(hass).async_convert_to_subentry(entry)
