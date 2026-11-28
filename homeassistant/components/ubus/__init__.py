"""The OpenWrt (ubus) integration."""

import contextlib
import logging
from types import MappingProxyType

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigSubentry,
    UnknownEntry,
)
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.typing import ConfigType

from .config_flow import UbusConfigFlow
from .const import DATA_UBUS, DOMAIN, SUBENTRY_TYPE_ROUTER
from .coordinator import UbusConfigEntry, UbusDataUpdateCoordinator
from .hub import HubConsolidator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.DEVICE_TRACKER]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _async_consolidator(hass: HomeAssistant) -> HubConsolidator:
    """Return the hub consolidator, reserving it if the component setup is pending."""
    return hass.data.setdefault(DATA_UBUS, HubConsolidator(hass))


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the OpenWrt (ubus) integration."""
    # A re-run of the component setup must not drop a consolidator which
    # already reserved a hub: the hub's identity is on the entry, and a
    # fresh consolidator would let another setup reserve a second hub.
    _async_consolidator(hass)
    # Consolidate one-router-per-entry installs before any entry is set
    # up, so an entry the migration removes is never set up for.
    await _async_migrate(hass)
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """React to a change of the entry.

    Core does not reload an entry when its subentries are added, removed or
    changed, so a router change polls right away instead; an option change
    needs no poll, as the coordinator reads the options live and only the
    trackers need to be signalled.
    """
    coordinator: UbusDataUpdateCoordinator = entry.runtime_data
    if coordinator.subentries_changed():
        # Refresh right away; a debounced request can be discarded while a
        # tick holds the refresh lock. The refresh is owned by the entry,
        # so removing the hub mid-poll cancels it instead of letting the
        # old coordinator finish the tick and repair a removed entry.
        entry.async_create_background_task(
            hass,
            coordinator.async_refresh(),
            name=f"{DOMAIN}_subentry_refresh_{entry.entry_id}",
        )
        return
    coordinator.async_signal_clients_updated()
    # The keep-home window lives in the options, so its expirations move
    # with an options change; the expiry signal re-arms on the new ones.
    coordinator.async_schedule_expiry_signal()


async def async_setup_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Set up the OpenWrt (ubus) entry as the hub, or merge it into one.

    The hub is reserved before it is set up, so an entry which finds the
    hub reserved merges into it, waiting on the hub's setup lock while the
    hub reloads with its routers; the hub never waits on a non-hub's lock,
    so a racing setup can never wait on both sides of the same lock. A hub
    mid-reload is still the hub, as the reservation is on the entry, not
    on its loaded state.
    """
    consolidator = _async_consolidator(hass)
    if (hub := consolidator.enter(entry)) is not None:
        await _async_migrate_other(hass, hub, entry, holding_setup_lock=True)
        return
    # This entry is the hub: the startup consolidation requires an enabled
    # entry, so disabled entries it skipped still hold tracker ids which
    # keep this hub from reporting shared clients; merge them in before
    # the platform claims ids. An entrant merging into the hub itself is
    # skipped, as it waits on the hub's setup lock and the wait would
    # deadlock on its own.
    for other in sorted(
        (
            candidate
            for candidate in hass.config_entries.async_entries(DOMAIN)
            if (
                candidate is not entry
                and candidate.version <= UbusConfigFlow.VERSION
                and candidate.disabled_by is not None
                and candidate.entry_id not in consolidator.merging
            )
        ),
        key=lambda candidate: candidate.entry_id,
    ):
        # The candidates were listed before the loop ran, so one which is
        # re-enabled, removed or merging into the hub meanwhile must be
        # skipped: migrating it would wait on its setup lock, which its
        # own merge waits on the hub's lock for in turn.
        if (
            other.disabled_by is None
            or other.entry_id in consolidator.merging
            or hass.config_entries.async_get_entry(other.entry_id) is not other
        ):
            continue
        await _async_migrate_other(hass, entry, other)
    coordinator = UbusDataUpdateCoordinator(hass, entry)
    # A coordinator only polls while it has a listener; the entity updates
    # are driven by the presence signal, not by it.
    entry.async_on_unload(coordinator.async_add_listener(_async_keep_polling))
    # The update listener must be registered before the first refresh:
    # a router added while the first refresh polls would otherwise wait
    # a full interval for the periodic tick.
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    # A router whose first poll fails does not fail entry setup: it is
    # marked unhealthy and polling continues until it recovers.
    await coordinator.async_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    issue_registry = ir.async_get(hass)
    for issue in list(issue_registry.issues.values()):
        if (
            issue.domain == DOMAIN
            and issue.config_entry_id == entry.entry_id
            and issue.translation_key == "migration_hub_reload_failed"
        ):
            ir.async_delete_issue(hass, DOMAIN, issue.issue_id)


