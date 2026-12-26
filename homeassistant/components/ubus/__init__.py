"""The OpenWrt (ubus) integration.

Wiring (DESIGN.md §4): the presence engine and poll queue live in
``hass.data[DOMAIN]`` and outlive every config entry; each zone entry gets a
data coordinator that publishes its zone's presence to the engine, the
device-tracker platform, a first refresh (or, with polling disabled, a
follow-up), and an update listener. The legacy-entry migration (§11) turns
every flat single-router entry (CEV 1 or CEV 2) into a zone entry (CEV 3),
refusing — with a repair — the entries whose zone or router binding cannot be
decided.
"""

from collections.abc import Mapping
from datetime import datetime
import logging
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from homeassistant.components.device_tracker.const import (
    CONF_ASSOCIATED_ZONE,
    DOMAIN as DEVICE_TRACKER_DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_HOST, EVENT_STATE_CHANGED, Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.typing import ConfigType

from .const import (
    CEV_3,
    CONF_DHCP_SOFTWARE,
    CONF_ZONE,
    DATA_KEY,
    DEFAULT_ZONE,
    DOMAIN,
    ISSUE_MIGRATION_CONFLICT,
    ISSUE_MIGRATION_CONFLICT_IDENTICAL,
    ISSUE_MIGRATION_ZONE,
    ISSUE_ZONE_CONTESTED,
    ISSUE_ZONE_MISSING,
    ISSUE_ZONE_UNSET,
    LEGACY_VERSIONS,
    SUBENTRY_TYPE_ROUTER,
)
from .coordinator import (
    UbusConfigEntry,
    UbusZoneCoordinator,
    normalize_router_address,
    read_window,
    router_config_of,
)
from .engine import PresenceEngine, transfer_client_device

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.DEVICE_TRACKER]

CONFIG_SCHEMA = cv.platform_only_config_schema(DOMAIN)


