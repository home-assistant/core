"""Consolidate ubus routers and trackers onto one hub entry.

Legacy router entries become subentries; their trackers and devices move to
the hub before the old entries are removed.

Reserve the hub by entry ID before setup and retain it across reloads.
Setup-lock waits must remain one-way so concurrent merges cannot deadlock.
"""

import asyncio
from collections.abc import Mapping, Sequence
import contextlib
import logging
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
    OperationNotAllowed,
    UnknownEntry,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.typing import Undefined

from .const import (
    CONF_DHCP_SOFTWARE,
    CONFIG_ENTRY_VERSION,
    DATA_UBUS,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from .coordinator import UbusConfigEntry

_LOGGER = logging.getLogger(__name__)

# Seconds to wait before re-running a consolidation pass which skipped
# a candidate mid-unload, as the entry's unload notifies no one.
_CONSOLIDATION_RETRY_DELAY = 5.0

# The user-facing name of each router setting a host collision can differ on.
_COLLISION_FIELDS: dict[str, str] = {
    CONF_USERNAME: "username",
    CONF_PASSWORD: "password",
    CONF_SSL: "SSL",
    CONF_VERIFY_SSL: "SSL certificate verification",
    CONF_DHCP_SOFTWARE: "DHCP software",
}


def _effective_collision_value(data: Mapping[str, Any], key: str) -> Any:
    """Return a collision setting as the runtime reads it, defaults included.

    A legacy entry may omit a setting the config flow now always stores;
    the runtime reads the omitted setting as its default, so the
    comparison must too, or an omitted default reads as a difference.
    """
    if key == CONF_SSL:
        return data.get(key, DEFAULT_SSL)
    if key == CONF_VERIFY_SSL:
        return data.get(key, DEFAULT_VERIFY_SSL)
    return data.get(key)


def _differing_collision_keys(
    kept_data: Mapping[str, Any], duplicate_data: Mapping[str, Any]
) -> list[str]:
    """Return the settings two router configurations for one host disagree on."""
    return sorted(
        key
        for key in set(duplicate_data) | set(kept_data)
        if _effective_collision_value(kept_data, key)
        != _effective_collision_value(duplicate_data, key)
    )


def hub_manager(hass: HomeAssistant) -> HubLifecycleManager:
    """Return the hub lifecycle manager, creating it if absent.

    The manager is never replaced: a re-run of the component setup must
    not drop a manager which already reserved a hub, or the next setup
    could reserve a second one.
    """
    if (manager := hass.data.get(DATA_UBUS)) is None:
        manager = hass.data[DATA_UBUS] = HubLifecycleManager(hass)
    return manager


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
    def hub(self) -> UbusConfigEntry | None:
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
        self, hub: UbusConfigEntry, data: dict[str, Any]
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
        disabled ones) into subentries, then removes those entries,
        except a colliding router with differing settings, which stays on
        its entry for the user to resolve. It happens exactly once, in
        component setup, before any entry is set up.

        Entries on a schema newer than the config flow's version were
        written by a newer release; after a rollback this migration must
        not downgrade or remove them, so they are left in place.

        A disabled entry is never the hub. The hub's polling preference
        acts on every router, so it keeps polling when any entry it
        absorbs polled on its own entry, a collision-kept entry
        included for the routers it transferred; a router whose entry
        had polling disabled starts polling, with a warning per
        subentry, the hub's own included. An entry which the migration
        leaves in place with nothing transferred keeps its own
        preference, so it does not move the hub's.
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
        self.async_convert_to_subentry(hub)
        # The flip's warnings reach the subentries the flip turns on:
        # the hub's own routers, plus the routers the absorbed
        # entrants brought in while the hub polled them off.
        hub_subentries = list(hub.subentries.values())
        absorbed: list[UbusConfigEntry] = []
        transferred_off: list[ConfigSubentry] = []
        for other in sorted(
            (e for e in entries if e is not hub), key=lambda e: e.entry_id
        ):
            if other.entry_id in self._merging:
                # The entry is owned by a merge in flight, which moves
                # it and removes it; migrating it here would wait on
                # its setup lock until that merge settles.
                continue
            created, collision_subentries, kept = await self._async_migrate_other(
                hub, other
            )
            # The entry's preference moves the hub's only when the hub
            # absorbed one of its routers — a transferred one, or, for
            # an entry which is gone, one deduplicated into the hub. A
            # shell, a failed migration or a vanished entry absorbed
            # nothing; an entry which stays polls its own kept router.
            if not (created or (not kept and collision_subentries)):
                continue
            absorbed.append(other)
            if other.pref_disable_polling:
                transferred_off.extend(created)
        if self._async_reconcile_polling(hub, absorbed):
            for subentry in (*hub_subentries, *transferred_off):
                self._async_create_polling_enabled_issue(hub, subentry)
        # A lone legacy entry has no transfer to normalize its tracker
        # ids; the operation is idempotent for the rest.
        _async_normalize_tracker_unique_ids(
            dr.async_get(self._hass), er.async_get(self._hass), hub.entry_id
        )

    async def async_entry_setup(self, entry: UbusConfigEntry) -> bool:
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
            try:
                merged = await self._async_merge_entrant(hub, entry)
            finally:
                self._merging.discard(entry.entry_id)
            if merged is None:
                # The entrant keeps its data: the hub failed to set up,
                # or a collision with differing settings kept its router
                # on it. It sets up standalone on its own coordinator,
                # and the reservation stays with the hub.
                return False
            if merged:
                return True
            # The hub was removed or disabled while the merge ran; a
            # removal cleared the reservation, so retry against whatever
            # entry now holds it, or claim it when none does.
        self._hub_entry_id = entry.entry_id
        await self._async_consolidate_disabled(entry)
        # The startup consolidation only normalizes the hub it elects,
        # which a disabled entry never is, so an entry re-enabled after
        # the component setup still dedupes its own tracker ids.
        _async_normalize_tracker_unique_ids(
            dr.async_get(self._hass), er.async_get(self._hass), entry.entry_id
        )
        return False

    @callback
    def async_entry_removed(self, entry: UbusConfigEntry) -> None:
        """Drop the hub identity when the hub entry is removed.

        The next entry to set up then reserves the hub itself, so an
        install which removes its hub starts polling under a new one.
        Removing any other entry also clears the collision repairs
        whose conflict is gone with it: a repair stays only while an
        entry besides the hub still holds the host, as the removed
        entry's own host may have moved before the removal.
        """
        if self._hub_entry_id == entry.entry_id:
            self._hub_entry_id = None
            return
        if self._hub_entry_id is None:
            return
        hub = self._hass.config_entries.async_get_entry(self._hub_entry_id)
        if hub is None:
            return
        for subentry in hub.subentries.values():
            if subentry.unique_id is None:
                continue
            if not _host_held_by_other_entry(self._hass, hub, subentry.unique_id):
                ir.async_delete_issue(
                    self._hass,
                    DOMAIN,
                    f"migration_host_collision_{subentry.subentry_id}",
                )

    @callback
    def _elect_hub(self, candidates: list[UbusConfigEntry]) -> UbusConfigEntry | None:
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

    async def _async_consolidate_disabled(self, hub: UbusConfigEntry) -> None:
        """Merge disabled entries into a first hub set up after startup.

        The startup consolidation requires an enabled entry, so disabled
        entries it skipped still hold tracker ids which keep this hub
        from reporting shared clients; merge them in before the platform
        claims ids. This runs while the hub is set up: a candidate is
        merged only while quiescent, re-checked immediately before the
        public unload which waits on its setup lock, and its removal is
        deferred to a task, as awaiting it would wait on the
        candidate's lock, which a re-enable waits on the hub in turn. A
        skip of a transient candidate schedules a re-run of this pass.
        """
        hass = self._hass
        retry = False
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
            # The candidates were listed before the loop ran, so a
            # re-enabled, removed, or merging candidate is skipped:
            # each settles on its own, and a transient state holds
            # its setup lock while its operation waits on the hub.
            if (
                other.disabled_by is None
                or other.entry_id in self._merging
                or hass.config_entries.async_get_entry(other.entry_id) is not other
            ):
                continue
            if other.state is not ConfigEntryState.NOT_LOADED:
                # An entry with an operation in flight settles on its
                # own, so only those schedule the re-run; a stable error
                # state stays put until it is acted on.
                if other.state in (
                    ConfigEntryState.LOADED,
                    ConfigEntryState.SETUP_IN_PROGRESS,
                    ConfigEntryState.SETUP_RETRY,
                    ConfigEntryState.UNLOAD_IN_PROGRESS,
                ):
                    retry = True
                continue
            await self._async_consolidate_other(hub, other)
        if retry:
            hub.async_create_background_task(
                hass,
                self._async_consolidation_retry(hub),
                name=f"{DOMAIN}_consolidation_retry_{hub.entry_id}",
            )

    async def _async_consolidation_retry(self, hub: UbusConfigEntry) -> None:
        """Re-run the disabled consolidation once a skipped unload settles.

        A pass which skipped a candidate mid-unload schedules this, as
        the entry's unload notifies no one and a stable install gets no
        other pass; without it the entry would keep its routers and
        tracker ids until a reload or restart. The re-run is the same
        pass, so an unload which has not settled reschedules itself.
        The task is owned by the hub, so it is cancelled when the hub
        unloads and can neither outlive it nor hold up the shutdown;
        a hub re-setup re-runs the pass, so the cancellation loses
        nothing.
        """
        await asyncio.sleep(_CONSOLIDATION_RETRY_DELAY)
        if (
            self._hub_entry_id is not hub.entry_id
            or self._hass.config_entries.async_get_entry(hub.entry_id) is not hub
            or hub.disabled_by is not None
        ):
            return
        await self._async_consolidate_disabled(hub)

    async def _async_migrate_other(
        self,
        hub: UbusConfigEntry,
        entry: UbusConfigEntry,
    ) -> tuple[list[ConfigSubentry], list[ConfigSubentry], bool]:
        """Re-parent a legacy entry into subentries of the hub and remove it.

        An entry which cannot be unloaded is left in place, untouched, so
        its router keeps polling on its own entry; its repair points at
        fixing the cause. The entry is emptied before removal, so a
        failed removal leaves a shell which cannot poll the same routers
        again and is removed by the next migration. An entry the user
        removes while the migration runs is gone by the time the removal
        does, so nothing is left to repair. A host collision only skips
        the colliding router; the remaining routers are still
        transferred, but a collision with differing settings keeps the
        entry in place, as its router must keep polling on its own
        configuration. The hub setup is never blocked by one
        un-migratable entry; any other exception is a bug and
        propagates, aborting the component setup without a repair.

        The public unload and removal wait on the entry's setup lock, so
        an entry a concurrent removal or setup holds is gone or settled
        by the time the transfer runs. Returns the subentries the
        transfer added to the hub, the colliding subentries it recorded,
        and whether the transfer left data on the entry: a collision
        with differing settings keeps its router there, so the entry
        stays in place for its own setup to merge what is left or claim
        the hub. The subentries the transfer added to the hub poll on
        the hub's preference from now on, so the caller reconciles the
        hub's polling against the entry's preference even when the
        entry stays.
        """
        hass = self._hass
        host = self._async_host_of(entry)
        if hass.config_entries.async_get_entry(hub.entry_id) is not hub:
            return [], [], False
        try:
            unloaded = await hass.config_entries.async_unload(entry.entry_id)
        except UnknownEntry:
            # A removal which won the entry's lock left nothing to migrate.
            return [], [], False
        except OperationNotAllowed:
            if entry.state in (
                ConfigEntryState.SETUP_IN_PROGRESS,
                ConfigEntryState.UNLOAD_IN_PROGRESS,
            ):
                # A concurrent setup or unload settles the entry; its own
                # merge, or the next pass, handles it.
                return [], [], False
            self._async_create_migration_failed_issue(entry, host)
            return [], [], False
        # A removal which won the entry's lock after the unload looked the
        # entry up is gone by now; nothing is left to migrate or repair.
        if hass.config_entries.async_get_entry(entry.entry_id) is not entry:
            return [], [], False
        if not unloaded:
            self._async_create_migration_failed_issue(entry, host)
            return [], [], False
        # A hub removed in the meantime leaves no hub to merge into; the
        # entry is left in place for its own setup.
        if hass.config_entries.async_get_entry(hub.entry_id) is not hub:
            return [], [], False
        created, collision_subentries = self._async_transfer_to_hub(hub, entry)
        if entry.subentries or entry.data:
            # A collision with differing settings kept its router on the
            # entry: it stays in place to poll on its own entry, and the
            # collision repair points at resolving it; the entry's own
            # setup merges what is left, and its preference moves the
            # hub's for the routers the transfer added to it.
            self._async_log_collisions(collision_subentries, entry_kept=True)
            return created, collision_subentries, True
        # The entry was unloaded above, so the removal cannot leave live
        # trackers behind. The user may have removed the entry in the
        # meantime, so an UnknownEntry leaves nothing to repair.
        with contextlib.suppress(UnknownEntry):
            await hass.config_entries.async_remove(entry.entry_id)
        self._async_log_collisions(collision_subentries, entry_kept=False)
        return created, collision_subentries, False

    async def _async_merge_entrant(
        self,
        hub: UbusConfigEntry,
        entry: UbusConfigEntry,
    ) -> bool | None:
        """Merge an entrant set up while the hub is reserved into the hub.

        The entrant's setup lock is held by core for the rest of the
        setup, so the hub is driven through its public lifecycle: the
        reload queues on the hub's setup lock behind any in-flight hub
        operation, so a hub removal queued before the merge wins and the
        entrant keeps its data; the re-check and the transfer then run
        as one sync step, so a removal which has not won the lock yet
        starts after the transfer and takes the hub with its merged
        data, as it would have after a finished merge. The reload is
        skipped only when the hub is loaded and no router transfers:
        an entrant whose routers all collide with differing settings,
        or which holds no router, moves nothing to the hub, and its
        merge would only tear the hub down to reject the same
        collisions the previous restart already rejected, so it runs
        without the reload, records the collisions, and keeps the
        entrant. Anything else queues the reload: a novel router needs
        the hub set up to poll it, a transferred tracker's ids are
        normalized by the hub's post-transfer setup, and a hub which
        has not settled to loaded is reloaded so the merge's state
        check sees a settled hub. The entrant's removal is deferred to
        a task, which waits on the setup lock core holds until the
        entrant's setup finishes. Returns True if the entrant was
        merged, None if it keeps its data — the hub's reload failed to
        set up, or a collision with differing settings kept its router
        — and False if the hub was removed or disabled: the caller
        retries or claims the hub on False, and sets the entrant up
        normally on None.
        """
        hass = self._hass
        # A hub removed before the reload looked it up is re-checked
        # below.
        if self._async_entrant_transfers(hub, entry) or (
            hub.state is not ConfigEntryState.LOADED
        ):
            with contextlib.suppress(UnknownEntry, OperationNotAllowed):
                await hass.config_entries.async_reload(hub.entry_id)
        # A hub removal or disable which won the hub's lock leaves no
        # hub to merge into; the entrant keeps its data and takes the
        # hub for itself.
        if (
            hass.config_entries.async_get_entry(hub.entry_id) is not hub
            or hub.disabled_by is not None
        ):
            return False
        # A hub whose reload could not complete its setup cannot poll a
        # merged router: the entrant keeps its data, sets up standalone,
        # and the repair points at the failed hub; the next startup
        # migration retries the merge once the hub is healthy. A hub
        # stuck in a failed-unload state comes back from the reload as
        # False and is merged anyway, as its own failure is visible on
        # the hub and its retry picks the merged router up.
        if hub.state in (
            ConfigEntryState.NOT_LOADED,
            ConfigEntryState.SETUP_ERROR,
        ):
            self._async_create_migration_failed_issue(entry, self._async_host_of(entry))
            return None
        # The flip's warnings reach the subentries the flip turns on:
        # the hub's own routers, which the entrant's transfer does not
        # touch.
        hub_subentries = list(hub.subentries.values())
        created, collision_subentries = self._async_transfer_to_hub(hub, entry)
        if entry.subentries or entry.data:
            # A collision with differing settings kept its router on the
            # entrant: it stays in place and polls on its own entry,
            # and the collision repair points at resolving it; its
            # preference does not move the hub's for the kept router,
            # but the routers the transfer added to the hub poll on the
            # hub's preference from now on, so the hub keeps polling
            # when the entrant polled.
            self._async_log_collisions(collision_subentries, entry_kept=True)
            if created and self._async_reconcile_polling(hub, [entry]):
                for subentry in hub_subentries:
                    self._async_create_polling_enabled_issue(hub, subentry)
                # A collision-only merge adds no subentry, so nothing
                # else schedules a refresh; the loaded hub needs one to
                # arm the periodic tick, which an unloaded hub re-arms
                # on setup.
                if hub.state is ConfigEntryState.LOADED:
                    hub.runtime_data.async_schedule_subentry_refresh(hass, hub)
            return None
        # The entrant is a shell now; its removal needs the setup lock
        # core holds for the rest of the setup, so it runs in a
        # deferred task.
        hass.async_create_task(self._deferred_removal(entry))
        self._async_log_collisions(collision_subentries, entry_kept=False)
        # A routerless leftover absorbs nothing, so the hub's polling
        # preference stands; only absorbed routers or collisions count.
        if (created or collision_subentries) and self._async_reconcile_polling(
            hub, [entry]
        ):
            for subentry in hub_subentries:
                self._async_create_polling_enabled_issue(hub, subentry)
            # A collision-only merge adds no subentry, so nothing else
            # schedules a refresh; the loaded hub needs one to arm the
            # periodic tick, which an unloaded hub re-arms on setup.
            if hub.state is ConfigEntryState.LOADED:
                hub.runtime_data.async_schedule_subentry_refresh(hass, hub)
        return True

    @callback
    def _async_entrant_transfers(
        self,
        hub: UbusConfigEntry,
        entry: UbusConfigEntry,
    ) -> bool:
        """Return whether the merge moves any router from the entrant to the hub.

        A router transfers when it is novel on the hub, or when it
        collides with an identical configuration, which the merge drops
        from the entrant; a collision whose settings differ keeps its
        router on the entrant, and moves nothing to the hub.
        """
        routers = [
            (subentry.unique_id, subentry.data)
            for subentry in entry.subentries.values()
        ]
        if entry.data:
            routers.append((entry.data[CONF_HOST], entry.data))
        for unique_id, data in routers:
            kept = next(
                (
                    existing
                    for existing in hub.subentries.values()
                    if existing.unique_id == unique_id
                ),
                None,
            )
            if kept is None:
                # A novel router is added to the hub, which needs the
                # reload to set it up and poll it.
                return True
            if not _differing_collision_keys(kept.data, data):
                # An identical duplicate is dropped from the entrant
                # with its trackers moving to the hub, whose reload
                # normalizes their ids.
                return True
        return False

    async def _async_consolidate_other(
        self,
        hub: UbusConfigEntry,
        other: UbusConfigEntry,
    ) -> None:
        """Merge one quiescent disabled entry into the hub.

        The entry is quiescent and NOT_LOADED by the re-check in
        `_async_consolidate_disabled`, so the public unload succeeds;
        the re-check after it guards a removal which won the race, and
        the removal is deferred, as awaiting it would wait on the
        entry's lock, which a re-enable waits on the hub in turn. The
        routers which move to the hub poll on its preference from now
        on, so the hub's polling preference is reconciled against the
        entry's, as in the other merge paths.
        """
        hass = self._hass
        host = self._async_host_of(other)
        try:
            unloaded = await hass.config_entries.async_unload(other.entry_id)
        except UnknownEntry:
            # A removal which won the entry's lock left nothing to merge.
            return
        except OperationNotAllowed:
            # A concurrent setup or unload settled the entry into a state
            # the quiescent re-check did not see; its own setup or the
            # next pass handles it.
            return
        if not unloaded:
            self._async_create_migration_failed_issue(other, host)
            return
        if (
            hass.config_entries.async_get_entry(other.entry_id) is not other
            or hass.config_entries.async_get_entry(hub.entry_id) is not hub
        ):
            return
        hub_subentries = list(hub.subentries.values())
        created, collision_subentries = self._async_transfer_to_hub(hub, other)
        if other.subentries or other.data:
            # A collision with differing settings kept its router on the
            # entry: it stays disabled in place, and the collision
            # repair points at resolving it; the next re-enable merges
            # what is left. The routers the transfer added to the hub
            # poll on the hub's preference from now on, so the hub
            # keeps polling when the entry polled.
            self._async_log_collisions(collision_subentries, entry_kept=True)
            if created and self._async_reconcile_polling(hub, [other]):
                for subentry in hub_subentries:
                    self._async_create_polling_enabled_issue(hub, subentry)
                if hub.state is ConfigEntryState.LOADED:
                    hub.runtime_data.async_schedule_subentry_refresh(hass, hub)
            return
        self._merging.add(other.entry_id)
        hass.async_create_task(self._deferred_removal(other))
        self._async_log_collisions(collision_subentries, entry_kept=False)
        # A routerless leftover absorbs nothing, so the hub's polling
        # preference stands; only absorbed routers or collisions count.
        if (created or collision_subentries) and self._async_reconcile_polling(
            hub, [other]
        ):
            for subentry in hub_subentries:
                self._async_create_polling_enabled_issue(hub, subentry)
            # A collision-only merge adds no subentry, so nothing else
            # schedules a refresh; the loaded hub needs one to arm the
            # periodic tick, which an unloaded hub re-arms on setup.
            if hub.state is ConfigEntryState.LOADED:
                hub.runtime_data.async_schedule_subentry_refresh(hass, hub)

    @callback
    def _async_host_of(self, entry: UbusConfigEntry) -> str:
        """Return the host an entry's migration repair points at.

        An entry set up before the migration converted its own data
        into a subentry, so the host lives in the subentry title then.
        """
        if host := entry.data.get(CONF_HOST):
            return host
        if entry.subentries:
            return next(iter(entry.subentries.values())).title
        return entry.entry_id

    @callback
    def _async_create_migration_failed_issue(
        self,
        entry: UbusConfigEntry,
        host: str,
    ) -> None:
        """Create the repair for an entry which could not be merged.

        The entry is left in place untouched, so its router keeps
        polling on its own entry; the repair points at fixing the cause.
        """
        _LOGGER.warning(
            "Could not migrate ubus entry %s to the hub; leaving it in place instead",
            entry.entry_id,
        )
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"migration_failed_{entry.entry_id}",
            config_entry_id=entry.entry_id,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key="migration_failed",
            translation_placeholders={"host": host},
        )

    @callback
    def _async_record_host_collision(
        self,
        hub: UbusConfigEntry,
        kept: ConfigSubentry,
        duplicate_data: Mapping[str, Any],
    ) -> bool:
        """Surface a duplicate router configuration the merge kept separate.

        The hub keeps its copy of a colliding router, so a configuration
        which differs from the kept one is lost from the hub's view: it
        is recorded on the kept subentry, where the user can compare it
        against the kept configuration and restore it. Returns whether
        the configurations differ, i.e. whether a repair was created; an
        identical duplicate carries nothing to retain, so its entry is
        removed like any other merged entry.
        """
        differing = _differing_collision_keys(kept.data, duplicate_data)
        if not differing:
            return False
        _LOGGER.warning(
            "Host %s was also configured differently on the merged entry (%s); keeping the hub's configuration",
            kept.title,
            ", ".join(_COLLISION_FIELDS.get(key, key) for key in differing),
        )
        # No password value reaches the repair; each other setting is the
        # kept value, then the other entry's.
        differences = "; ".join(
            (
                _COLLISION_FIELDS.get(key, key)
                if key == CONF_PASSWORD
                else f"{_COLLISION_FIELDS.get(key, key)}: "
                f"{_effective_collision_value(kept.data, key)} → "
                f"{_effective_collision_value(duplicate_data, key)}"
            )
            for key in differing
        )
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"migration_host_collision_{kept.subentry_id}",
            config_entry_id=hub.entry_id,
            config_subentry_id=kept.subentry_id,
            is_fixable=False,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="migration_host_collision",
            translation_placeholders={
                "host": kept.title,
                "differences": differences,
            },
            data={
                **{
                    f"kept {key}": _effective_collision_value(kept.data, key)
                    for key in differing
                    if key != CONF_PASSWORD
                },
                **{
                    f"other {key}": _effective_collision_value(duplicate_data, key)
                    for key in differing
                    if key != CONF_PASSWORD
                },
            },
        )
        return True

    def _async_log_collisions(
        self,
        collision_subentries: list[ConfigSubentry],
        entry_kept: bool,
    ) -> None:
        """Log the routers a merge kept on the hub over a duplicate."""
        if collision_subentries:
            # The log records which host the hub kept, and it is safe
            # to log even when the hub was removed in the meantime.
            if entry_kept:
                _LOGGER.warning(
                    "Host %s already exists on the hub with different settings; keeping the duplicate entry in place for the user to resolve",
                    ", ".join(subentry.title for subentry in collision_subentries),
                )
            else:
                _LOGGER.warning(
                    "Host %s already exists on the hub; removing the duplicate ubus entry",
                    ", ".join(subentry.title for subentry in collision_subentries),
                )

    async def _deferred_removal(self, entry: UbusConfigEntry) -> None:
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
        hub: UbusConfigEntry,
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
            is_fixable=True,
            is_persistent=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="migration_polling_enabled",
            translation_placeholders={"host": subentry.title},
        )

    @callback
    def _async_transfer_to_hub(
        self,
        hub: UbusConfigEntry,
        entry: UbusConfigEntry,
    ) -> tuple[list[ConfigSubentry], list[ConfigSubentry]]:
        """Re-parent this entry's trackers and routers to the hub, then empty it.

        The hub's tracker ids are normalized after the re-parent, as the
        transferred ids may still carry the router's raw case. A host
        collision only skips the colliding router; the remaining routers
        are still transferred. A collision whose settings differ keeps
        its router on the entry, which is not emptied, so it survives to
        poll the router on its own entry. Returns the subentries added
        to the hub and the hub subentries which the colliding routers
        are kept on.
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
        _async_normalize_tracker_unique_ids(
            device_registry, entity_registry, hub.entry_id
        )
        collision_subentries: list[ConfigSubentry] = []
        created_subentries: list[ConfigSubentry] = []
        kept_subentries: list[ConfigSubentry] = []
        keep_data = False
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
                # transferred below. Differing settings keep the router
                # on its entry, so the entry survives to poll it with
                # its own configuration.
                kept = next(
                    existing
                    for existing in hub.subentries.values()
                    if existing.unique_id == subentry.unique_id
                )
                if self._async_record_host_collision(hub, kept, subentry.data):
                    kept_subentries.append(subentry)
                collision_subentries.append(kept)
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
                kept = next(
                    existing
                    for existing in hub.subentries.values()
                    if existing.unique_id == data[CONF_HOST]
                )
                if self._async_record_host_collision(hub, kept, data):
                    keep_data = True
                collision_subentries.append(kept)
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
                    is_fixable=True,
                    is_persistent=True,
                    issue_domain=DOMAIN,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="migration_disabled_entry",
                    translation_placeholders={"host": created.title},
                )
        elif entry.pref_disable_polling and not hub.pref_disable_polling:
            for created in created_subentries:
                self._async_create_polling_enabled_issue(hub, created)
        # The entry is a shell now, except for a router a differing
        # collision kept on it: clearing only what was transferred
        # means a failed removal cannot leave a duplicate poller behind,
        # and the kept router still polls on its own entry.
        kept_ids = {subentry.subentry_id for subentry in kept_subentries}
        for subentry in list(entry.subentries.values()):
            if subentry.subentry_id not in kept_ids:
                self._hass.config_entries.async_remove_subentry(
                    entry, subentry.subentry_id
                )
        if not keep_data:
            self._hass.config_entries.async_update_entry(
                entry, data={}, version=CONFIG_ENTRY_VERSION
            )
        return created_subentries, collision_subentries

    @callback
    def _async_reconcile_polling(
        self, hub: UbusConfigEntry, entrants: list[UbusConfigEntry]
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
    def async_convert_to_subentry(self, entry: UbusConfigEntry) -> None:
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
def _host_held_by_other_entry(
    hass: HomeAssistant, hub: UbusConfigEntry, host: str
) -> bool:
    """Return whether an entry besides this hub still holds the host."""
    return any(
        other is not hub
        and (
            any(subentry.unique_id == host for subentry in other.subentries.values())
            or other.data.get(CONF_HOST) == host
        )
        for other in hass.config_entries.async_entries(DOMAIN)
    )


def _async_trackers_for_entry(
    entity_registry: er.EntityRegistry,
    config_entry_id: str,
) -> list[er.RegistryEntry]:
    """Return this entry's ubus tracker registry entries."""
    return [
        registry_entry
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, config_entry_id
        )
        if registry_entry.domain == DEVICE_TRACKER_DOMAIN
        and registry_entry.platform == DOMAIN
        and registry_entry.unique_id is not None
    ]