def _async_keep_polling() -> None:
    """Keep the coordinator polling; the presence signal drives the updates."""


async def async_unload_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Release the hub identity when the hub entry is removed."""
    _async_consolidator(hass).clear_hub(entry)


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


def _async_convert_own_data(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Move this entry's own router data into a subentry, making it a pure hub.

    The entry is left on the hub schema version, so an older release
    rejects the empty-data hub instead of adopting it.
    """
    if entry.data:
        data = dict(entry.data)
        host = data[CONF_HOST]
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(data),
                subentry_type=SUBENTRY_TYPE_ROUTER,
                title=host,
                unique_id=host,
            ),
        )
    hass.config_entries.async_update_entry(entry, data={}, version=2)


async def async_migrate_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Migrate a version-1 entry to the hub-and-subentry schema."""
    _async_convert_own_data(hass, entry)


async def _async_migrate(hass: HomeAssistant) -> None:
    """Migrate a one-router-per-entry install to the hub-and-subentry model.

    The lowest-id entry becomes the hub, preferring an entry which is
    already on the hub schema so a leftover legacy entry cannot usurp an
    existing hub. The migration converts the hub's own router data into a
    subentry and re-parents every other entry (including disabled ones)
    into subentries, then removes those entries. It happens exactly once,
    in component setup, before any entry is set up.

    Entries on a schema newer than the config flow's version were written
    by a newer release; after a rollback this migration must not downgrade
    or remove them, so they are left in place.

    A disabled entry is never the hub. The hub's polling preference
    acts on every router, so it keeps polling when any entry polled on
    its own entry; a router whose entry had polling disabled starts
    polling, with a warning per subentry, the hub's own included.
    """
    consolidator = _async_consolidator(hass)
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.version <= UbusConfigFlow.VERSION
    ]
    hub_candidates = [e for e in entries if e.disabled_by is None]
    if not hub_candidates:
        return
    hubs = [e for e in hub_candidates if not e.data]
    populated_hubs = [e for e in hubs if e.subentries]
    hub = min(populated_hubs or hubs or hub_candidates, key=lambda e: e.entry_id)
    consolidator.elect(hub)
    # Polling is one entry-level preference, so the hub keeps polling
    # when any entry polled on its own entry; an entry which did not
    # poll starts polling, warned per subentry.
    reconciled = _async_reconcile_polling(hass, hub, hub_candidates)
    _async_convert_own_data(hass, hub)
    if reconciled:
        # The flip also starts polling for the hub's own routers,
        # which the transferred-entry warnings below do not reach.
        for subentry in hub.subentries.values():
            _async_create_polling_enabled_issue(hass, hub, subentry)
    for other in sorted((e for e in entries if e is not hub), key=lambda e: e.entry_id):
        if other.entry_id in consolidator.merging:
            # The entry is merging into the hub itself and reloads it;
            # migrating it here would wait on its setup lock, which the
            # merge waits on in turn.
            continue
        await _async_migrate_other(hass, hub, other)


@callback
def _async_reconcile_polling(
    hass: HomeAssistant, hub: UbusConfigEntry, entrants: list[ConfigEntry]
) -> bool:
    """Make the hub poll when any entry it absorbs polled on its own.

    Returns whether the preference was flipped, so the caller can warn
    the hub's own subentries, which the transferred entries' warnings do
    not reach.
    """
    if hub.pref_disable_polling and any(
        not candidate.pref_disable_polling for candidate in entrants
    ):
        hass.config_entries.async_update_entry(hub, pref_disable_polling=False)
        return True
    return False


@callback
def _async_transfer_to_hub(
    hass: HomeAssistant,
    hub: UbusConfigEntry,
    entry: ConfigEntry,
) -> list[ConfigSubentry]:
    """Re-parent this entry's trackers and routers to the hub, then empty it.

    A host collision only skips the colliding router; the remaining
    routers are still transferred. Returns the hub subentries which
    the colliding routers are kept on.
    """
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    _async_reparent(hub, entry, device_registry, entity_registry)
    collision_subentries: list[ConfigSubentry] = []
    created_subentries: list[ConfigSubentry] = []
    for subentry in entry.subentries.values():
        new_subentry = ConfigSubentry(
            data=MappingProxyType(dict(subentry.data)),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=subentry.title,
            unique_id=subentry.unique_id,
        )
        try:
            hass.config_entries.async_add_subentry(hub, new_subentry)
        except AbortFlow:
            # A host collision: the hub keeps its copy of this
            # router, and the remaining routers are still
            # transferred below.
            collision_subentries.append(
                next(
                    existing
                    for existing in hub.subentries.values()
                    if existing.unique_id == subentry.unique_id
                )
            )
        else:
            created_subentries.append(new_subentry)
    if entry.data:
        data = dict(entry.data)
        new_subentry = ConfigSubentry(
            data=MappingProxyType(data),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=data[CONF_HOST],
            unique_id=data[CONF_HOST],
        )
        try:
            hass.config_entries.async_add_subentry(hub, new_subentry)
        except AbortFlow:
            collision_subentries.append(
                next(
                    existing
                    for existing in hub.subentries.values()
                    if existing.unique_id == data[CONF_HOST]
                )
            )
        else:
            created_subentries.append(new_subentry)
    # Subentries cannot be disabled or set to not poll, so a router
    # whose entry had either off starts being polled by the hub;
    # deleting the subentry reproduces the old behavior, and clears
    # the warning which is linked to it. A colliding host has no new
    # subentry, so there is nothing to delete.
    if entry.disabled_by is not None:
        for created in created_subentries:
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"migration_disabled_entry_{created.subentry_id}",
                config_entry_id=hub.entry_id,
                config_subentry_id=created.subentry_id,
                is_fixable=False,
                is_persistent=True,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key="migration_disabled_entry",
                translation_placeholders={"host": created.title},
            )
    elif entry.pref_disable_polling and not hub.pref_disable_polling:
        for created in created_subentries:
            _async_create_polling_enabled_issue(hass, hub, created)
    # The entry is a shell now: its routers are tracked on the hub,
    # so clearing its subentries and data means a failed removal
    # cannot leave a duplicate poller behind.
    for subentry in list(entry.subentries.values()):
        hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    hass.config_entries.async_update_entry(entry, data={}, version=2)
    return collision_subentries


async def _async_migrate_other(
    hass: HomeAssistant,
    hub: UbusConfigEntry,
    entry: ConfigEntry,
    holding_setup_lock: bool = False,
) -> bool:
    """Re-parent a legacy entry into subentries of the hub and remove it.

    An entry which cannot be unloaded is left in place, untouched, so its
    router keeps polling on its own entry; its repair points at fixing
    the cause. The entry is emptied before removal, so a failed removal
    leaves a shell which cannot poll the same routers again and is
    removed by the next migration. An entry the user removes while the
    migration runs is gone by the time the removal does, so nothing is
    left to repair. A host collision only skips the colliding router;
    the remaining routers are still transferred. The hub setup is never
    blocked by one un-migratable entry; any other exception is a bug and
    propagates, aborting the component setup without a repair.

    With holding_setup_lock the entry is being set up under the core-held
    setup lock and was never loaded, so it is transferred in place and
    removed by a task which runs once the setup lock is released. Returns
    whether the entry was merged; the caller sets the entry up normally
    when it was not.
    """
    # An entry set up before the migration converted its own data into a
    # subentry, so the host lives in the subentry title then.
    host = entry.data.get(CONF_HOST)
    if host is None:
        host = (
            next(iter(entry.subentries.values())).title
            if entry.subentries
            else entry.entry_id
        )
    if holding_setup_lock:
        if _async_reconcile_polling(hass, hub, [entry]):
            for subentry in hub.subentries.values():
                _async_create_polling_enabled_issue(hass, hub, subentry)
        collision_subentries = _async_transfer_to_hub(hass, hub, entry)
        # The hub already normalized its own tracker ids, before
        # the merge moved this entry's over; reload it so the
        # merged ids are normalized too, not left as duplicates.
        # The reload waits on the hub's setup lock, which the hub
        # never waits on in turn: the hub's own merges skip the
        # entries marked merging, and this entry is marked, so the
        # wait is one-way. async_reload returns False instead of
        # raising on a failed unload or setup.
        try:
            if not await hass.config_entries.async_reload(hub.entry_id):
                _async_create_hub_reload_failed_issue(hass, hub, entry, host)
        except UnknownEntry:
            # The hub was removed while the merge ran; its routers went
            # with it, and there is no hub left to repair.
            pass
        # The removal needs the setup lock, which is held for the
        # rest of the setup, so it runs in a deferred task.
        hass.async_create_task(_async_deferred_removal(hass, entry))
    else:
        # Hold the entry's setup lock so it is never removed mid-setup and
        # no setup can start while it is unloaded.
        async with entry.setup_lock:
            if (
                not entry.state.recoverable
                or not await hass.config_entries.async_unload(
                    entry.entry_id, _lock=False
                )
            ):
                _LOGGER.warning(
                    "Could not unload ubus entry %s; leaving it in place "
                    "instead of migrating it to the hub",
                    entry.entry_id,
                )
                ir.async_create_issue(
                    hass,
                    DOMAIN,
                    f"migration_failed_{entry.entry_id}",
                    config_entry_id=entry.entry_id,
                    is_fixable=False,
                    issue_domain=DOMAIN,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key="migration_failed",
                    translation_placeholders={"host": host},
                )
                return False
            collision_subentries = _async_transfer_to_hub(hass, hub, entry)
        # The entry was unloaded above, so the removal cannot leave live
        # trackers behind. The user may have removed the entry in the
        # meantime, so an UnknownEntry leaves nothing to repair.
        with contextlib.suppress(UnknownEntry):
            await hass.config_entries.async_remove(entry.entry_id)
    if collision_subentries:
        _LOGGER.warning(
            "Host %s already exists on the hub; removing the duplicate ubus entry",
            ", ".join(subentry.title for subentry in collision_subentries),
        )
        # The collision is a one-time event, so the notice is not
        # persistent: it is shown in the session the migration ran and
        # goes away on the next restart. It is linked to the subentry
        # which keeps the router, so deleting that subentry clears it
        # sooner, as does removing the hub.
        for subentry in collision_subentries:
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"migration_host_collision_{subentry.subentry_id}",
                config_entry_id=hub.entry_id,
                config_subentry_id=subentry.subentry_id,
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key="migration_host_collision",
                translation_placeholders={"host": subentry.title},
            )
    return True


@callback
def _async_create_hub_reload_failed_issue(
    hass: HomeAssistant, hub: UbusConfigEntry, entry: ConfigEntry, host: str
) -> None:
    """Create the repair for a hub which could not be reloaded after a merge.

    The merged entry is an empty shell which is removed anyway, and
    issues are cleared with their entry, so the repair is tied to the
    hub, which keeps the moved data.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"migration_hub_reload_failed_{entry.entry_id}",
        config_entry_id=hub.entry_id,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.ERROR,
        translation_key="migration_hub_reload_failed",
        translation_placeholders={"host": host},
    )