@callback
def _is_zone_entity_event(data: EventStateChangedData) -> bool:
    """Return whether a state-changed event concerns a zone entity."""
    return data["entity_id"].split(".", 1)[0] == "zone"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration: bootstrap the engine, then dedupe (§11).

    The dedupe pass runs before any entry is set up, so identical legacy
    duplicates are removed globally and the migration's fail-and-repair only
    ever meets entries that differ.
    """
    if DATA_KEY not in hass.data:
        hass.data[DATA_KEY] = PresenceEngine(hass)

        @callback
        def _async_zone_entity_changed(event: Event[EventStateChangedData]) -> None:
            """Re-evaluate every verdict when any zone entity changes (§3.5).

            The verdicts cache the zones enclosing each sighting, and with
            polling disabled only the zone listeners re-evaluate: an
            enclosing zone's edit reaches the verdicts only through here.
            The bound zone's removal re-check and reload stay per-entry
            (§3.1).
            """
            hass.data[DATA_KEY].async_reevaluate()

        hass.bus.async_listen(
            EVENT_STATE_CHANGED,
            _async_zone_entity_changed,
            event_filter=_is_zone_entity_event,
        )
    await _async_dedupe_identical_entries(hass)
    return True


async def _async_dedupe_identical_entries(hass: HomeAssistant) -> None:
    """Remove identical legacy (CEV 1 or CEV 2) duplicates before migration (§11).

    Two entries pointing at the same router with identical configuration: the
    duplicate is removed (logged at INFO, no repair), and the router keeps
    being tracked through the survivor. Identical router settings do not imply
    identical registry contents — entity and device ownership is split by who
    created what first, and an offline client may be owned only by the
    duplicate — so the duplicate's registry records are transferred to the
    survivor first, or its removal purges them and Person and automation links
    dangle until the client is rediscovered. The transfer is registry-driven
    (re-parent by ``config_entry_id``), not sighting-driven: dedupe runs before
    any entry loads, so the engine's ``Seen(D)`` is still empty. The survivor is
    the lowest-ID enabled entry when there is one, else the lowest ID. Entries
    that differ are left in place — the migration handler refuses them with a
    duplicate-conflict repair. A removal that fails leaves the entry whole (the
    handler's refusal provides the visibility) and the pass continues with the
    remaining entries.
    """
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.version in LEGACY_VERSIONS
    ]
    groups: list[list[UbusConfigEntry]] = []
    for entry in entries:
        for group in groups:
            if group[0].data == entry.data:
                group.append(entry)
                break
        else:
            groups.append([entry])
    for group in groups:
        if len(group) < 2:
            continue
        group.sort(key=lambda entry: entry.entry_id)
        enabled = [entry for entry in group if entry.disabled_by is None]
        survivor = (enabled or group)[0]
        for duplicate in group:
            if duplicate is survivor:
                continue
            _LOGGER.info(
                "Removing duplicate OpenWrt (ubus) config entry %s, identical to %s",
                duplicate.title,
                survivor.title,
            )
            try:
                transfer_registry_records(hass, duplicate.entry_id, survivor.entry_id)
                await hass.config_entries.async_remove(duplicate.entry_id)
            except Exception:
                _LOGGER.exception(
                    "Error removing duplicate OpenWrt (ubus) config entry %s",
                    duplicate.title,
                )


def transfer_registry_records(
    hass: HomeAssistant, from_entry_id: str, to_entry_id: str
) -> None:
    """Re-parent an entry's registry trackers and their devices to a survivor.

    Registry-driven (re-parent by ``config_entry_id``), not sighting-driven:
    dedupe runs before any entry loads, so the engine's ``Seen(D)`` is empty
    and a sighting-driven move would be a no-op (§11). Each tracker's device
    moves to the survivor, reconciling a same-MAC device it already owns.
    The survivor's engine adopts the records when it has already bootstrapped;
    before any entry loads the adoption is a no-op and that entry's bootstrap
    seeds the records.
    """
    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, from_entry_id):
        if entity.platform == DOMAIN and entity.unique_id is not None:
            transfer_client_device(hass, entity.unique_id, from_entry_id, to_entry_id)
    # The repair transfers run after the survivor has bootstrapped, so the
    # re-parented records also need the engine — the adoption re-runs the
    # bootstrap's registry seeding for it and is a no-op before any entry
    # loads (the dedupe pass runs there).
    hass.data[DATA_KEY].async_adopt_registry(to_entry_id)


# ---------------------------------------------------------------------------
# Shared lookups — generic across schema versions (config_flow/repairs import
# these from the package; __init__ imports neither, so there is no cycle).
# ---------------------------------------------------------------------------


@callback
def async_entry_for_zone(
    hass: HomeAssistant,
    zone_id: str,
    *,
    exclude_entry_id: str | None = None,
    loaded_only: bool = False,
) -> UbusConfigEntry | None:
    """Return the entry binding the zone, if any (any schema version)."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == exclude_entry_id:
            continue
        if entry.data.get(CONF_ZONE) != zone_id:
            continue
        if loaded_only and entry.state is not ConfigEntryState.LOADED:
            continue
        return entry
    return None


@callback
def async_entry_for_router_address(
    hass: HomeAssistant,
    address: str,
    *,
    exclude_entry_id: str | None = None,
) -> UbusConfigEntry | None:
    """Return the entry that should hold the router address, if any.

    A legacy entry (CEV 1 or CEV 2) carries the address in its data, a zone
    entry (CEV 3) in a router subentry. A migrated owner outranks any pending
    entry, an enabled entry outranks a disabled one, and the lowest ID breaks
    ties — the migration's duplicate rule and the repair flows' survivor
    choice stay deterministic regardless of the entry iteration order.
    """
    candidates = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id != exclude_entry_id
        and _entry_configures_address(entry, address)
    ]
    if not candidates:
        return None
    # Migrated owner first, then enabled, then lowest ID.
    return min(
        candidates,
        key=lambda entry: (
            entry.version in LEGACY_VERSIONS,
            entry.disabled_by is not None,
            entry.entry_id,
        ),
    )


