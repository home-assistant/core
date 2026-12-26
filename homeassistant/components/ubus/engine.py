"""The global presence engine — the installation-wide merger (DESIGN.md §4, §8).

One per installation, stored in ``hass.data[DOMAIN]`` so it outlives every zone
entry. It consumes each zone coordinator's published ``ClientPresence``, keeps
the per-client rule machinery (§8: the active sighting, the last absence
attestation, and ``Seen(D)``), evaluates ``home`` / ``not_home`` /
``unavailable``, and directs the owning entry to stand each device's entity up.

Delivery is scoped per client: ``subscribe(mac)`` registers one tracker's
callback and bootstraps it with the current verdict, so a tracker never wakes
for another client's change (DESIGN.md §12). An evaluation whose verdicts
changed also fires the component-scoped ``SIGNAL_CLIENTS_UPDATED`` event
carrying the changed MACs.

It is a pure merger: it does not poll, does not own in-flight state (the poll
queue), does not create or own entities, and does not write entry structure.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING

from homeassistant.components.device_tracker.const import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
)
from homeassistant.components.zone import async_get_enclosing_zones
from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.const import STATE_HOME, STATE_NOT_HOME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DEFAULT_CONSIDER_HOME, DEFAULT_ZONE, DOMAIN, SIGNAL_CLIENTS_UPDATED
from .coordinator import ClientPresence, UbusZoneCoordinator
from .poll_queue import PollQueue

if TYPE_CHECKING:
    from .device_tracker import UbusEntryController

_LOGGER = logging.getLogger(__name__)

# The default window an attestation with no zone is sticky for (§8): the one
# window value the design fixes independently of tuning.
DEFAULT_WINDOW = timedelta(seconds=DEFAULT_CONSIDER_HOME)


@dataclass(frozen=True, slots=True)
class Sighting:
    """One router's sighting of one MAC, as the engine tracks it (§8).

    The engine's per-device provenance: which zone's which router saw the
    device, when, and under what hostname.
    """

    zone_id: str
    entry_id: str
    subentry_id: str
    router: str
    time: datetime
    hostname: str | None


@dataclass(frozen=True, slots=True)
class Attestation:
    """The last absence attestation: when, and the zone it was attested in."""

    time: datetime
    zone_id: str | None


@dataclass(frozen=True, slots=True)
class PresenceVerdict:
    """What a tracker reports for one device (DESIGN.md §3.5, §8)."""

    state: str | None
    available: bool
    in_zones: list[str]
    source: str | None
    hostname: str | None


@dataclass(slots=True)
class _Device:
    """Per-MAC rule machinery (DESIGN.md §8, Evidence kept per device)."""

    active: Sighting | None = None
    seen: set[str] = field(default_factory=set)  # Seen(D): zones since last start
    attestation: Attestation | None = None
    owner_entry_id: str | None = None
    verdict: PresenceVerdict | None = None


@dataclass(slots=True)
class _Zone:
    """A registered (loaded) zone."""

    entry_id: str
    zone_id: str
    # None is the inert window of a polling-disabled zone (§8): no lapse check
    # against it ever elapses.
    window: timedelta | None
    coordinator: UbusZoneCoordinator
    # A zone that has not published yet vouches for nothing: its configured
    # routers have not answered, and a zero-router zone is only vacuously
    # complete once its first (empty) publish lands.
    presence: ClientPresence = field(default_factory=lambda: ClientPresence({}, False))
    controller: UbusEntryController | None = None


def _fold_device(
    dev_reg: dr.DeviceRegistry, survivor: dr.DeviceEntry, departing: dr.DeviceEntry
) -> None:
    """Fold the departing device's links and user settings into the survivor.

    Connections are unique per config entry, so two entries can each hold a
    device for the same MAC. Reconciling folds the departing one's user
    editable data into the device the survivor already owns, so removing the
    duplicate loses nothing (§11). ``async_update_device`` is a no-op when the
    survivor already carries every value.
    """
    dev_reg.async_update_device(
        survivor.id,
        labels=survivor.labels | departing.labels,
        name_by_user=survivor.name_by_user or departing.name_by_user,
        area_id=survivor.area_id or departing.area_id,
    )


def transfer_client_device(
    hass: HomeAssistant,
    mac: str,
    from_entry_id: str | None,
    to_entry_id: str,
) -> None:
    """Re-parent a MAC's tracker and move or reconcile its device to an entry.

    The tracker moves only when the departing entry owns it (or memory is
    cold): a device record and a tracker can belong to different entries, and
    removing one entry must not reparent another entry's live tracker to the
    target — the device record still moves. The order is load-bearing (§4,
    Ownership): the entity registry entry is re-parented first, because
    moving a device cascade-deletes the entities owned by the old entry and
    linked to it (``entity_registry.async_device_modified``) — the tracker
    must already belong to the new entry when the device moves. The device
    then moves; when the target already owns a device for the same MAC, the
    departing device's links and user settings are folded into it and the
    duplicate is removed, because transferring a second same-MAC device would
    raise ``DeviceConnectionCollisionError`` (connections are unique per
    entry). With no device to move, the new owner's platform add creates it.
    """
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    connection = (dr.CONNECTION_NETWORK_MAC, mac)

    from_device = (
        dev_reg.async_get_device_by_connection(connection, from_entry_id)
        if from_entry_id is not None
        else None
    )
    to_device = dev_reg.async_get_device_by_connection(connection, to_entry_id)
    entity_id = ent_reg.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
    # A tracker owned by a third entry is not ours to move: the lookup above
    # is global, so without this guard a removal would reparent another
    # entry's live tracker to the target. Cold memory (no departing owner)
    # keeps moving the tracker — the registry names no owner to guard by.
    if entity_id is not None and from_entry_id is not None:
        entity = ent_reg.async_get(entity_id)
        if (
            entity is not None
            and entity.config_entry_id is not None
            and entity.config_entry_id not in (from_entry_id, to_entry_id)
        ):
            entity_id = None

    if to_device is not None:
        # Reconcile: point the tracker at the surviving device and re-owner it
        # before the duplicate is removed, so the removal's cascade cannot
        # unlink or delete it. An explicitly disabled departing device — USER
        # or INTEGRATION — carries its disable over, replacing the survivor's
        # derived CONFIG_ENTRY disable: the surviving device is disabled
        # *before* the tracker's link changes, so the user's choice survives
        # the re-link instead of being cleared as a derived disabler (§4,
        # Ownership). A derived disable is not a choice and is not copied.
        if (
            from_device is not None
            and from_device.disabled_by is not None
            and from_device.disabled_by
            in (dr.DeviceEntryDisabler.USER, dr.DeviceEntryDisabler.INTEGRATION)
            and to_device.disabled_by in (None, dr.DeviceEntryDisabler.CONFIG_ENTRY)
        ):
            dev_reg.async_update_device(
                to_device.id, disabled_by=from_device.disabled_by
            )
        if entity_id is not None:
            ent_reg.async_update_entity(
                entity_id, config_entry_id=to_entry_id, device_id=to_device.id
            )
        if from_device is not None:
            _fold_device(dev_reg, to_device, from_device)
            dev_reg.async_remove_device(from_device.id)
        return

    # Move: the target has no device for this MAC. Re-owner the tracker, then
    # move the departing device under it.
    if entity_id is not None:
        ent_reg.async_update_entity(entity_id, config_entry_id=to_entry_id)
    if from_device is not None:
        dev_reg.async_update_device(from_device.id, new_config_entry_id=to_entry_id)


class PresenceEngine:
    """Merge every zone's presence and decide each device's state."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the engine and the installation-wide poll queue."""
        self._hass = hass
        self.poll_queue = PollQueue(hass)
        self._zones: dict[str, _Zone] = {}  # entry_id -> zone
        # entry_id -> the zone_id it most recently registered, kept past a
        # withdrawal so a rebind or a removal can retire the old zone from
        # Seen(D) permanently (§9); a withdrawn zone's veto waits for a reload,
        # a removed or rebound one's does not.
        self._entry_zone_ids: dict[str, str] = {}
        self._devices: dict[str, _Device] = {}  # mac -> rule machinery
        # MACs with a hand-off in flight: platform stand-ups wait for the
        # device transfer instead of racing it (§4).
        self._pending_handoffs: set[str] = set()
        self._subscribers: dict[str, set[Callable[[PresenceVerdict], None]]] = {}

    # -- zone lifecycle -------------------------------------------------------

    @callback
    def async_register_zone(
        self,
        coordinator: UbusZoneCoordinator,
        zone_id: str,
        window: timedelta | None,
    ) -> None:
        """Register a loaded zone: its coordinator, identity and window.

        Re-registering an entry (a zone reconfigure) keeps the entry's
        controller: the platform does not reload with the data change. A
        reconfigure that rebound the entry to a *different* zone retires the
        old zone from every device's ``Seen(D)`` at once (§9): the entry can
        never load that zone again, so leaving it there would veto those
        devices' absence until a restart instead of until a reload.
        """
        entry_id = coordinator.config_entry.entry_id
        zone = _Zone(entry_id, zone_id, window, coordinator)
        if (existing := self._zones.get(entry_id)) is not None:
            zone.controller = existing.controller
        self._zones[entry_id] = zone
        previous = self._entry_zone_ids.get(entry_id)
        self._entry_zone_ids[entry_id] = zone_id
        if previous is not None and previous != zone_id:
            self._retire_zone_id(previous)
            self._refresh_expiry()

    @callback
    def async_zone_holder(
        self, zone_id: str, *, exclude_entry_id: str
    ) -> UbusZoneCoordinator | None:
        """Return another entry's coordinator registered for the zone, if any.

        Load-time zone validation consults this before setup yields: Core
        sets entries up concurrently, so a peer can hold the zone in the
        engine before it finishes loading, which a loaded-only entry lookup
        misses.
        """
        for zone in self._zones.values():
            if zone.zone_id == zone_id and zone.entry_id != exclude_entry_id:
                return zone.coordinator
        return None

    @callback
    def async_forget_entry(self, entry_id: str) -> None:
        """Retire a removed entry's zone from ``Seen(D)`` permanently (§9).

        Runs in the entry-removal hook after the trackers moved: the entry is
        gone for good, so its zone can never load again and must stop vetoing
        new absence for the devices it sighted — a temporary withdrawal keeps
        the veto waiting for a reload, a permanent removal does not.
        """
        if (zone_id := self._entry_zone_ids.pop(entry_id, None)) is not None:
            retired = [
                device for device in self._devices.values() if zone_id in device.seen
            ]
            for device in retired:
                device.seen.discard(zone_id)
            # With no zone left loaded nothing remains to vouch for absence:
            # the removal itself attests it for the devices the zone sighted
            # (§9). A device the zone never sighted gets no attestation — an
            # empty scope vouches for nothing (R4).
            if not self._zones:
                now = dt_util.utcnow()
                for device in retired:
                    device.attestation = Attestation(time=now, zone_id=None)
        self._evaluate()

    def _retire_zone_id(self, zone_id: str) -> None:
        """Drop a zone from every device's ``Seen(D)`` (§9, permanent removal)."""
        for device in self._devices.values():
            device.seen.discard(zone_id)

    @callback
    def async_unregister_zone(self, entry_id: str) -> None:
        """Withdraw a zone whose entry stopped being loaded.

        The withdrawn zone stops contributing and drops out of the fallback
        scope, but stays in the ``Seen(D)`` of the devices it sighted, so it
        keeps vetoing new absence claims for them until it loads again and
        answers a poll (§9). Its sightings claim nothing anymore: devices
        whose only evidence was it fall to ``unavailable``.
        """
        self._zones.pop(entry_id, None)
        self._evaluate()

    @callback
    def async_set_zone_window(self, entry_id: str, window: timedelta | None) -> None:
        """Apply a live window change (options flow) and re-evaluate."""
        if (zone := self._zones.get(entry_id)) is not None:
            zone.window = window
            self._evaluate()

    @callback
    def async_set_controller(
        self, entry_id: str, controller: UbusEntryController
    ) -> None:
        """Register the entry's create/release controller (device_tracker platform).

        Seeds the merge from the entry's registry trackers, then stands up the
        entities this entry owns: the platform may come up after the
        coordinator's first publication. The evaluation that follows attests
        the seeded records against the first tables, so an offline tracker
        stands up with its verdict instead of waiting for a next evaluation
        that a polling-disabled entry never runs (§4, registry bootstrap).
        """
        if (zone := self._zones.get(entry_id)) is not None:
            zone.controller = controller
            self._seed_registry(entry_id)
            self._evaluate()

    @callback
    def async_adopt_registry(self, entry_id: str) -> None:
        """Adopt registry trackers an entry gained after its bootstrap (§11).

        The migration repairs run after the loaded survivor has bootstrapped,
        and a transfer re-parents the refused entry's trackers into its
        registry: without adoption those offline MACs would enter no merge and
        stand as registry ghosts — no verdict, no live tracker — until
        re-sighted or reloaded. Re-running the bootstrap's seeding adopts them
        exactly as the load-time seed did, and the evaluation attests their
        absence from the current tables. A no-op while the entry has no zone:
        the dedupe pass runs before any entry loads, and that entry's
        bootstrap seeds the records when it does.
        """
        if self._zones.get(entry_id) is None:
            return
        self._seed_registry(entry_id)
        self._evaluate()

    def _seed_registry(self, entry_id: str) -> None:
        """Seed the merge from the entry's registry trackers and stand them up.

        A registered MAC absent from every router's table would never enter
        the merge otherwise; seeding lets the fallback attest or home it
        instead of leaving it unknown until a sighting (§4).
        """
        zone = self._zones[entry_id]
        registry_macs = set(self._registry_macs(entry_id))
        for mac in registry_macs:
            device = self._device(mac)
            if mac in self._pending_handoffs:
                # A hand-off in flight directs the ownership transition (§4).
                continue
            if device.active is not None and device.active.entry_id == entry_id:
                # Sighted before the controller registered: the replay's
                # hand-off moves the record; assigning here orphans it (§4).
                continue
            # Re-own explicitly transferred trackers, or the stand-up below
            # skips them as registry ghosts (§11).
            device.owner_entry_id = entry_id
        for mac, device in list(self._devices.items()):
            active = device.active
            if (
                active is not None
                and active.entry_id == entry_id
                and device.owner_entry_id != entry_id
            ):
                # Sighted while the platform was coming up: replay the
                # ownership move through the hand-off (§4).
                self._direct_ownership(mac, device)
            if device.owner_entry_id != entry_id:
                continue
            if mac in self._pending_handoffs:
                # A stand-up now would race the pending hand-off (§4).
                continue
            # Stand up the entry's owned trackers; stale ones wait for the
            # device's next spotting, so a reload cannot resurrect a tracker
            # the user deleted (R10, §4).
            if mac in registry_macs or (
                active is not None
                and active.entry_id == entry_id
                and active.subentry_id in zone.presence.clients.get(mac, {})
            ):
                self._ensure_entity(entry_id, mac)

    def _registry_macs(self, entry_id: str) -> list[str]:
        """Return the MACs of the device trackers registered to an entry."""
        entity_registry = er.async_get(self._hass)
        return [
            entity.unique_id
            for entity in er.async_entries_for_config_entry(entity_registry, entry_id)
            if entity.platform == DOMAIN and entity.unique_id is not None
        ]

    def _entry_client_macs(self, entry_id: str) -> list[str]:
        """Return every MAC the departing entry's registry records name.

        The transfer list is the departing entry's registry records (§4,
        Ownership): its trackers and its client devices. A device whose
        tracker the user deleted has no entity to move, but its device record
        still belongs to the departing entry — the removal's purge deletes it
        with the entry, taking the device automations keyed to it, unless the
        record moves to a survivor first.
        """
        macs = self._registry_macs(entry_id)
        dev_reg = dr.async_get(self._hass)
        known = set(macs)
        device_macs = {
            dr.format_mac(connection_id)
            for device in dr.async_entries_for_config_entry(dev_reg, entry_id)
            for connection_type, connection_id in device.connections
            if connection_type == dr.CONNECTION_NETWORK_MAC
        }
        return [*macs, *sorted(device_macs - known)]

    # -- publication from a coordinator ---------------------------------------

    @callback
    def async_publish_zone(
        self, coordinator: UbusZoneCoordinator, presence: ClientPresence
    ) -> None:
        """Take a zone's freshly computed presence and re-evaluate every device."""
        entry_id = coordinator.config_entry.entry_id
        if (zone := self._zones.get(entry_id)) is None:
            return
        zone.presence = presence
        # Seen(D): a zone that lists a device has sighted it since the last
        # start — RAM-only, cleared by a restart, never persisted (§8).
        for mac in presence.clients:
            self._device(mac).seen.add(zone.zone_id)
        self._evaluate()

    # -- entity subscription ---------------------------------------------------

    def subscribe(
        self, mac: str, on_verdict: Callable[[PresenceVerdict], None]
    ) -> CALLBACK_TYPE:
        """Register a tracker for a MAC and bootstrap it with the current verdict.

        The bootstrap is what closes the gap between creation and the first
        publication (DESIGN.md §4, Creation precedes reporting): the engine
        hands the entity its current verdict at once, so a fresh entity
        reports the present state immediately instead of waiting.
        """
        self._subscribers.setdefault(mac, set()).add(on_verdict)
        on_verdict(self.async_get_verdict(mac))
        return lambda: self.unsubscribe(mac, on_verdict)

    def unsubscribe(
        self, mac: str, on_verdict: Callable[[PresenceVerdict], None]
    ) -> None:
        """Stop delivering verdicts for a MAC to an entity going away."""
        if (subs := self._subscribers.get(mac)) is not None:
            subs.discard(on_verdict)
            if not subs:
                del self._subscribers[mac]

    @callback
    def async_get_verdict(self, mac: str) -> PresenceVerdict:
        """Return the device's current verdict without side effects.

        No attestation stamping and no ownership direction happen here, so it
        is safe to call from an entity's bootstrap.
        """
        device = self._device(mac)
        self._merge_active(mac, device)
        return self._decide(device, mac, dt_util.utcnow(), stamp=False)

    def async_earliest_attestation_deadline(self, now: datetime) -> datetime | None:
        """Return the earliest finite attestation deadline still pending (§8).

        An attestation lapses at ``time + window`` — the zone's window, or
        the fixed default window when it carries no zone — and the lapse
        changes the verdict, so its deadline needs a timer even where no
        poll and no witness deadline would ever fire (polling disabled). An
        attestation in an inert (polling-disabled) zone never lapses and is
        not reported.
        """
        deadline: datetime | None = None
        for device in self._devices.values():
            attestation = device.attestation
            if attestation is None:
                continue
            window = self._window_of(attestation.zone_id)
            if window is None:
                continue
            candidate = attestation.time + window
            if candidate > now and (deadline is None or candidate < deadline):
                deadline = candidate
        return deadline

    @callback
    def async_zone_coordinators(self) -> list[UbusZoneCoordinator]:
        """Return every loaded zone's coordinator; the trackers span all zones."""
        return [zone.coordinator for zone in self._zones.values()]

    @callback
    def async_is_connected(self, mac: str) -> bool:
        """Return whether the device currently holds a fresh home claim (§8 rule 1).

        The device-removal guard uses it: a client's device can be removed only
        while the client is not currently connected (R8).
        """
        device = self._devices.get(mac)
        if device is None:
            return False
        self._merge_active(mac, device)
        return self._claim(device, mac, dt_util.utcnow()) is not None

    async def async_move_trackers_from(self, entry_id: str) -> None:
        """Move the trackers a removed entry owned to a surviving entry (§4).

        The transfer list is the departing entry's registry records: a tracker
        the user deleted is not resurrected, and one the engine never sighted
        still moves (R10). Runs in the entry-removal hook
        (``async_remove_entry``), awaited by Core before the deletion's
        registry cleanup purges the removed entry's entities — else the purge
        wins and the survivor is left with a new entity ID. When no survivor
        remains, the removed entry's trackers die with it, the normal fate of
        any entity of a deleted entry.
        """
        survivors = [
            zone
            for zone in self._zones.values()
            if zone.entry_id != entry_id and zone.controller is not None
        ]
        if not survivors:
            # No loaded survivor: reparent the records to a configured entry
            # anyway — Core's removal purge would otherwise delete the
            # trackers and their devices (IDs and user settings) while another
            # entry remains configured. The records stand up when that entry
            # loads and seeds the merge from its registry.
            fallback = next(
                (
                    candidate
                    for candidate in sorted(
                        self._hass.config_entries.async_entries(DOMAIN),
                        key=lambda entry: entry.entry_id,
                    )
                    if candidate.entry_id != entry_id
                    and candidate.source != SOURCE_IGNORE
                ),
                None,
            )
            if fallback is None:
                return
            tracker_macs = set(self._registry_macs(entry_id))
            for mac in self._entry_client_macs(entry_id):
                device = self._device(mac)
                # Engine ownership moves with a tracker the departing entry
                # owns; a device-only MAC keeps its owner (§4, Ownership).
                if mac in tracker_macs:
                    device.owner_entry_id = fallback.entry_id
                transfer_client_device(self._hass, mac, entry_id, fallback.entry_id)
            self._evaluate()
            return
        tracker_macs = set(self._registry_macs(entry_id))
        for mac in self._entry_client_macs(entry_id):
            device = self._device(mac)
            # Prefer the survivor whose zone last sighted the device; any
            # loaded survivor may stand it up.
            survivor = next(
                (
                    zone
                    for zone in survivors
                    if device.active is not None
                    and zone.entry_id == device.active.entry_id
                ),
                survivors[0],
            )
            # Engine ownership moves with a tracker the departing entry
            # owns; a device-only MAC whose tracker belongs to another entry
            # keeps its owner and its live object there (§4, Ownership).
            if mac in tracker_macs:
                device.owner_entry_id = survivor.entry_id
            # Transfer the client device to the survivor before the platform
            # add resolves it: device lookup is scoped to the creating entry,
            # so without the transfer the survivor mints a fresh device and the
            # deletion's purge takes the old one's id and user customizations
            # (§4, Ownership — the move mirrors the roam hand-off).
            transfer_client_device(self._hass, mac, entry_id, survivor.entry_id)
            # A tracker the user deleted is not resurrected (R10): its device
            # record still moves, but no entity stands up for it.
            if mac in tracker_macs and survivor.controller is not None:
                await survivor.controller.create(mac)
        self._evaluate()

    # -- the §8 rule ------------------------------------------------------------

    def _device(self, mac: str) -> _Device:
        return self._devices.setdefault(mac, _Device())

    @callback
    @callback
    def async_reevaluate(self) -> None:
        """Re-evaluate every device and publish the changed verdicts.

        Zone-bound surfaces call this when a zone changes in a way the
        verdicts cache: a non-home verdict names the device's zone with the
        zone's friendly name (§3.5), so a rename leaves the old name
        reported until the next evaluation — and with polling disabled there
        is none.
        """
        self._evaluate()

    def _evaluate(self) -> None:
        """Re-evaluate every known device; deliver the changed verdicts."""
        now = dt_util.utcnow()
        changed: list[str] = []
        for mac, device in list(self._devices.items()):
            if self._merge_active(mac, device):
                self._direct_ownership(mac, device)
            verdict = self._decide(device, mac, now, stamp=True)
            if verdict != device.verdict:
                device.verdict = verdict
                changed.append(mac)
        if changed:
            self._publish_changes(changed)
        # Eviction runs last: _publish_changes indexes _devices by MAC.
        self._evict_records()
        self._refresh_expiry()

    @callback
    def _refresh_expiry(self) -> None:
        """Re-arm every loaded zone's expiry timer.

        Attestation deadlines are engine-wide — an attestation's window
        follows its zone however the device is tracked — so an evidence
        change moves deadlines other zones armed (§8).
        """
        for zone in self._zones.values():
            zone.coordinator.async_refresh_expiry()

    @callback
    def _evict_records(self) -> None:
        """Drop the records nothing references anymore (§8, Record lifecycle).

        Dead means: no registry entry names the MAC — loaded or not, so a
        registered offline tracker keeps its evidence — no tracker subscribes
        to its verdicts, no hand-off is in flight, no loaded zone lists it,
        and its ``Seen(D)`` holds no withdrawn zone's pending veto (§9).
        Every condition a later sighting or reload restores, and the reborn
        record walks the cold-memory path a restart already walks.
        """
        ent_reg = er.async_get(self._hass)
        loaded_zone_ids = {zone.zone_id for zone in self._zones.values()}
        for mac in list(self._devices):
            if mac in self._subscribers or mac in self._pending_handoffs:
                continue
            entity_id = ent_reg.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
            if entity_id is not None:
                continue  # a registered tracker keeps its evidence, loaded or not
            if any(mac in zone.presence.clients for zone in self._zones.values()):
                continue  # listed: its owner keeps the R10 direction cheap
            if self._devices[mac].seen - loaded_zone_ids:
                continue  # a withdrawn zone's pending veto (§9)
            del self._devices[mac]

    def _merge_active(self, mac: str, device: _Device) -> bool:
        """Refresh the active sighting from the loaded zones' current presence.

        A newer sighting supersedes the old one; a superseded sighting never
        re-claims the device (§8, Most-recent-wins). The engine keeps the
        latest sighting even when its zone stops listing it — whether the
        claim stands is the listing check in the rule, so a replaced table
        (polling disabled) or a rehost drops the claim at once, while a
        pruned stamp simply ages out under its own window. Returns whether the
        active sighting changed.
        """
        latest = device.active
        for zone in self._zones.values():
            stamps = zone.presence.clients.get(mac)
            if not stamps:
                continue
            for subentry_id, stamp in stamps.items():
                if latest is not None and stamp.time <= latest.time:
                    continue
                latest = Sighting(
                    zone_id=zone.zone_id,
                    entry_id=zone.entry_id,
                    subentry_id=subentry_id,
                    router=zone.coordinator.router_addresses.get(
                        subentry_id, subentry_id
                    ),
                    time=stamp.time,
                    hostname=stamp.hostname,
                )
        if latest is device.active:
            return False
        device.active = latest
        # A strictly newer sighting *is* new information: it clears any prior
        # attestation, so `not_home` can only issue from an attestation that
        # postdates the device's last sighting (§8, A newer sighting clears an
        # older attestation). Otherwise an attestation stamped before a roaming
        # gap would outlive the sighting that superseded it and issue a stale
        # `not_home` in a zone that has since gone dark.
        device.attestation = None
        return True

    def _decide(
        self, device: _Device, mac: str, now: datetime, *, stamp: bool
    ) -> PresenceVerdict:
        """Apply the §8 rule: a fresh claim, an attestation, or unavailable."""
        # Rule 1 — home: the active sighting is fresh and its zone still lists
        # it, whatever the router's current health.
        if (claimed := self._claim(device, mac, now)) is not None:
            sighting, state = claimed
            return PresenceVerdict(
                state=state,
                available=True,
                # Core's base reports the claimed zone plus the zones that
                # enclose it; matching that keeps nested-zone automations and
                # Person membership firing (§3.5).
                in_zones=[
                    sighting.zone_id,
                    *async_get_enclosing_zones(self._hass, sighting.zone_id),
                ],
                source=sighting.router,
                hostname=self._hostname(device, mac, now),
            )

        # No fresh claim. At a poll or expiry event, stamp or refresh the
        # attestation when the scoped veto is satisfied (§8); the bootstrap
        # path (stamp=False) never stamps.
        if stamp and self._veto_satisfied(device, mac, now):
            active = device.active
            device.attestation = Attestation(
                time=now, zone_id=active.zone_id if active is not None else None
            )

        # Rule 2 — not_home: an attestation exists and is within its zone's
        # window — the default window when it carries no zone, inert for a
        # polling-disabled zone.
        if (attestation := device.attestation) is not None:
            window = self._window_of(attestation.zone_id)
            if window is None or now - attestation.time < window:
                return PresenceVerdict(
                    state=STATE_NOT_HOME,
                    available=True,
                    in_zones=[],
                    source=None,
                    hostname=self._hostname(device, mac, now),
                )

        # Rule 3 — unavailable: cannot be determined from current evidence.
        return PresenceVerdict(
            state=None,
            available=False,
            in_zones=[],
            source=None,
            hostname=self._hostname(device, mac, now),
        )

    def _claim(
        self, device: _Device, mac: str, now: datetime
    ) -> tuple[Sighting, str] | None:
        """Return the (sighting, state) a fresh, still-listed active sighting claims.

        A claim requires all three (§8, rule 1): the sighting is the active
        one, it is fresh under its own zone's window, and its zone still lists
        it — a replaced table, a rehost, or a removed router drops the claim
        even inside an inert window, because holding a stamp is not listing
        it. The router's current health is irrelevant: a fresh sighting holds
        its zone through the seer's death.
        """
        active = device.active
        if active is None:
            return None
        if (zone := self._zones.get(active.entry_id)) is None:
            return None  # withdrawn: its sightings claim nothing (§9)
        stamps = zone.presence.clients.get(mac)
        if not stamps or active.subentry_id not in stamps:
            return None  # no longer listed
        if zone.window is not None and now - active.time >= zone.window:
            return None  # aged out
        if active.zone_id == DEFAULT_ZONE:
            return active, STATE_HOME
        if (name := self._zone_name(active.zone_id)) is None:
            # The zone entity is gone: the entry fails validation and
            # withdraws; until then the device cannot be named for its zone.
            return None
        return active, name

    def _veto_satisfied(self, device: _Device, mac: str, now: datetime) -> bool:
        """Condition (b) of an attestation: every zone in scope vouches (§8).

        The scope is ``Seen(D)`` when the device has been seen since the last
        start; otherwise every loaded zone — the conservative fallback, wider
        than any ``Seen(D)``, so it can only add vetoing zones, never remove
        one. An empty scope — nothing loaded, nothing seen — vouches for no
        absence (R4). A zone vetoes when it is not complete, or when it still
        holds the device's active sighting; a zone holding only superseded
        stamps does not hold the device and carries no veto. A withdrawn zone
        in ``Seen(D)`` is not complete and keeps vetoing until it loads again
        and answers a poll (§9); the fallback scope never contains a withdrawn
        zone.
        """
        scope = device.seen or {zone.zone_id for zone in self._zones.values()}
        if not scope:
            return False
        active = device.active
        for zone_id in scope:
            if (zone := self._zone_for_id(zone_id)) is None:
                if zone_id in device.seen:
                    return False  # withdrawn: not complete, still vetoing (§9)
                continue
            if not zone.presence.complete:
                return False
            if (
                zone.presence.witness_expires_at is not None
                and now >= zone.presence.witness_expires_at
            ):
                # The witness lapsed in real time after this publish: the
                # cached flag is stale, and a lapsed witness never vouches
                # (§8, Expiry without polls).
                return False
            if (
                active is not None
                and zone.entry_id == active.entry_id
                and active.subentry_id in zone.presence.clients.get(mac, {})
            ):
                return False  # holds the active sighting: the device is there
        return True

    def _window_of(self, zone_id: str | None) -> timedelta | None:
        """The keep-home window of a zone; the default when it carries none.

        ``None`` is the inert window of a polling-disabled zone (§8): no lapse
        check against it ever elapses. A zone that is no longer loaded falls
        back to the default window.
        """
        if zone_id is None:
            return DEFAULT_WINDOW
        if (zone := self._zone_for_id(zone_id)) is not None:
            return zone.window
        return DEFAULT_WINDOW

    def _zone_for_id(self, zone_id: str) -> _Zone | None:
        for zone in self._zones.values():
            if zone.zone_id == zone_id:
                return zone
        return None

    def _zone_name(self, zone_id: str) -> str | None:
        """The zone's friendly name — the tracker's state in a non-home zone (§3.5)."""
        if (state := self._hass.states.get(zone_id)) is not None:
            return state.name
        return None

    def _hostname(self, device: _Device, mac: str, now: datetime) -> str | None:
        """The tracker's hostname attribute (§8, Attributes).

        The active sighting's hostname while it is inside the window, falling
        back to the most recent hostname known inside the window — the latest
        non-empty hostname among the stamps the loaded zones still list.
        """
        active = device.active
        if active is not None and active.hostname:
            window = self._window_of(active.zone_id)
            if window is None or now - active.time < window:
                return active.hostname
        latest_time: datetime | None = None
        latest_hostname: str | None = None
        for zone in self._zones.values():
            for stamp in zone.presence.clients.get(mac, {}).values():
                if stamp.hostname and (latest_time is None or stamp.time > latest_time):
                    latest_time = stamp.time
                    latest_hostname = stamp.hostname
        return latest_hostname

    # -- ownership and creation direction ---------------------------------------

    def _direct_ownership(self, mac: str, device: _Device) -> None:
        """Direct the owning entry to stand the entity up, and move it on a roam.

        Ownership is the engine's to move: the entry of the latest sighting
        owns the tracker (§4, Ownership). A move asks only that the reporting
        entry be loaded — an unloaded owner has no live object to release and
        its trackers went unavailable with the unload, so holding ownership
        there would let a failed entry suppress a surviving zone's verdict
        (§9) — and a cycle that changes no sighting moves nothing, so reload
        cycles restore the same ownership instead of churning the fleet.
        """
        active = device.active
        if active is None:
            return
        target_entry = active.entry_id
        if device.owner_entry_id == target_entry:
            # Re-spotting on the same entry: Core recreates a tracker the user
            # deleted when the device is next spotted (R10); the controller's
            # live set makes the direction a no-op while the entity stands.
            self._ensure_entity(target_entry, mac)
            return
        if (
            target := self._zones.get(target_entry)
        ) is None or target.controller is None:
            return  # the reporting entry is not loaded: nothing to direct (§9)
        old = device.owner_entry_id
        device.owner_entry_id = target_entry
        self._pending_handoffs.add(mac)
        self._hass.async_create_background_task(
            self._async_handoff(mac, old, target), f"{DOMAIN}_handoff_{mac}"
        )

    @callback
    def _persisted_owner(self, mac: str, exclude_entry_id: str) -> str | None:
        """Return the entry the registry says owns this MAC's tracker, if any.

        The engine's in-memory owner is cold after a restart — or for an owner
        entry that never loaded to seed its records — while the registry entry
        names the owner regardless (§4, Ownership). A tracker the user deleted
        falls back to the unique ubus owner of a device still carrying the MAC.
        """
        ent_reg = er.async_get(self._hass)
        entity_id = ent_reg.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
        if entity_id is not None:
            if (entity := ent_reg.async_get(entity_id)) is None:
                return None
            owner = entity.config_entry_id
            if owner is None or owner == exclude_entry_id:
                return None
            return owner
        # The tracker entry is gone (the user deleted it): recover the unique
        # ubus owner of a device still carrying the MAC (§4).
        owners: set[str] = set()
        for device in dr.async_get(self._hass).async_get_devices(
            connections={(dr.CONNECTION_NETWORK_MAC, mac)}
        ):
            owner = device.config_entry_id
            if owner is None or owner == exclude_entry_id:
                continue
            entry = self._hass.config_entries.async_get_entry(owner)
            if entry is None or entry.domain != DOMAIN:
                continue  # not ours to take over
            owners.add(owner)
        if len(owners) != 1:
            return None
        return owners.pop()

    async def _async_handoff(
        self, mac: str, old_entry_id: str | None, target: _Zone
    ) -> None:
        """Hand a device's tracker from the old owner to the new one (§4).

        The order is load-bearing: release the old owner's live object (Core
        rejects a create that overlaps it), re-parent the registry entry and
        transfer the client device to the new entry — reconciling a same-MAC
        device it already owns — and only then let the new owner's platform add
        stand the entity up. The registry entry goes first because moving a
        device cascade-deletes the entities owned by the old entry and linked
        to it; the device transfer must precede the platform add because
        ``EntityPlatform`` resolves the destination device before it seizes the
        registry entry, and add-first would mint a second same-MAC device the
        transfer then collides with.
        """
        try:
            if old_entry_id is None:
                # Cold memory — a restart, or an owner that never loaded to
                # seed its records: the registry still names the owner, and
                # the device must travel with the tracker instead of being
                # orphaned under the cold entry while the platform mints a
                # replacement (§4).
                old_entry_id = self._persisted_owner(mac, target.entry_id)
            if (
                old_entry_id is not None
                and (old := self._zones.get(old_entry_id)) is not None
            ):
                if old.controller is not None:
                    await old.controller.release(mac)
            transfer_client_device(self._hass, mac, old_entry_id, target.entry_id)
            if target.controller is not None:
                await target.controller.create(mac)
        finally:
            self._pending_handoffs.discard(mac)

    def _ensure_entity(self, entry_id: str, mac: str) -> None:
        """Direct the entry to create the entity for a MAC, when it is not up.

        ``create`` is idempotent behind the controller's live set; a direction
        for a MAC whose tracker is disabled is registry reuse only — no live
        object, no lifecycle (R10).
        """
        if (zone := self._zones.get(entry_id)) is None:
            return
        controller = zone.controller
        if controller is None or controller.is_up(mac):
            return
        self._hass.async_create_background_task(
            controller.create(mac), f"{DOMAIN}_create_{mac}"
        )

    # -- publishing changed verdicts ---------------------------------------------

    @callback
    def _publish_changes(self, changed: list[str]) -> None:
        """Deliver the changed verdicts to their trackers, then fire the signal."""
        for mac in changed:
            if (verdict := self._devices[mac].verdict) is None:
                continue
            for on_verdict in list(self._subscribers.get(mac, ())):
                on_verdict(verdict)
        self._hass.bus.async_fire(SIGNAL_CLIENTS_UPDATED, {"clients_updated": changed})