@callback
def _async_create_polling_enabled_issue(
    hass: HomeAssistant,
    hub: UbusConfigEntry,
    subentry: ConfigSubentry,
) -> None:
    """Warn that this subentry's router starts polling on the hub.

    A subentry cannot carry a polling preference, so the warning is
    the only record of the router's previous off state; deleting the
    subentry reproduces it and clears the warning.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"migration_polling_enabled_{subentry.subentry_id}",
        config_entry_id=hub.entry_id,
        config_subentry_id=subentry.subentry_id,
        is_fixable=False,
        is_persistent=True,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="migration_polling_enabled",
        translation_placeholders={"host": subentry.title},
    )


async def _async_deferred_removal(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a merged entry once its setup lock is released.

    The removal runs in a task because the setup lock is held for the
    rest of the setup; an unexpected failure cannot reach the
    migration handler, so it surfaces as a task error.
    """
    consolidator = _async_consolidator(hass)
    try:
        await hass.config_entries.async_remove(entry.entry_id)
    except UnknownEntry:
        # The entry was already removed; nothing is left to repair.
        return
    finally:
        consolidator.release(entry)


def _merge_device_survivors(
    device: dr.DeviceEntry, target_device: dr.DeviceEntry
) -> tuple[dr.DeviceEntry, dr.DeviceEntry]:
    """Return the device to keep and the one to merge into it.

    A device the user named or placed in an area is established over the
    other; otherwise the older one wins, so its id, name, area and
    automation references survive the merge.
    """
    legacy_established = device.name_by_user is not None or device.area_id is not None
    hub_established = (
        target_device.name_by_user is not None or target_device.area_id is not None
    )
    derived_disabled = (None, dr.DeviceEntryDisabler.CONFIG_ENTRY)
    legacy_disabled = device.disabled_by not in derived_disabled
    hub_disabled = target_device.disabled_by not in derived_disabled
    if legacy_disabled != hub_disabled:
        survivor = target_device if legacy_disabled else device
    elif legacy_established != hub_established:
        survivor = device if legacy_established else target_device
    elif device.created_at <= target_device.created_at:
        survivor = device
    else:
        survivor = target_device
    return survivor, target_device if survivor is device else device