def _entry_configures_address(entry: UbusConfigEntry, address: str) -> bool:
    """Return whether an entry configures the router address (any version).

    Both sides compare in canonical form (§3.1), so an address stored in a
    non-canonical form still matches the same router entered canonically.
    """
    canonical = normalize_router_address(address)
    stored = entry.data.get(CONF_HOST)
    if stored is not None and normalize_router_address(stored) == canonical:
        return True
    return any(
        subentry.subentry_type == SUBENTRY_TYPE_ROUTER
        and (host := subentry.data.get(CONF_HOST)) is not None
        and normalize_router_address(host) == canonical
        for subentry in entry.subentries.values()
    )


# A YAML zone reload removes and re-adds the zone entity within a blink; the
# zone-removal re-check waits this long before reloading for a removal (§3.1).
_ZONE_RECHECK_SECONDS = 5.0


# ---------------------------------------------------------------------------
# Legacy-entry migration (§11)
# ---------------------------------------------------------------------------


async def async_migrate_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Migrate a legacy (CEV 1 or CEV 2) single-router entry to CEV 3.

    Returns None on success. Refusing raises ConfigEntryError — with a repair
    raised alongside it — which lands the entry in MIGRATION_ERROR with its
    data untouched at its legacy version, until the user resolves the repair.
    """
    if entry.version not in LEGACY_VERSIONS:
        return

    host: str = entry.data[CONF_HOST]

    # (1) The zone-assignment repair's picker already wrote a zone decision into
    # the data: validate it is not held by another entry, then complete.
    if (zone_id := entry.data.get(CONF_ZONE)) is not None:
        if (
            async_entry_for_zone(hass, zone_id, exclude_entry_id=entry.entry_id)
            is not None
        ):
            _raise_migration_zone_issue(hass, entry)
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="migration_refused"
            )
        # The address rule guards every completion path: a recorded zone
        # decision does not entitle this entry to a router another entry wins
        # by the duplicate rule, so two entries never report one router from
        # different zones.
        other = async_entry_for_router_address(
            hass, host, exclude_entry_id=entry.entry_id
        )
        if other is not None and (
            other.version not in LEGACY_VERSIONS
            or (other.disabled_by is None and other.entry_id < entry.entry_id)
        ):
            _raise_migration_conflict_issue(hass, entry, other)
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="migration_refused"
            )
        _complete_migration(hass, entry, zone_id)
        return

    # (2) Another entry configures the same router address. An address lives in
    # exactly one entry installation-wide: an already-migrated owner is honored
    # regardless of ID; among pending legacy entries the lowest-ID enabled one
    # migrates — a disabled pending entry cannot block an enabled one — and a
    # later duplicate refuses here.
    other = async_entry_for_router_address(hass, host, exclude_entry_id=entry.entry_id)
    if other is not None and (
        other.version not in LEGACY_VERSIONS
        or (other.disabled_by is None and other.entry_id < entry.entry_id)
    ):
        _raise_migration_conflict_issue(hass, entry, other)
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="migration_refused"
        )

    # (3) Only the lowest-ID enabled entry — migrated or pending — takes a
    # zone; everyone else refuses and resolves the decision through the
    # repair. A migrated entry holds the slot permanently, so a later entry
    # never auto-takes a zone by fall-through (§11).
    if not _is_first_entry(hass, entry):
        _raise_migration_zone_issue(hass, entry)
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="migration_refused"
        )

    # (4) The first entry keeps zone.home — unless its existing trackers'
    # associated_zone options already name a single existing zone, in which
    # case it takes that zone instead (§11), so a router the user tied to
    # another zone does not silently become home. Mixed or conflicting
    # assignments — or one naming a zone that no longer exists — and a zone
    # another entry already holds, leave the decision to the repair.
    zone_id = _infer_zone_from_trackers(hass, entry)
    if zone_id is None or (
        async_entry_for_zone(hass, zone_id, exclude_entry_id=entry.entry_id) is not None
    ):
        _raise_migration_zone_issue(hass, entry)
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="migration_refused"
        )

    # (5) Take the decided zone.
    _complete_migration(hass, entry, zone_id)


def _is_first_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> bool:
    """Return whether the entry is the lowest-ID enabled entry, any version.

    The first-entry slot is held permanently: a migrated entry keeps it, so
    a later entry never auto-takes a zone by fall-through — later entries
    resolve their zone through the repair (§11). Entries stuck in
    MIGRATION_ERROR count as enabled (they are not disabled), so a refused
    first entry keeps its place until the user resolves its repair; a
    disabled entry is dormant and holds no place.
    """
    return entry.entry_id == min(
        other.entry_id
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.disabled_by is None
    )


def _infer_zone_from_trackers(
    hass: HomeAssistant, entry: UbusConfigEntry
) -> str | None:
    """Infer the entry's zone from its trackers' associated_zone (§11).

    The first enabled entry keeps zone.home unless its existing trackers'
    ``associated_zone`` options already name a single existing zone, in which
    case it takes that zone instead, so a router the user tied to another zone
    does not silently become home. Returns ``None`` when the assignments are
    mixed or name a zone that no longer exists — the zone decision is then left
    to the repair, as for subsequent entries.
    """
    entity_registry = er.async_get(hass)
    zones: set[str] = set()
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        scanner_options: dict[str, Any] = entity.options.get(DEVICE_TRACKER_DOMAIN, {})
        zones.add(scanner_options.get(CONF_ASSOCIATED_ZONE) or DEFAULT_ZONE)
    if not zones:
        return DEFAULT_ZONE
    if len(zones) > 1:
        return None
    zone_id = zones.pop()
    return zone_id if hass.states.get(zone_id) is not None else None


def _complete_migration(
    hass: HomeAssistant, entry: UbusConfigEntry, zone_id: str
) -> None:
    """Convert the legacy router into a subentry and stamp the entry CEV 3 (§11).

    The entry keeps its title; its router becomes its only subentry and the
    entry data becomes its zone binding. The legacy ``dhcp_software`` key is
    dropped with it: names now come from the router's leases whatever the
    DHCP software is, auto-detected at read time.
    """
    router_data = {
        key: value
        for key, value in entry.data.items()
        if key not in (CONF_ZONE, CONF_DHCP_SOFTWARE)
    }
    host: str = normalize_router_address(router_data[CONF_HOST])
    router_data = {**router_data, CONF_HOST: host}
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(router_data),
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title=host,
            unique_id=host,
        ),
    )
    # Minor 1 matches UbusConfigFlow's MINOR_VERSION — a mismatched version
    # pair re-runs the migration on every setup.
    hass.config_entries.async_update_entry(
        entry, data={CONF_ZONE: zone_id}, version=CEV_3, minor_version=1
    )


def _raise_migration_zone_issue(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Raise the zone-decision repair for an entry that refused to migrate."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_MIGRATION_ZONE}_{entry.entry_id}",
        config_entry_id=entry.entry_id,
        data={"entry_id": entry.entry_id, "kind": "zone"},
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_MIGRATION_ZONE,
        translation_placeholders={
            "entry": entry.title,
            "router": entry.data[CONF_HOST],
        },
    )


def _raise_migration_conflict_issue(
    hass: HomeAssistant, entry: UbusConfigEntry, other: UbusConfigEntry
) -> None:
    """Raise the duplicate-conflict repair for an entry sharing a router address."""
    host: str = entry.data[CONF_HOST]
    other_config = router_config_of(other, host)
    if TYPE_CHECKING:
        # The address rule found `other` by the same canonical matching
        # router_config_of compares with — the lookup cannot miss it.
        assert other_config is not None
    differences = _router_config_differences(entry.data, other_config)
    translation_key = (
        ISSUE_MIGRATION_CONFLICT_IDENTICAL
        if differences is None
        else ISSUE_MIGRATION_CONFLICT
    )
    placeholders: dict[str, str] = {
        "entry": entry.title,
        "router": host,
        "other_entry": other.title,
    }
    if differences is not None:
        # Only the differ variant names the differing keys; the identical
        # variant carries no differences placeholder at all.
        placeholders["differences"] = differences
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_MIGRATION_CONFLICT}_{entry.entry_id}",
        config_entry_id=entry.entry_id,
        data={
            "entry_id": entry.entry_id,
            "kind": "duplicate",
            "other_entry_id": other.entry_id,
        },
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=translation_key,
        translation_placeholders=placeholders,
    )


def _router_config_differences(
    entry_data: Mapping[str, Any], other_data: Mapping[str, Any]
) -> str | None:
    """Name the keys whose values differ between two router configs, if any.

    Records key names only — never a value, and never a secret such as the
    password (§11). ``None`` means the configurations are identical: the
    caller carries it as the conflict repair's identical variant, which
    names no differences placeholder at all.
    """
    differing = sorted(
        key
        for key in entry_data.keys() | other_data.keys()
        if entry_data.get(key) != other_data.get(key)
    )
    if not differing:
        return None
    return ", ".join(differing)


# ---------------------------------------------------------------------------
# Entry setup / unload / removal
# ---------------------------------------------------------------------------


async def _async_update_listener(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Route an entry update to the coordinator's live surfaces (§4, wiring).

    Subentry changes get an immediate follow-up round; option changes are
    applied live (window); a data-only change is a no-op here — the reload
    Core schedules handles it.
    """
    coordinator: UbusZoneCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return
    if coordinator.subentries_changed(entry):
        coordinator.async_schedule_follow_up()
    if (window := read_window(entry)) != coordinator.window:
        coordinator.async_set_window(window)


