"""Consolidation of the ubus entries onto one hub entry.

Legacy installs tracked one router per config entry; the hub-and-subentry
model polls every router from a single entry, so each entry but the hub
merges into it and is removed. The lifecycle hooks and the config flows
change the configuration between entries only through the methods
below, so the manager is the sole writer of that structure: which
entries exist, which entry merges into which, which trackers and
devices belong to the hub, and the repairs which record what a transfer
could not do. Subentries are added, reconfigured and removed on the hub
entry by core's flow machinery, and the invariants the manager keeps
never depend on who did it. Each repair describes only a state the
manager itself produced, and nothing outside this module touches one.

Several setups can start at the same time (a re-enabled entry, an import
joining a late-created hub, a hub reload racing a re-enable), so the
hub's identity is reserved before the hub is set up and is kept through
its reloads: a setup which finds the hub already reserved merges into it
instead of starting a second coordinator, which would track the same
clients under a second set of ids. The identity is an entry id, never an
entry object or a loaded state, so it survives a reload and dies only
with the hub entry.

No two setups can ever wait on each other. An entrant keeps its own
setup lock while it waits on the hub's, which the merge holds through
the hub's lock-free reload, so those waits run one way. The hub waits on
a setup lock only to consolidate a disabled entry, re-checked quiescent
immediately before the wait: a disabled entry's lock is taken by a
re-enable, which clears its disabled state before it can wait on the
hub, or by a removal, which never does. Entries marked merging are
owned by a merge in flight, and are never waited on.
"""

import contextlib
import logging
from types import MappingProxyType
from typing import Any

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
    OperationNotAllowed,
    UnknownEntry,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .const import (
    CONFIG_ENTRY_VERSION,
    DATA_UBUS,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)

_LOGGER = logging.getLogger(__name__)


def hub_manager(hass: HomeAssistant) -> HubLifecycleManager:
    """Return the hub lifecycle manager, creating it if absent.

    The manager is never replaced: a re-run of the component setup must
    not drop a manager which already reserved a hub, or the next setup
    could reserve a second one.
    """
    return hass.data.setdefault(DATA_UBUS, HubLifecycleManager(hass))


