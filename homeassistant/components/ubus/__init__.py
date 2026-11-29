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
    change needs no poll, as the coordinator reads the options live and
    only the trackers need to be signalled.
    """
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    if coordinator.subentries_changed():
        # Drop the removed or rehosted routers' stamps right away, as the
        # refresh below waits for the refresh lock, which an in-flight
        # poll holds up to the request timeout.
        coordinator.async_prune_changed_subentries()
        # The refresh is owned by the entry, so removing the hub mid-poll
        # cancels it instead of letting the old coordinator finish the
        # tick and repair a removed entry.
        entry.async_create_background_task(
            hass,
            coordinator.async_refresh(),
            name=f"{DOMAIN}_subentry_refresh_{entry.entry_id}",
        )
    # The signal and the re-arm run even when a refresh was just
    # scheduled, as the change can touch subentries and options at once,
    # and both dedupe on the state the refresh will publish.
    coordinator.async_signal_clients_updated()
    # The keep-home window lives in the options, so its expirations move
    # with an options change; the expiry signal re-arms on the new ones.
    coordinator.async_schedule_expiry_signal()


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
    # The platforms listen for the first refresh's partial publications,
    # so a hanging router does not delay the healthy routers' presence
    # by the full request timeout.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # A router whose first poll fails does not fail entry setup: it is
    # marked unhealthy and polling continues until it recovers.
    await coordinator.async_refresh()
    manager.async_entry_setup_completed(entry)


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
    return all(
        coordinator.latest_stamp(dr.format_mac(connection)) is None
        for connection_type, connection in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    )


async def async_migrate_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Migrate a version-1 entry to the hub-and-subentry schema."""
    hub_manager(hass).async_convert_to_subentry(entry)