async def async_setup_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Set up a ubus zone entry."""
    # Load-time zone validation (§3.1): an entry with no zone, a zone entity
    # that no longer exists, or a zone another loaded entry already holds fails
    # to load with SETUP_ERROR. The repair raised alongside stays visible until
    # the defect is healed; a clean load deletes it.
    zone_id: str | None = entry.data.get(CONF_ZONE)
    if zone_id is None or hass.states.get(zone_id) is None:
        if zone_id is None:
            issue_key = ISSUE_ZONE_UNSET
            error_key = "setup_zone_unset"
            placeholders: dict[str, str] = {}
        else:
            issue_key = ISSUE_ZONE_MISSING
            error_key = "setup_zone_missing"
            placeholders = {"zone": zone_id}
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{issue_key}_{entry.entry_id}",
            config_entry_id=entry.entry_id,
            data={"entry_id": entry.entry_id},
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=issue_key,
            translation_placeholders=placeholders,
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key=error_key,
            translation_placeholders=placeholders,
        )
    holder = async_entry_for_zone(
        hass, zone_id, exclude_entry_id=entry.entry_id, loaded_only=True
    )
    if holder is None:
        # Core sets entries up concurrently: a peer can have registered its
        # zone with the engine — mid-setup, not yet loaded — by the time this
        # check runs, and the loaded-only lookup misses it. Two zones bound to
        # one zone id would attest conflicting presence, so the engine's
        # registrations contest too, before setup yields (§3.1).
        peer = hass.data[DATA_KEY].async_zone_holder(
            zone_id, exclude_entry_id=entry.entry_id
        )
        if peer is not None:
            holder = peer.config_entry
    if holder is not None:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_ZONE_CONTESTED}_{entry.entry_id}",
            config_entry_id=entry.entry_id,
            data={"entry_id": entry.entry_id, "zone": zone_id},
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_ZONE_CONTESTED,
            translation_placeholders={"zone": zone_id, "other_entry": holder.title},
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="setup_zone_contested",
            translation_placeholders={"zone": zone_id, "other_entry": holder.title},
        )

    coordinator = UbusZoneCoordinator(hass, entry)
    entry.runtime_data = coordinator

    if coordinator.polling:
        await coordinator.async_config_entry_first_refresh()
    else:
        # Polling disabled: no interval tick; the follow-up runs the first round
        # and chases any change a poll's skip missed (§8).
        coordinator.async_schedule_follow_up()

    # The platform registers the entry's controller with the engine; the first
    # publication is empty (polls settle later), so creation still precedes it.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Route subentry changes to an immediate follow-up round and option changes
    # to a live window update (§4, wiring).
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    # The bound zone entity's removal re-checks before reloading, whose
    # validation fails and raises the zone-missing repair (§3.1). zone.home
    # always exists, so only a non-home binding can be deleted out from under
    # an entry; the reconcile's zone-existence check stays as a backstop.
    @callback
    def _async_recheck_zone_removed(now: datetime) -> None:
        """Reload only when the zone is still gone at the re-check."""
        if hass.states.get(zone_id) is None:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    @callback
    def _async_zone_changed(event: Event[EventStateChangedData]) -> None:
        """Re-check a zone removal; refresh verdicts on a zone change (§3.1, §3.5).

        A YAML zone reload removes and re-adds the zone entity within a
        blink; reloading into that gap fails validation with the zone
        missing and strands a healthy entry in SETUP_ERROR. The verdicts
        cache the bound zone's properties — a non-home zone's friendly name
        as the state, the zones enclosing it in `in_zones` — so a rename,
        a geometry edit, or a re-addition after deletion re-evaluates them:
        with polling disabled only the zone listeners re-evaluate on their
        own. The state machine fires only on a real value or attribute
        change, and
        re-evaluation publishes only changed verdicts, so a change the
        verdicts do not carry is a no-op.
        """
        new_state = event.data["new_state"]
        if new_state is None:
            entry.async_on_unload(
                async_call_later(
                    hass, _ZONE_RECHECK_SECONDS, _async_recheck_zone_removed
                )
            )
        else:
            hass.data[DATA_KEY].async_reevaluate()

    entry.async_on_unload(
        async_track_state_change_event(hass, [zone_id], _async_zone_changed)
    )

    # A clean load resolves the entry's zone-binding and migration repairs (§9).
    for issue_key in (
        ISSUE_ZONE_MISSING,
        ISSUE_ZONE_CONTESTED,
        ISSUE_ZONE_UNSET,
        ISSUE_MIGRATION_ZONE,
        ISSUE_MIGRATION_CONFLICT,
    ):
        ir.async_delete_issue(hass, DOMAIN, f"{issue_key}_{entry.entry_id}")


async def async_unload_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Unload a config entry.

    The platform unload removes the entry's live trackers; the coordinator's
    shutdown (registered on the entry by the data coordinator) then withdraws
    the zone from the engine, and the entry's update listener and zone tracker
    unsubscribe with it.
    """
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Move the trackers a removed entry owned before its registries are purged.

    Core runs this hook before the deletion's registry cleanup; awaiting the
    survivor's registry seizure here keeps the entity IDs (§4). When no survivor
    remains, the removed entry's trackers die with it. The removed entry's zone
    is then retired from every device's ``Seen(D)`` permanently (§9): the entry
    is gone for good, so its zone can never load again and must not keep
    vetoing those devices' absence until a restart.
    """
    engine: PresenceEngine | None = hass.data.get(DATA_KEY)
    if engine is None:
        return
    await engine.async_move_trackers_from(entry.entry_id)
    engine.async_forget_entry(entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: UbusConfigEntry,
    device_entry: AnyDeviceEntry,
) -> bool:
    """Allow removing a client device only while it is not currently connected.

    The guard consults the engine's live verdict, so a device that is currently
    claimed by any loaded zone cannot be removed even when the entry asking is
    not the one that sees it (§9, R8).
    """
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    engine: PresenceEngine | None = hass.data.get(DATA_KEY)
    if engine is None:
        return True
    return not any(
        engine.async_is_connected(dr.format_mac(mac))
        for connection_type, mac in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    )