@callback
def _async_normalize_tracker_unique_ids(
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry_id: str,
) -> None:
    """Normalize pre-existing tracker unique ids to lowercase MACs.

    Trackers created before MACs were normalized keep the router's raw
    case; re-pointing the unique id reuses the entity, with its entity
    id and customizations, instead of creating a duplicate. Duplicates
    are removed with their devices.
    """
    by_mac: dict[str, list[er.RegistryEntry]] = {}
    for registry_entry in _async_trackers_for_entry(entity_registry, config_entry_id):
        by_mac.setdefault(registry_entry.unique_id.lower(), []).append(registry_entry)
    # A tracker disabled only by its config entry or device is in a
    # derived state which clears when those are re-enabled, so it still
    # counts as an established tracker.
    derived_disabled = (
        None,
        er.RegistryEntryDisabler.CONFIG_ENTRY,
        er.RegistryEntryDisabler.DEVICE,
    )
    for entries in by_mac.values():
        if len(entries) == 1 and entries[0].unique_id == entries[0].unique_id.lower():
            continue
        # An enabled tracker is the established one over a disabled
        # duplicate; between equally established trackers the oldest wins.
        candidates = [
            entry for entry in entries if entry.disabled_by in derived_disabled
        ] or entries
        survivor = min(candidates, key=lambda entry: entry.created_at)
        for entry in entries:
            if entry is not survivor:
                entity_registry.async_remove(entry.entity_id)
                _async_merge_duplicate_device(
                    device_registry, entity_registry, entry, survivor
                )
        if survivor.unique_id != survivor.unique_id.lower():
            # Another entry may own the normalized unique id already,
            # such as a failed migration or a newer-schema entry which
            # the consolidation leaves in place; the registry would
            # raise on the rename and abort the whole transfer.
            if (
                entity_registry.async_get_entity_id(
                    DEVICE_TRACKER_DOMAIN, DOMAIN, survivor.unique_id.lower()
                )
                is None
            ):
                entity_registry.async_update_entity(
                    survivor.entity_id, new_unique_id=survivor.unique_id.lower()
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
def _async_fill_merged_device_settings(
    device_registry: dr.DeviceRegistry,
    survivor: dr.DeviceEntry,
    losers: Sequence[dr.DeviceEntry],
) -> None:
    """Fill the survivor's missing settings from the merged losers.

    A name or area only the losers carry would change name- or
    area-targeted actions once they are gone, so it moves to the
    survivor when they agree on one; labels are unioned. The
    survivor's own settings always win.
    """
    loser_labels = set().union(*(loser.labels for loser in losers))
    areas = {loser.area_id for loser in losers if loser.area_id is not None}
    names = {loser.name_by_user for loser in losers if loser.name_by_user is not None}
    area_id: str | Undefined = Undefined
    if survivor.area_id is None and len(areas) == 1:
        area_id = next(iter(areas))
    name_by_user: str | Undefined = Undefined
    if survivor.name_by_user is None and len(names) == 1:
        name_by_user = next(iter(names))
    if not loser_labels and area_id is Undefined and name_by_user is Undefined:
        return
    device_registry.async_update_device(
        survivor.id,
        labels=survivor.labels | loser_labels,
        area_id=area_id,
        name_by_user=name_by_user,
    )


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
    _async_fill_merged_device_settings(device_registry, survivor, [loser])


@callback
def _async_merge_duplicate_device(
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entry: er.RegistryEntry,
    survivor: er.RegistryEntry,
) -> None:
    """Merge a duplicate tracker's device into the survivor's device.

    Left behind, the duplicate's device is where a later re-parent
    attaches the survivor, and deleting the survivor's device then
    drops the survivor's own device, with its area, name and
    automation references.
    """
    dup_device = (
        device_registry.async_get(entry.device_id, include_child_devices=False)
        if entry.device_id
        else None
    )
    survivor = entity_registry.entities[survivor.entity_id]
    survivor_device = (
        device_registry.async_get(survivor.device_id, include_child_devices=False)
        if survivor.device_id
        else None
    )
    if dup_device is None or dup_device is survivor_device:
        return
    if survivor_device is None:
        # The survivor has no device; keep the duplicate's, moved to the
        # survivor's config entry.
        if TYPE_CHECKING:
            assert survivor.config_entry_id is not None
        device_registry.async_update_device(
            dup_device.id, new_config_entry_id=survivor.config_entry_id
        )
        entity_registry.async_update_entity(survivor.entity_id, device_id=dup_device.id)
        return
    _async_merge_device_into(
        device_registry, entity_registry, survivor_device, dup_device
    )


@callback
def _async_reparent(
    hub: UbusConfigEntry,
    entry: UbusConfigEntry,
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
    earlier consolidation may have moved identities into it. The pool and
    the identity index are built once for every consolidation, as a
    device which shared an identity with a group the consolidation
    already merged would have joined that group, so the later groups
    need no fresher view.
    """
    for registry_entry in _async_trackers_for_entry(entity_registry, entry.entry_id):
        entity_registry.async_update_entity(
            registry_entry.entity_id, config_entry_id=hub.entry_id
        )
    pool = [
        candidate
        for candidate in device_registry.devices
        if candidate.config_entry_id in entry_ids
    ]
    pool_positions = {device.id: position for position, device in enumerate(pool)}
    identity_index: dict[tuple[str, str], list[str]] = {}
    for device in pool:
        for identity in device.connections | device.identifiers:
            identity_index.setdefault(identity, []).append(device.id)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        live = device_registry.async_get(device.id, include_child_devices=False)
        if live is None:
            # Already merged into an earlier device's group.
            continue
        target = _consolidate_device_group(
            device_registry, entity_registry, live, pool_positions, identity_index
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
    pool_positions: dict[str, int],
    identity_index: dict[tuple[str, str], list[str]],
) -> dr.DeviceEntry:
    """Merge the devices connected to the seed into one, and return it.

    A device on the hub or the migrating entry which shares a connection
    or identifier with a group member is in the group, transitively. The
    pool stops at the migrating entry, as a device on another entry is
    consolidated by that entry's own migration: pulling it in could
    delete a device on an entry whose migration cannot unload it. A
    candidate the index still lists but the registry no longer holds was
    merged into an earlier group, and the candidates are walked in pool
    order, so the group's order never depends on the identity walk. The
    members are removed before the survivor claims any identity, as a
    claim against a member still on the survivor's entry would collide.
    """
    group: list[dr.DeviceEntry] = [seed]
    members: set[str] = {seed.id}
    frontier: list[dr.DeviceEntry] = [seed]
    while frontier:
        device = frontier.pop()
        candidates: set[str] = set()
        for identity in device.connections | device.identifiers:
            candidates.update(identity_index.get(identity, ()))
        for candidate_id in sorted(candidates, key=pool_positions.__getitem__):
            if candidate_id in members:
                continue
            candidate = device_registry.async_get(
                candidate_id, include_child_devices=False
            )
            if candidate is None:
                # Merged into an earlier group.
                continue
            members.add(candidate_id)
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
    _async_fill_merged_device_settings(
        device_registry,
        survivor,
        [device for device in group if device is not survivor],
    )
    return survivor