@callback
def _async_reparent(
    hub: UbusConfigEntry,
    entry: ConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Re-parent this entry's trackers and devices to the hub.

    Trackers are re-homed before any device moves: moving a device to
    another entry deletes the old entry's registry entries linked to it.
    Devices are found from the device registry, so a device whose tracker
    was deleted moves too and is not lost with the entry's removal.
    """
    for registry_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if (
            registry_entry.domain != DEVICE_TRACKER_DOMAIN
            or registry_entry.platform != DOMAIN
            or registry_entry.unique_id is None
        ):
            continue
        entity_registry.async_update_entity(
            registry_entry.entity_id, config_entry_id=hub.entry_id
        )
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        target_device: dr.DeviceEntry | None = None
        for connection_type, connection in device.connections:
            if connection_type != dr.CONNECTION_NETWORK_MAC:
                continue
            # Keep an earlier match: a connection without a hub match must
            # not erase it, or the move collides with the matched device
            # instead of merging into it.
            if (
                match := device_registry.async_get_device_by_connection(
                    (dr.CONNECTION_NETWORK_MAC, connection), hub.entry_id
                )
            ) is not None:
                target_device = match
        if target_device is None:
            device_registry.async_update_device(
                device.id, new_config_entry_id=hub.entry_id
            )
            continue
        survivor, loser = _merge_device_survivors(device, target_device)
        # Merge the losing device into the surviving one, including the
        # disabled entities only the losing one holds.
        for device_entry in er.async_entries_for_device(
            entity_registry, loser.id, include_disabled_entities=True
        ):
            entity_registry.async_update_entity(
                device_entry.entity_id, device_id=survivor.id
            )
        device_registry.async_remove_device(loser.id)
        if survivor is device:
            # The entry removal would delete the device otherwise.
            device_registry.async_update_device(
                device.id, new_config_entry_id=hub.entry_id
            )