class HubLifecycleManager:
    """Own the identity of the one ubus hub entry and its consolidation.

    The manager is the sole writer of the integration's config state:
    the lifecycle hooks and the config flows change entries and
    subentries only through it. All state changes are synchronous, so
    the event loop makes them atomic: a setup either reserves the hub
    or finds it reserved, and two setups can never both reserve it.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the hub lifecycle manager."""
        self._hass = hass
        self._hub_entry_id: str | None = None
        self._merging: set[str] = set()

    @property
    def hub(self) -> ConfigEntry | None:
        """Return the entry this install operates as the hub, or None.

        The reserved hub when it is enabled; otherwise the entry the
        startup consolidation would elect from the current candidates,
        so an import joins the same entry a setup would use. A disabled
        entry is never the hub: it polls nothing, and a router added to
        it would never be polled.
        """
        if self._hub_entry_id is not None:
            hub = self._hass.config_entries.async_get_entry(self._hub_entry_id)
            if hub is not None and hub.disabled_by is None:
                return hub
        candidates = [
            entry
            for entry in self._hass.config_entries.async_entries(DOMAIN)
            if (
                entry.version <= CONFIG_ENTRY_VERSION
                and entry.disabled_by is None
                and entry.entry_id not in self._merging
            )
        ]
        return self._elect_hub(candidates)

    @callback
    def async_host_is_known(self, host: str) -> bool:
        """Return whether a router with this host is configured.

        The check spans the entries and subentries this release can
        read: a disabled entry still counts, as its host remains
        configured while it is off, and an entry on a newer schema is
        refused, as this release cannot read its hosts.
        """
        for entry in self._hass.config_entries.async_entries(DOMAIN):
            if entry.version > CONFIG_ENTRY_VERSION:
                continue
            if entry.data and entry.data[CONF_HOST] == host:
                return True
            if any(
                subentry.unique_id == host
                for subentry in entry.subentries.values()
                if subentry.unique_id
            ):
                return True
        return False

    @callback
    def async_add_router(
        self, hub: ConfigEntry, data: dict[str, Any]
    ) -> ConfigSubentry:
        """Add a router to the hub as a subentry.

        Raises AbortFlow if the host is already on the hub, so the
        caller can tell a fresh router from a concurrent one.
        """
        subentry = ConfigSubentry(
            data=MappingProxyType(dict(data)),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=data[CONF_HOST],
            unique_id=data[CONF_HOST],
        )
        self._hass.config_entries.async_add_subentry(hub, subentry)
        return subentry

    @callback
    def async_new_hub(self, data: dict[str, Any]) -> dict[str, Any]:
        """Return the arguments for creating a fresh hub entry.

        A hub holds no data of its own; an older release which reads
        the router data from entry.data must reject it instead of
        adopting it, which its schema version guarantees.
        """
        return {
            "title": HUB_TITLE,
            "data": {},
            "subentries": [
                ConfigSubentryData(
                    data=data,
                    subentry_type=SUBENTRY_TYPE_ROUTER,
                    title=data[CONF_HOST],
                    unique_id=data[CONF_HOST],
                )
            ],
        }

    async def async_migrate(self) -> None:
        """Migrate a one-router-per-entry install to the hub-and-subentry model.

        The lowest-id entry becomes the hub, preferring an entry which is
        already on the hub schema so a leftover legacy entry cannot usurp
        an existing hub. The migration converts the hub's own router data
        into a subentry and re-parents every other entry (including
        disabled ones) into subentries, then removes those entries. It
        happens exactly once, in component setup, before any entry is set
        up.

        Entries on a schema newer than the config flow's version were
        written by a newer release; after a rollback this migration must
        not downgrade or remove them, so they are left in place.

        A disabled entry is never the hub. The hub's polling preference
        acts on every router, so it keeps polling when any entry polled
        on its own entry; a router whose entry had polling disabled
        starts polling, with a warning per subentry, the hub's own
        included.
        """
        entries = [
            entry
            for entry in self._hass.config_entries.async_entries(DOMAIN)
            if entry.version <= CONFIG_ENTRY_VERSION
        ]
        hub_candidates = [
            entry
            for entry in entries
            if entry.disabled_by is None and entry.entry_id not in self._merging
        ]
        # Recording the choice before any entry is set up keeps the
        # setups which follow from reserving a second hub.
        if (hub := self._elect_hub(hub_candidates)) is None:
            return
        self._hub_entry_id = hub.entry_id
        reconciled = self._async_reconcile_polling(hub, hub_candidates)
        self.async_convert_to_subentry(hub)
        if reconciled:
            for subentry in hub.subentries.values():
                self._async_create_polling_enabled_issue(hub, subentry)
        for other in sorted(
            (e for e in entries if e is not hub), key=lambda e: e.entry_id
        ):
            if other.entry_id in self._merging:
                # The entry is merging into the hub itself and reloads it;
                # migrating it here would wait on its setup lock, which
                # the merge waits on in turn.
                continue
            await self._async_migrate_other(hub, other)

    async def async_entry_setup(self, entry: ConfigEntry) -> bool:
        """Reserve the hub for this entry, or merge it into the reserved one.

        The first entry to reserve the hub keeps it; the reservation is
        sticky through the hub's reloads, so an entry set up while the
        hub reloads still merges into it. A hub which was removed, or is
        disabled and so polls nothing, no longer is the hub: this entry
        takes the hub instead, and merges the old one in as any other
        entry. When the merge fails because the reserved hub is gone,
        the reservation is re-checked before claiming it: another entry
        may have claimed it meanwhile, and merging into that entry keeps
        the install on one coordinator. An entry on a newer schema is
        never merged nor made the hub: this release cannot read its
        data, so it sets up standalone with its own coordinator.

        Returns True if this entry was merged into the reserved hub, in
        which case the caller must not set up a coordinator for it. The
        merge is marked before it transfers, so the hub's own
        consolidations skip it.
        """
        if entry.version > CONFIG_ENTRY_VERSION:
            return False
        while self._hub_entry_id not in (None, entry.entry_id):
            hub = self._hass.config_entries.async_get_entry(self._hub_entry_id)
            if hub is None or hub.disabled_by is not None:
                # A removed hub cleared the reservation, so this claims
                # it; a disabled hub polls nothing, so this entry takes
                # the hub instead of merging into it.
                break
            self._merging.add(entry.entry_id)
            if await self._async_migrate_other(hub, entry, holding_setup_lock=True):
                return True
            # The hub was removed or disabled while the merge ran; a
            # removal cleared the reservation, so retry against whatever
            # entry now holds it, or claim it when none does.
        self._hub_entry_id = entry.entry_id
        await self._async_consolidate_disabled(entry)
        return False

    @callback
    def async_entry_setup_completed(self, entry: ConfigEntry) -> None:
        """Close the repair a failed hub reload left behind.

        The hub's successful setup means its subentries are live, so the
        failed-reload repair a merge left on it no longer applies.
        """
        issue_registry = ir.async_get(self._hass)
        for issue in list(issue_registry.issues.values()):
            if (
                issue.domain == DOMAIN
                and issue.config_entry_id == entry.entry_id
                and issue.translation_key == "migration_hub_reload_failed"
            ):
                ir.async_delete_issue(self._hass, DOMAIN, issue.issue_id)

    @callback
    def async_entry_removed(self, entry: ConfigEntry) -> None:
        """Drop the hub identity when the hub entry is removed.

        The next entry to set up then reserves the hub itself, so an
        install which removes its hub starts polling under a new one.
        """
        if self._hub_entry_id == entry.entry_id:
            self._hub_entry_id = None

    @callback
    def _elect_hub(self, candidates: list[ConfigEntry]) -> ConfigEntry | None:
        """Return the entry which is, or becomes, the hub of the install.

        An entry which already holds routers as subentries wins over an
        empty shell left by a failed removal, and over a legacy entry
        whose router still lives in its data; otherwise the lowest-id
        entry becomes the hub, so an import joins the same entry the
        setup migration will use.
        """
        if not candidates:
            return None
        hubs = [entry for entry in candidates if not entry.data]
        populated_hubs = [entry for entry in hubs if entry.subentries]
        return min(
            populated_hubs or hubs or candidates, key=lambda entry: entry.entry_id
        )

    async def _async_consolidate_disabled(self, hub: ConfigEntry) -> None:
        """Merge disabled entries into a first hub set up after startup.

        The startup consolidation requires an enabled entry, so disabled
        entries it skipped still hold tracker ids which keep this hub
        from reporting shared clients; merge them in before the platform
        claims ids. This runs under the hub's setup lock, which the
        consolidations never acquire in turn: a candidate is merged only
        while quiescent, so its lock is held by at most a transient
        removal, which cannot wait on the hub.
        """
        hass = self._hass
        for other in sorted(
            (
                candidate
                for candidate in hass.config_entries.async_entries(DOMAIN)
                if (
                    candidate is not hub
                    and candidate.version <= CONFIG_ENTRY_VERSION
                    and candidate.disabled_by is not None
                    and candidate.entry_id not in self._merging
                )
            ),
            key=lambda candidate: candidate.entry_id,
        ):
            # The candidates were listed before the loop ran, so one which
            # is re-enabled, removed, merging into the hub, or in a
            # transient state meanwhile must be skipped; a transient
            # candidate would hold its setup lock, and waiting on it from
            # a setup could wait on the hub in turn. A quiescent
            # NOT_LOADED candidate self-heals on the next pass.
            if (
                other.disabled_by is None
                or other.state is not ConfigEntryState.NOT_LOADED
                or other.entry_id in self._merging
                or hass.config_entries.async_get_entry(other.entry_id) is not other
            ):
                continue
            await self._async_migrate_other(hub, other, holding_hub_lock=True)

    async def _async_migrate_other(
        self,
        hub: ConfigEntry,
        entry: ConfigEntry,
        holding_setup_lock: bool = False,
        holding_hub_lock: bool = False,
    ) -> bool:
        """Re-parent a legacy entry into subentries of the hub and remove it.

        An entry which cannot be unloaded is left in place, untouched, so
        its router keeps polling on its own entry; its repair points at
        fixing the cause. The entry is emptied before removal, so a
        failed removal leaves a shell which cannot poll the same routers
        again and is removed by the next migration. An entry the user
        removes while the migration runs is gone by the time the removal
        does, so nothing is left to repair. A host collision only skips
        the colliding router; the remaining routers are still
        transferred. The hub setup is never blocked by one un-migratable
        entry; any other exception is a bug and propagates, aborting the
        component setup without a repair.

        With holding_setup_lock the entry is being set up under the
        core-held setup lock and was never loaded, so it is transferred
        in place under the hub's setup lock, which serializes the
        transfer with a hub removal: a removal queued before the merge
        wins the lock and the entrant is left in place instead. With
        holding_hub_lock the hub's setup lock is already held by the
        caller, and the removal is deferred rather than awaited, as
        awaiting it would wait on the entry's setup lock under the hub's,
        which a re-enable of the entry waits on in turn. Returns whether
        the entry was merged; the caller sets the entry up normally when
        it was not.
        """
        hass = self._hass
        # An entry set up before the migration converted its own data
        # into a subentry, so the host lives in the subentry title then.
        host = entry.data.get(CONF_HOST)
        if host is None:
            host = (
                next(iter(entry.subentries.values())).title
                if entry.subentries
                else entry.entry_id
            )
        hub_lock = contextlib.nullcontext() if holding_hub_lock else hub.setup_lock
        collision_subentries: list[ConfigSubentry] = []
        if holding_setup_lock:
            async with hub_lock:
                # A removal queued before this merge wins the hub's lock
                # and leaves no hub to merge into, and a hub disabled in
                # the meantime polls nothing, so merging into it would
                # strand the entrant's routers; in both cases the
                # entrant keeps its data and takes the hub for itself.
                if (
                    hass.config_entries.async_get_entry(hub.entry_id) is not hub
                    or hub.disabled_by is not None
                ):
                    self._merging.discard(entry.entry_id)
                    return False
                if self._async_reconcile_polling(hub, [entry]):
                    for subentry in hub.subentries.values():
                        self._async_create_polling_enabled_issue(hub, subentry)
                collision_subentries = self._async_transfer_to_hub(hub, entry)
                # The hub already normalized its own tracker ids, before
                # the merge moved this entry's over; reload it so the
                # merged ids are normalized too, not left as duplicates.
                # The hub's setup lock is held here, so async_reload
                # would deadlock on it: unload and set up lock-free.
                try:
                    if not await hass.config_entries.async_unload(
                        hub.entry_id, _lock=False
                    ) or not await hass.config_entries.async_setup(
                        hub.entry_id, _lock=False
                    ):
                        self._async_create_hub_reload_failed_issue(hub, entry, host)
                except OperationNotAllowed:
                    # A hub stuck in a failed-unload state cannot be
                    # reloaded; the merge still completes, with the
                    # repair pointing at the hub.
                    self._async_create_hub_reload_failed_issue(hub, entry, host)
            # The removal needs the setup lock, which is held for the
            # rest of the setup, so it runs in a deferred task, even
            # when the reload failed: the entrant is a shell now.
            hass.async_create_task(self._deferred_removal(entry))
        else:
            # Hold the entry's setup lock so it is never removed mid-setup
            # and no setup can start while it is unloaded.
            async with entry.setup_lock:
                # A removal which waited on this lock can still be gone
                # by the time the unload looks the entry up.
                if hass.config_entries.async_get_entry(entry.entry_id) is not entry:
                    return True
                async with hub_lock:
                    # Unloading an entry whose hub is gone would strand
                    # its routers, so the hub is re-checked under its
                    # lock before the unload.
                    if hass.config_entries.async_get_entry(hub.entry_id) is not hub:
                        return False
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
                    collision_subentries = self._async_transfer_to_hub(hub, entry)
            if holding_hub_lock:
                # The hub's lock is held for the rest of the hub's
                # setup; awaiting the removal here would wait on the
                # entry's lock, which a re-enable of the entry waits on
                # the hub in turn. Defer it instead.
                self._merging.add(entry.entry_id)
                hass.async_create_task(self._deferred_removal(entry))
            else:
                # The entry was unloaded above, so the removal cannot
                # leave live trackers behind. The user may have removed
                # the entry in the meantime, so an UnknownEntry leaves
                # nothing to repair.
                with contextlib.suppress(UnknownEntry):
                    await hass.config_entries.async_remove(entry.entry_id)
        if collision_subentries:
            # The duplicate routers are tracked on the hub, so the
            # collision needs no repair; the log records which host the
            # hub kept, and it is safe to log even when the hub was
            # removed in the meantime.
            _LOGGER.warning(
                "Host %s already exists on the hub; removing the duplicate ubus entry",
                ", ".join(subentry.title for subentry in collision_subentries),
            )
        return True

    async def _deferred_removal(self, entry: ConfigEntry) -> None:
        """Remove a merged entry once its setup lock is released.

        The removal runs in a task because the setup lock is held for
        the rest of the setup; an unexpected failure cannot reach the
        migration handler, so it surfaces as a task error.
        """
        try:
            await self._hass.config_entries.async_remove(entry.entry_id)
        except UnknownEntry:
            # The entry was already removed; nothing is left to repair.
            return
        finally:
            self._merging.discard(entry.entry_id)

    @callback
    def _async_create_polling_enabled_issue(
        self,
        hub: ConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Warn that this subentry's router starts polling on the hub.

        A subentry cannot carry a polling preference, so the warning is
        the only record of the router's previous off state; deleting the
        subentry reproduces it and clears the warning.
        """
        ir.async_create_issue(
            self._hass,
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

    @callback
    def _async_transfer_to_hub(
        self,
        hub: ConfigEntry,
        entry: ConfigEntry,
    ) -> list[ConfigSubentry]:
        """Re-parent this entry's trackers and routers to the hub, then empty it.

        A host collision only skips the colliding router; the remaining
        routers are still transferred. Returns the hub subentries which
        the colliding routers are kept on.
        """
        device_registry = dr.async_get(self._hass)
        entity_registry = er.async_get(self._hass)
        _async_reparent(
            hub,
            entry,
            device_registry,
            entity_registry,
            {hub.entry_id, entry.entry_id},
        )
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
                self._hass.config_entries.async_add_subentry(hub, new_subentry)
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
                self._hass.config_entries.async_add_subentry(hub, new_subentry)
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
                    self._hass,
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
                self._async_create_polling_enabled_issue(hub, created)
        # The entry is a shell now: its routers are tracked on the hub,
        # so clearing its subentries and data means a failed removal
        # cannot leave a duplicate poller behind.
        for subentry in list(entry.subentries.values()):
            self._hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
        self._hass.config_entries.async_update_entry(
            entry, data={}, version=CONFIG_ENTRY_VERSION
        )
        return collision_subentries

    @callback
    def _async_reconcile_polling(
        self, hub: ConfigEntry, entrants: list[ConfigEntry]
    ) -> bool:
        """Make the hub poll when any entry it absorbs polled on its own.

        Returns whether the preference was flipped, so the caller can warn
        the hub's own subentries, which the transferred entries' warnings do
        not reach.
        """
        if hub.pref_disable_polling and any(
            not candidate.pref_disable_polling for candidate in entrants
        ):
            self._hass.config_entries.async_update_entry(
                hub, pref_disable_polling=False
            )
            return True
        return False

    @callback
    def async_convert_to_subentry(self, entry: ConfigEntry) -> None:
        """Move this entry's own router data into a subentry, making it a pure hub.

        The entry is left on the hub schema version, so an older release
        rejects the empty-data hub instead of adopting it.
        """
        if entry.data:
            data = dict(entry.data)
            host = data[CONF_HOST]
            self._hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(data),
                    subentry_type=SUBENTRY_TYPE_ROUTER,
                    title=host,
                    unique_id=host,
                ),
            )
        self._hass.config_entries.async_update_entry(
            entry, data={}, version=CONFIG_ENTRY_VERSION
        )

    @callback
    def _async_create_hub_reload_failed_issue(
        self, hub: ConfigEntry, entry: ConfigEntry, host: str
    ) -> None:
        """Create the repair for a hub which could not be reloaded after a merge.

        The merged entry is an empty shell which is removed anyway, and
        issues are cleared with their entry, so the repair is tied to the
        hub, which keeps the moved data.
        """
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"migration_hub_reload_failed_{entry.entry_id}",
            config_entry_id=hub.entry_id,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key="migration_hub_reload_failed",
            translation_placeholders={"host": host},
        )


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
def _async_merge_device_into(
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    survivor: dr.DeviceEntry,
    loser: dr.DeviceEntry,
) -> None:
    """Merge a losing device into the surviving one, then remove it.

    The loser's entities move to the survivor, and so do its connections
    and identifiers: a connection left behind would let a later setup
    create a separate device and split the association. The identities
    are claimed after the removal, as the registry collides an update
    with the identities the loser still holds.
    """
    survivor = (
        device_registry.async_get(survivor.id, include_child_devices=False) or survivor
    )
    loser = device_registry.async_get(loser.id, include_child_devices=False) or loser
    connections = loser.connections
    identifiers = loser.identifiers
    for device_entry in er.async_entries_for_device(
        entity_registry, loser.id, include_disabled_entities=True
    ):
        entity_registry.async_update_entity(
            device_entry.entity_id, device_id=survivor.id
        )
    device_registry.async_remove_device(loser.id)
    if connections - survivor.connections or identifiers - survivor.identifiers:
        device_registry.async_update_device(
            survivor.id,
            new_connections=survivor.connections | connections,
            new_identifiers=survivor.identifiers | identifiers,
        )


@callback
def _async_reparent(
    hub: ConfigEntry,
    entry: ConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entry_ids: set[str],
) -> None:
    """Re-parent this entry's trackers and devices to the hub.

    Trackers are re-homed before any device moves: moving a device to
    another entry deletes the old entry's registry entries linked to it.
    Devices are found from the device registry, so a device whose tracker
    was deleted moves too and is not lost with the entry's removal. Each
    device is re-read from the registry before its consolidation, as an
    earlier consolidation may have moved identities into it.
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
        live = device_registry.async_get(device.id, include_child_devices=False)
        if live is None:
            # Already merged into an earlier device's group.
            continue
        target = _consolidate_device_group(
            device_registry, entity_registry, live, entry_ids
        )
        if target.config_entry_id == entry.entry_id:
            # The entry removal would delete the device otherwise.
            device_registry.async_update_device(
                target.id, new_config_entry_id=hub.entry_id
            )


@callback
def _consolidate_device_group(
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    seed: dr.DeviceEntry,
    entry_ids: set[str],
) -> dr.DeviceEntry:
    """Merge the devices connected to the seed into one, and return it.

    A device on the hub or the migrating entry which shares a connection
    or identifier with a group member is in the group, transitively. The
    pool stops at the migrating entry, as a device on another entry is
    consolidated by that entry's own migration: pulling it in could
    delete a device on an entry whose migration cannot unload it. The
    members are removed before the survivor claims any identity, as a
    claim against a member still on the survivor's entry would collide.
    """
    pool = [
        candidate
        for candidate in device_registry.devices
        if candidate.config_entry_id in entry_ids
    ]
    group: list[dr.DeviceEntry] = [seed]
    members: set[str] = {seed.id}
    frontier: list[dr.DeviceEntry] = [seed]
    while frontier:
        device = frontier.pop()
        for candidate in pool:
            if candidate.id in members or not (
                candidate.connections & device.connections
                or candidate.identifiers & device.identifiers
            ):
                continue
            members.add(candidate.id)
            group.append(candidate)
            frontier.append(candidate)
    survivor = seed
    for member in group[1:]:
        survivor, _ = _merge_device_survivors(member, survivor)
    for member in group:
        if member is survivor:
            continue
        for device_entry in er.async_entries_for_device(
            entity_registry, member.id, include_disabled_entities=True
        ):
            entity_registry.async_update_entity(
                device_entry.entity_id, device_id=survivor.id
            )
        device_registry.async_remove_device(member.id)
    survivor = (
        device_registry.async_get(survivor.id, include_child_devices=False) or survivor
    )
    connections = set().union(*(device.connections for device in group))
    identifiers = set().union(*(device.identifiers for device in group))
    if connections != survivor.connections or identifiers != survivor.identifiers:
        device_registry.async_update_device(
            survivor.id,
            new_connections=connections,
            new_identifiers=identifiers,
        )
    return survivor
