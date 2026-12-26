"""Per-zone data coordinator for the OpenWrt (ubus) integration.

One coordinator per zone config entry (DESIGN.md §4). It owns the zone's
routers (one ``_RouterState`` per router subentry), computes the zone's
``ClientPresence`` from their retained client views, and publishes it to the
global presence engine at every answer and every reconcile. It runs a *round*
(reconcile + submit every router to the shared poll queue) on the 30-second
interval, on a manual refresh, and on a follow-up after a subentry change.

The data model lives here (DESIGN.md §14): ``ClientStamp``, ``ClientView`` and
``ClientPresence`` are produced by the coordinator and consumed by the engine.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
from ipaddress import ip_address
import json
import logging
from typing import TYPE_CHECKING, Any, override

from aioubus import (
    CapabilityReason,
    PresenceSource,
    UbusAuthenticationError,
    UbusClient,
    UbusError,
    UbusPermissionError,
)
from yarl import URL

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONSIDER_HOME,
    CONF_ZONE,
    DATA_KEY,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    ISSUE_INVALID_AUTH,
    ISSUE_ROUTER_NO_INTERFACES,
    ISSUE_ROUTER_UNREACHABLE,
    MIN_CONSIDER_HOME,
    POLL_INTERVAL,
    ROUTER_UNREACHABLE_THRESHOLD,
    SUBENTRY_TYPE_ROUTER,
)
from .poll_queue import STALE_OUTCOME, PollQueue

if TYPE_CHECKING:
    from .engine import PresenceEngine

_LOGGER = logging.getLogger(__name__)

# Per-request timeout for the aioubus client (DESIGN.md §4, `_UbusHost`).
REQUEST_TIMEOUT = 30.0


class UbusNoInterfacesError(UbusError):
    """The router answered ubus but reports no enabled Wi-Fi access point (§4).

    A state distinct from an unreachable router: it is reachable, it simply
    has no radio to read, so its repair is worded for that (§4, `_UbusHost`).
    """


type UbusConfigEntry = ConfigEntry["UbusZoneCoordinator"]


def async_create_client(hass: HomeAssistant, data: Mapping[str, Any]) -> UbusClient:
    """Create a ubus client for the configured router.

    The host may carry a port or a bracketed IPv6 address. Raises ValueError
    if it is not a valid host.
    """
    host: str = data[CONF_HOST]
    port: int | None = None
    try:
        ip_address(host)
    except ValueError:
        url = URL(f"http://{host}")
        host, port = url.host or host, url.explicit_port
    use_ssl: bool = data.get(CONF_SSL, DEFAULT_SSL)
    return UbusClient(
        host,
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        scheme="https" if use_ssl else "http",
        port=port,
        session=async_get_clientsession(hass),
        verify_ssl=data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
        timeout=REQUEST_TIMEOUT,
    )


def read_window(entry: UbusConfigEntry) -> timedelta:
    """Return the entry's keep-home window, at or above the floor (§4)."""
    seconds = entry.options.get(CONF_CONSIDER_HOME, DEFAULT_CONSIDER_HOME)
    return timedelta(seconds=max(int(seconds), MIN_CONSIDER_HOME))


def _signature(data: Mapping[str, Any], title: str, unique_id: str | None) -> str:
    """Fingerprint a router subentry's data, title and unique ID (§4, `_UbusHost`).

    A result that arrives after the subentry was reconfigured carries the old
    fingerprint and is recognized and discarded by the coordinator's callback.

    The data is copied to a plain dict: a subentry's live data is a
    ``MappingProxyType``, which JSON serializes through ``default=str`` — a
    different fingerprint from the dict a host fingerprints its own copy
    with, which would make every comparison mismatch.
    """
    payload = json.dumps(
        {"data": dict(data), "title": title, "unique_id": unique_id},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _keep_alive_listener() -> None:
    """No-op listener that keeps the coordinator's interval armed (§4).

    Core's ``DataUpdateCoordinator`` schedules and re-arms its interval only
    while it has at least one listener, and the zone model has no
    ``CoordinatorEntity`` to register one. Entity state still flows only
    through the engine's scoped signal, never through this listener.
    """


# ---------------------------------------------------------------------------
# The data model — stamps, views, presence (DESIGN.md §4)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClientStamp:
    """One router's most recent sighting of one MAC: the time and hostname."""

    time: datetime
    hostname: str | None


@dataclass(slots=True)
class ClientView:
    """One router's whole table (MAC → stamp), with merge and prune operations."""

    stamps: dict[str, ClientStamp]

    def merge(self, fresh: Mapping[str, ClientStamp]) -> None:
        """Merge a fresh read in; per MAC the later sighting wins."""
        for mac, stamp in fresh.items():
            existing = self.stamps.get(mac)
            if existing is None or stamp.time > existing.time:
                self.stamps[mac] = stamp

    def replace(self, fresh: Mapping[str, ClientStamp]) -> None:
        """Replace the whole table (polling disabled: the latest answer is truth)."""
        self.stamps = dict(fresh)

    def prune(self, window: timedelta, now: datetime) -> None:
        """Drop sightings whose age has reached the keep-home window.

        Age >= window is stale: freshness and witnesshood are strict, so a
        stamp and the witness its read produced leave the table at the same
        instant (§4, `_RouterState`).
        """
        cutoff = now - window
        for mac in [m for m, s in self.stamps.items() if s.time <= cutoff]:
            del self.stamps[mac]


@dataclass(frozen=True, slots=True)
class ClientPresence:
    """One zone's published map: MAC → subentry id → stamp, plus `complete`.

    Every router's fresh view is merged over its retained sightings. A router
    that never polled contributes nothing; a router whose last poll failed still
    contributes its frozen table, because the engine needs a dead router's last
    sighting to know where the device was. `complete` is true when every
    configured router in the zone has answered a poll within the window — the
    zone can vouch for absence. A zone with zero routers satisfies this
    vacuously.
    """

    clients: Mapping[str, Mapping[str, ClientStamp]]
    complete: bool
    # When the zone's completeness lapses — the earliest router witness's
    # horizon, its read's window-capped ``last_success + window`` — or None
    # when the window is inert (polling disabled) or no router has answered.
    # An evaluation reads this to re-check liveness live against the current
    # clock: `complete` is only as fresh as its publish (§8).
    witness_expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PollOutcome:
    """What one router's poll read: its stamps, the read-window start, signature.

    ``read_at`` anchors the router's witness clock (§4, ``_RouterState``): the
    moment the poll began reading the client tables, not the moment it
    completed, so a witness never outlives the stamps its own read produced.
    """

    signature: str
    clients: Mapping[str, ClientStamp]
    read_at: datetime


def normalize_router_address(address: str) -> str:
    """Return a router address in canonical form (§3.1).

    ``fd00::1``, ``[fd00::1]`` and ``[fd00:0:0:0:0:0:0:1]`` are one router:
    IPs take their canonical form, hostnames are lowercased, and a port
    survives canonicalization — an IPv6 literal keeps its brackets so the
    address stays unambiguous next to the port. Uniqueness checks and queue
    keys compare canonical to canonical, so an address entered two ways is
    one router.
    """
    address = address.strip()
    try:
        return str(ip_address(address))
    except ValueError:
        pass
    # The host[:port] form, split the way the client splits it (§4,
    # async_create_client); a malformed address stays lowercased as-is.
    try:
        url = URL(f"http://{address}")
    except ValueError:
        return address.lower()
    host = url.host or address
    try:
        canonical = str(ip_address(host))
    except ValueError:
        canonical = host.lower()
    if url.explicit_port is not None:
        if ":" in canonical:
            canonical = f"[{canonical}]"
        return f"{canonical}:{url.explicit_port}"
    return canonical


def router_config_of(entry: UbusConfigEntry, host: str) -> Mapping[str, Any] | None:
    """Return the router config an entry holds for an address, any version.

    The migration and the conflict repair share this lookup. Both sides
    compare in canonical form (§3.1), so a stored ``[fd00::1]`` matches the
    same router entered as ``fd00::1``.
    """
    canonical = normalize_router_address(host)
    stored = entry.data.get(CONF_HOST)
    if stored is not None and normalize_router_address(stored) == canonical:
        return entry.data
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_ROUTER:
            continue
        stored = subentry.data.get(CONF_HOST)
        if stored is not None and normalize_router_address(stored) == canonical:
            return subentry.data
    return None


# ---------------------------------------------------------------------------
# Per-router bookkeeping (DESIGN.md §4)
# ---------------------------------------------------------------------------


class _UbusHost:
    """The presence state of one router address, plus `poll()`."""

    def __init__(self, hass: HomeAssistant, subentry: ConfigSubentry) -> None:
        """Initialize the host from a router subentry."""
        self._data: Mapping[str, Any] = dict(subentry.data)
        self.signature = _signature(self._data, subentry.title, subentry.unique_id)
        self.address: str = normalize_router_address(self._data[CONF_HOST])
        self.client = async_create_client(hass, self._data)
        self._names: dict[str, str] = {}

    async def poll(self) -> PollOutcome:
        """Read the router's Wi-Fi presence; stamp every client it lists.

        One ``get_presence`` read aggregates the association tables and the
        lease stores and carries each client's hostname with it (§1, §4).
        Names are retained across polls: a lease can expire while its client
        stays connected, and a lapsed lease must not blank the name.
        """
        # Read-window start: anchors this poll's witness clock (§4). Every
        # stamp it produces is read at or after this moment, so the witness
        # never outlives the stamps its own read produced.
        read_at = dt_util.utcnow()
        presence = await self.client.get_presence(sources={PresenceSource.WIFI})
        status = presence.status.sources[PresenceSource.WIFI]
        if not status.usable:
            # The router answered but its Wi-Fi state cannot be read, so the
            # zone must not vouch for absence on it (§8). Each unusable state
            # is worded for its own repair: no radio, a refused account, or
            # a failed read.
            if status.reason is CapabilityReason.NOT_APPLICABLE:
                raise UbusNoInterfacesError(
                    "the router reports no enabled Wi-Fi access point"
                )
            if status.reason is CapabilityReason.ACL_DENIED:
                raise UbusPermissionError(
                    "the session may not read the router's Wi-Fi clients"
                )
            raise UbusError(
                f"the router reports an unreadable Wi-Fi state: {status.reason}"
            )
        self._names.update(
            (mac, client.hostname)
            for mac, client in presence.clients.items()
            if client.hostname
        )
        clients = {
            mac: ClientStamp(
                time=read_at,
                hostname=client.hostname or self._names.get(mac),
            )
            for mac, client in presence.clients.items()
        }
        return PollOutcome(signature=self.signature, clients=clients, read_at=read_at)

    async def async_close(self) -> None:
        """Close the underlying session."""
        await self.client.close()


@dataclass(slots=True)
class _RouterState:
    """The coordinator's record for one router subentry."""

    host: _UbusHost
    # When the entry came to know this router; the unreachable repair for a
    # router that never answered is measured from here (§9, R6).
    known_since: datetime = field(default_factory=dt_util.utcnow)
    # Retained client table; None until the first poll answers, and again after
    # a rehost, because the old address's sightings are not evidence for the new.
    view: ClientView | None = None
    healthy: bool = False
    last_success: datetime | None = None
    # When the last successful read stops witnessing the zone: read_at plus
    # the window in effect at the read, re-based downward on every window
    # change. A widened window must not revive a read whose stamps already
    # aged out under the window at the read — the witness never outlives the
    # stamps it produced (§8, one window, one trust horizon).
    witness_deadline: datetime | None = None
    last_failure: datetime | None = None
    last_error_class: type[Exception] | None = None


# ---------------------------------------------------------------------------
# The zone data coordinator
# ---------------------------------------------------------------------------


class UbusZoneCoordinator(DataUpdateCoordinator[ClientPresence]):
    """Compute and publish one zone's presence to the global engine."""

    config_entry: UbusConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: UbusConfigEntry) -> None:
        """Initialize the zone coordinator."""
        self._hass = hass
        self._engine: PresenceEngine = hass.data[DATA_KEY]
        self._queue: PollQueue = self._engine.poll_queue
        self._routers: dict[str, _RouterState] = {}
        self._window = read_window(config_entry)
        # Core's system option is the only switch; flipping it reloads (§4).
        self._polling: bool = not config_entry.pref_disable_polling
        self._expiry_unsub: CALLBACK_TYPE | None = None
        self._follow_up_pending = False
        self._follow_up_unsub: CALLBACK_TYPE | None = None
        self._keep_alive_unsub: CALLBACK_TYPE | None = None
        self._shutdown = False

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} - {config_entry.title}",
            update_interval=timedelta(seconds=POLL_INTERVAL) if self._polling else None,
        )
        # Keep a no-op listener registered for as long as the entry is loaded so
        # Core keeps the 30-second interval armed (§4): with no CoordinatorEntity
        # in the zone model, the interval would otherwise die after the first
        # refresh, which arms it only while a listener exists.
        self._keep_alive_unsub = self.async_add_listener(_keep_alive_listener)
        # Register with the engine so it knows this zone's identity and window.
        self._engine.async_register_zone(self, self.zone_id, self._effective_window)

    @property
    def zone_id(self) -> str:
        """Return the zone entity id this entry is bound to."""
        return self.config_entry.data[CONF_ZONE]

    @property
    def window(self) -> timedelta:
        """Return the zone's keep-home window."""
        return self._window

    @property
    def polling(self) -> bool:
        """Return whether the entry polls its routers on the interval."""
        return self._polling

    @property
    def _effective_window(self) -> timedelta | None:
        """The window the engine judges this zone's sightings under.

        Polling disabled makes the window inert (§8): the indefinite sentinel —
        no lapse check against it ever elapses.
        """
        return self._window if self._polling else None

    @property
    def router_addresses(self) -> dict[str, str]:
        """Return the zone's router subentry ids mapped to their addresses."""
        return {sid: state.host.address for sid, state in self._routers.items()}

    @callback
    def async_set_window(self, window: timedelta) -> None:
        """Apply a new keep-home window live (options flow) and recompute."""
        self._window = window
        # Re-base every retained witness: the horizon stays capped by the
        # window in effect at the read, so an enlarged window does not revive
        # a read whose stamps already aged out under it, and a narrowed one
        # does not keep vouching past the new horizon (§8, one trust horizon).
        for state in self._routers.values():
            if state.last_success is not None and state.witness_deadline is not None:
                state.witness_deadline = min(
                    state.witness_deadline, state.last_success + window
                )
        # Publish the recomputed presence *before* the engine judges the new
        # window: the old presence's completeness and witness horizon were
        # computed under the old window, and an evaluation against them could
        # attest an absence the new window no longer supports (§8).
        self._async_publish()
        self._engine.async_set_zone_window(
            self.config_entry.entry_id, self._effective_window
        )

    # -- rounds (DESIGN.md §6) ---------------------------------------------

    @override
    async def _async_update_data(self) -> ClientPresence:
        """Run one round on the interval tick: reconcile, submit, publish."""
        self._async_reconcile()
        presence = self._async_publish()
        self._async_submit_all()
        return presence

    @callback
    def _async_reconcile(self) -> None:
        """Align the routers with the entry's subentries."""
        # Backstop for a zone removal the entry never saw (§3.1): the removal
        # listener registers only after the platform forward, so a zone deleted
        # during setup would otherwise leave the entry LOADED on a dead zone —
        # every device silent and unavailable. Schedule the reload; its
        # validation fails the entry with SETUP_ERROR and the zone-missing
        # repair, exactly as a removal the listener does see.
        if self._hass.states.get(self.zone_id) is None:
            self._hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
            return
        seen: set[str] = set()
        for subentry in self.config_entry.subentries.values():
            if subentry.subentry_type != SUBENTRY_TYPE_ROUTER:
                continue
            seen.add(subentry.subentry_id)
            state = self._routers.get(subentry.subentry_id)
            new_signature = _signature(
                subentry.data, subentry.title, subentry.unique_id
            )
            if state is None:
                self._routers[subentry.subentry_id] = _RouterState(
                    host=_UbusHost(self._hass, subentry)
                )
                continue
            if state.host.signature != new_signature:
                address_changed = state.host.address != normalize_router_address(
                    subentry.data[CONF_HOST]
                )
                old_host = state.host
                state.host = _UbusHost(self._hass, subentry)
                if address_changed:
                    # A changed address starts a fresh session and clears the
                    # retained table; the old address's sightings and last error
                    # class are not evidence for the new one, so its first failure
                    # logs again and its repair issues close with the discarded
                    # evidence. The never-answered clock restarts too: the entry
                    # comes to know the new address at this reconcile, not at the
                    # old address's discovery (R6, §9).
                    state.view = None
                    state.healthy = False
                    state.last_success = None
                    state.witness_deadline = None
                    state.last_failure = None
                    state.last_error_class = None
                    state.known_since = dt_util.utcnow()
                    self._async_close_repairs(subentry.subentry_id)
                # A same-address settings change keeps the table until the next
                # poll answers under the new settings.
                self._hass.async_create_background_task(
                    old_host.async_close(), f"{DOMAIN}_close_router"
                )
        # Drop routers whose subentry was removed; their stamps go with them and
        # their repair issues close.
        for subentry_id in list(self._routers):
            if subentry_id not in seen:
                state = self._routers.pop(subentry_id)
                self._hass.async_create_background_task(
                    state.host.async_close(), f"{DOMAIN}_close_router"
                )
                self._async_close_repairs(subentry_id)

    @callback
    def _async_submit_all(self) -> None:
        """Submit every router to the queue (one round)."""
        for subentry_id, state in self._routers.items():
            self._submit_router(subentry_id, state)

    def _submit_router(self, subentry_id: str, state: _RouterState) -> None:
        """Submit one router's poll, guarding the result against reconfigure/removal."""
        host = state.host
        expected_signature = host.signature

        def on_outcome(outcome: Any) -> None:
            self._async_apply(subentry_id, host, expected_signature, outcome)

        self._queue.submit(host.address, expected_signature, host.poll, on_outcome)

    @callback
    def _async_apply(
        self,
        subentry_id: str,
        host: _UbusHost,
        expected_signature: str,
        outcome: Any,
    ) -> None:
        """Apply a settled poll result, or discard it under a guard (§6 step 5)."""
        if self._shutdown:
            return
        state = self._routers.get(subentry_id)
        # Discard if the subentry was removed or the router replaced (rehost).
        if state is None or state.host is not host:
            return
        # The live subentry is the authority until the next reconcile adopts
        # a change: a poll can settle after the user removed or reconfigured
        # the subentry but before the deferred reconcile runs, and the cached
        # host still matches it. Obsolete sightings or failures against a
        # removed or superseded subentry are discarded, not applied (§6).
        subentry = self.config_entry.subentries.get(subentry_id)
        if subentry is None or (
            _signature(subentry.data, subentry.title, subentry.unique_id)
            != expected_signature
        ):
            return
        if outcome is STALE_OUTCOME or (
            not isinstance(outcome, Exception)
            and outcome.signature != expected_signature
        ):
            # This submit was skipped past an in-flight poll and the settle
            # answered it under the superseded settings: either with the stale
            # marker (a cross-signature skip) or with the running poll's stale
            # fingerprint (§4, PollQueue). Discard it and chase, re-submitting
            # now that the address has freed up, so live reconfiguration does
            # not wait for the next interval round — and a superseded poll's
            # failure is never applied to the new settings, which have not been
            # polled.
            self._async_chase_submit(subentry_id)
            return
        now = dt_util.utcnow()
        if isinstance(outcome, Exception):
            state.healthy = False
            state.last_failure = now
            error_class = type(outcome)
            if state.last_error_class is not error_class:
                state.last_error_class = error_class
                _LOGGER.warning(
                    "Error querying ubus at %s: %s",
                    host.address,
                    outcome,
                    # The queue settles outside its except block, so
                    # exc_info=True would find no active exception.
                    exc_info=outcome if not isinstance(outcome, UbusError) else None,
                )
            if isinstance(outcome, (UbusAuthenticationError, UbusPermissionError)):
                self._async_raise_invalid_auth(subentry_id, host.address)
            elif not self._polling:
                # A triggered poll that fails raises the repair at once: there
                # is no background retry that might heal it (§9). A router
                # that answers with no radio is worded for that state instead
                # of as unreachable (§4, _UbusHost). Authentication and
                # refused reads are excluded: the router answers — it rejects
                # the credentials or the account's permission to read them.
                if isinstance(outcome, UbusNoInterfacesError):
                    self._async_raise_no_interfaces(subentry_id, host.address)
                else:
                    self._async_raise_unreachable(subentry_id, host.address)
        else:
            if state.view is None:
                state.view = ClientView({})
            if self._polling:
                state.view.merge(outcome.clients)
            else:
                state.view.replace(outcome.clients)
            state.healthy = True
            # The witness clock is anchored to the read, not the completion
            # (§4, `_RouterState`): a witness never outlives the stamps its
            # own read produced, so the zone cannot attest an absence in a
            # gap where its newest observation still showed the device present.
            state.last_success = outcome.read_at
            state.witness_deadline = outcome.read_at + self._window
            state.last_error_class = None
            self._async_close_repairs(subentry_id)
        self._async_publish()

    @callback
    def _async_chase_submit(self, subentry_id: str) -> None:
        """Re-submit a router whose skipped submit a stale result answered (§4).

        Deferred one loop iteration so the queue's drain spends the freed slot
        on the FIFO head first; the address has freed up, so the re-submit runs
        the poll under the current settings instead of waiting for the next
        interval round (DESIGN.md §4, PollQueue — the settle chase).
        """

        @callback
        def _resubmit(now: datetime) -> None:
            # Undecorated, async_call_later's job classifies as an Executor
            # job and runs on a worker thread, where the poll's task cannot
            # be created.
            if self._shutdown:
                return
            if (state := self._routers.get(subentry_id)) is not None:
                self._submit_router(subentry_id, state)

        async_call_later(self._hass, 0, _resubmit)

    # -- publication + expiry ----------------------------------------------

    @callback
    def _async_publish(self) -> ClientPresence:
        """Recompute the zone's presence and publish it to the engine."""
        now = dt_util.utcnow()
        clients: dict[str, dict[str, ClientStamp]] = {}
        for subentry_id, state in self._routers.items():
            if state.view is None:
                continue
            # Prune to the window so presence lists only fresh sightings; this
            # also stops the expiry timer re-arming on an already-aged stamp.
            # The inert window never prunes (§8, Polling disabled): the zone's
            # last table keeps holding every device it saw until the next poll
            # replaces it.
            if self._polling:
                state.view.prune(self._window, now)
            for mac, stamp in state.view.stamps.items():
                clients.setdefault(mac, {})[subentry_id] = stamp
        lapses = [
            lapse
            for state in self._routers.values()
            if (lapse := self._witness_lapse(state)) is not None
        ]
        witness_expires_at = None if not self._polling or not lapses else min(lapses)
        presence = ClientPresence(
            clients, self._compute_complete(now), witness_expires_at
        )
        self._engine.async_publish_zone(self, presence)
        self._async_arm_expiry(presence)
        self._async_check_unreachable(now)
        return presence

    def _compute_complete(self, now: datetime) -> bool:
        """Return whether every configured router is a witness.

        A witness is a router whose last successful table read is within the
        window, the clock anchored to the read and capped by the window in
        effect at it (§4, `_RouterState`).
        """
        if not self._routers:
            return True  # vacuously complete; lists no devices
        if not self._polling:
            # Inert window: a router that ever answered is a witness.
            return all(
                state.last_success is not None for state in self._routers.values()
            )
        return all(
            (lapse := self._witness_lapse(state)) is not None and now < lapse
            for state in self._routers.values()
        )

    def _witness_lapse(self, state: _RouterState) -> datetime | None:
        """Return when a router's last read stops witnessing the zone (§8).

        The read's own window caps the horizon: an enlarged consider_home
        must not revive a read whose stamps already aged out under the window
        at the read, or the witness would outlive the stamps it produced.
        """
        if state.last_success is None or state.witness_deadline is None:
            return None
        return min(state.last_success + self._window, state.witness_deadline)

    @callback
    def _async_arm_expiry(self, presence: ClientPresence) -> None:
        """Re-arm the expiry timer for the earliest pending deadline (§8).

        One timer serves three kinds of deadline. The *sighting* deadline is
        the earliest retained stamp's ``time + window`` — the next claim to
        age out, so no stamp keeps claiming its zone past its own deadline.
        The *witness* deadline is the earliest router lapse — each read's
        ``last_success + window``, capped by the window in effect at the read
        (§8) — the moment the zone's ``complete`` flag lapses; the publication
        that fires on it republishes ``complete`` false (a *completeness
        publication*) before another zone's expiry can attest absence through
        the stale flag. The *attestation* deadline is the earliest finite
        stickiness still pending — an attestation's ``time + window``,
        including a zoneless attestation's fixed default window — the moment
        a `not_home` stops being attested even where no poll and no witness
        deadline would ever fire (§8, Time constants; polling disabled). Each
        firing re-arms for the next; a deadline that has already passed is not
        re-armed — the publication that crossed it has already republished.
        """
        if self._expiry_unsub is not None:
            self._expiry_unsub()
            self._expiry_unsub = None
        now = dt_util.utcnow()
        arm_at: datetime | None = None
        if self._polling:
            if presence.clients:
                # Pruning drops age >= window, so a retained stamp's deadline
                # (time + window) is always strictly after now.
                arm_at = (
                    min(
                        stamp.time
                        for sub in presence.clients.values()
                        for stamp in sub.values()
                    )
                    + self._window
                )
            # The witness deadline is the earliest router lapse still in the
            # future: complete needs *every* router fresh, so the first to
            # lapse ends the zone's ability to vouch. Arm it only while still
            # in the future.
            lapse = min(
                (
                    value
                    for state in self._routers.values()
                    if (value := self._witness_lapse(state)) is not None
                ),
                default=None,
            )
            if lapse is not None and lapse > now and (arm_at is None or lapse < arm_at):
                arm_at = lapse
        # The attestation deadline covers what the inert window cannot: an
        # inert zone's stamps and witnesses never lapse, but its zoneless
        # attestations still do, at the fixed default window (§8).
        attestation_deadline = self._engine.async_earliest_attestation_deadline(now)
        if attestation_deadline is not None and (
            arm_at is None or attestation_deadline < arm_at
        ):
            arm_at = attestation_deadline
        if arm_at is None:
            return
        self._expiry_unsub = async_track_point_in_utc_time(
            self._hass, self._async_expiry, arm_at
        )

    @callback
    def _async_expiry(self, now: datetime) -> None:
        """A pending deadline elapsed: recompute and publish, no poll."""
        self._expiry_unsub = None
        self._async_publish()

    # -- follow-up (subentry changes) --------------------------------------

    @callback
    def subentries_changed(self, entry: UbusConfigEntry) -> bool:
        """Return whether the entry's router subentries changed since the last look.

        Compares the entry's current router subentries — ids, data, titles and
        unique ids — against the routers the coordinator knows, so the entry's
        update listener can route a subentry change to an immediate follow-up
        round (§4, wiring).
        """
        current: dict[str, str] = {}
        for subentry in entry.subentries.values():
            if subentry.subentry_type != SUBENTRY_TYPE_ROUTER:
                continue
            current[subentry.subentry_id] = _signature(
                subentry.data, subentry.title, subentry.unique_id
            )
        known = {sid: state.host.signature for sid, state in self._routers.items()}
        return current != known

    @callback
    def async_publish_reconciled(self) -> None:
        """Reconcile the subentries and republish, without polling (§11).

        A consolidation adds a router subentry to a loaded zone. The engine
        must not attest absence from the previous table while the added router
        has not answered — a never-polled router makes the zone not complete —
        so the zone republishes before the transferred trackers are adopted.
        """
        self._async_reconcile()
        self._async_publish()

    @callback
    def async_schedule_follow_up(self) -> None:
        """Run a round right away after a subentry change; coalesce into one task."""
        if self._follow_up_pending:
            return
        self._follow_up_pending = True
        # The first refresh with polling disabled, and any chase of a skipped
        # poll, both hang off this one pending task.
        self._follow_up_unsub = async_call_later(self._hass, 0, self._async_follow_up)

    @callback
    def _async_follow_up(self, now: datetime) -> None:
        """The pending follow-up: reconcile, re-poll, publish, chase skips."""
        self._follow_up_pending = False
        self._follow_up_unsub = None
        self._async_reconcile()
        self._async_publish()
        self._async_submit_all()
        self._async_chase_skips()

    @callback
    def _async_chase_skips(self) -> None:
        """Re-submit any router whose submit was skipped past an in-flight poll.

        With polling disabled there is no next round, so the skip record and its
        settle are the only recovery (DESIGN.md §8, Polling disabled). The queue
        answers a skipped submit when the in-flight poll settles; the guard in
        `_async_apply` discards a result whose signature is stale, and the
        re-submitted poll runs under the new settings.
        """
        for subentry_id, state in self._routers.items():
            if self._queue.was_skipped(state.host.address):
                self._submit_router(subentry_id, state)

    # -- repairs (R8, §9) ---------------------------------------------------

    @callback
    def _async_raise_invalid_auth(self, subentry_id: str, address: str) -> None:
        """Raise the credentials-rejected repair for a router.

        Not fixable through a flow: the fix is reconfiguring the router
        subentry's credentials, which the subentry flow already does (§9).

        A router that rejects the login answers ubus: the unreachable and
        no-interfaces repairs word it for states it is not in, so raising
        this retires both (§4, _UbusHost).
        """
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"{ISSUE_INVALID_AUTH}_{subentry_id}",
            config_entry_id=self.config_entry.entry_id,
            config_subentry_id=subentry_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_INVALID_AUTH,
            translation_placeholders={"router": address},
        )
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
        )
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
        )

    @callback
    def _async_raise_unreachable(self, subentry_id: str, address: str) -> None:
        """Raise the router-unreachable repair for a router.

        The no-interfaces repair is worded for a router that answers ubus but
        lists no radio (§4, _UbusHost); the two are mutually exclusive, so
        raising one retires the other.
        """
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}",
            config_entry_id=self.config_entry.entry_id,
            config_subentry_id=subentry_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_ROUTER_UNREACHABLE,
            translation_placeholders={"router": address},
        )
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
        )

    @callback
    def _async_raise_no_interfaces(self, subentry_id: str, address: str) -> None:
        """Raise the no-interfaces repair for a router with no radio to read.

        Worded for a reachable router that reports no enabled Wi-Fi access
        point, never as unreachability (§4, _UbusHost). A router that lists no
        radio has authenticated, so raising this retires the unreachable and
        credentials repairs: the three states never hold two at once.
        """
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}",
            config_entry_id=self.config_entry.entry_id,
            config_subentry_id=subentry_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_ROUTER_NO_INTERFACES,
            translation_placeholders={"router": address},
        )
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
        )
        ir.async_delete_issue(self._hass, DOMAIN, f"{ISSUE_INVALID_AUTH}_{subentry_id}")

    @callback
    def _async_check_unreachable(self, now: datetime) -> None:
        """Raise the unreachable repair on the ~10-minute clock (polling on).

        A separate notification clock: it never feeds completeness and never
        writes a router off (§8). A router that never answered is measured from
        when the entry came to know it. The clock runs the same for a router
        in the no-interfaces state; only the repair's wording changes (§4,
        `_UbusHost`).
        """
        if not self._polling:
            return
        for subentry_id, state in self._routers.items():
            reference = state.last_success or state.known_since
            if now - reference > ROUTER_UNREACHABLE_THRESHOLD:
                if state.last_error_class in (
                    UbusAuthenticationError,
                    UbusPermissionError,
                ):
                    # The router answers but rejects the credentials or the
                    # account's read: the credentials repair raised at the
                    # first failure owns this state, and a refusing router is
                    # not unreachable.
                    continue
                if state.last_error_class is UbusNoInterfacesError:
                    self._async_raise_no_interfaces(subentry_id, state.host.address)
                else:
                    self._async_raise_unreachable(subentry_id, state.host.address)
            else:
                ir.async_delete_issue(
                    self._hass,
                    DOMAIN,
                    f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}",
                )
                ir.async_delete_issue(
                    self._hass,
                    DOMAIN,
                    f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}",
                )

    @callback
    def _async_close_repairs(self, subentry_id: str) -> None:
        """Delete the poll repairs for a router whose evidence is discarded.

        A successful answer heals them; a rehost discards the old address's
        evidence wholesale, and a failing new address raises its own.
        """
        ir.async_delete_issue(self._hass, DOMAIN, f"{ISSUE_INVALID_AUTH}_{subentry_id}")
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
        )
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
        )

    # -- lifecycle ----------------------------------------------------------

    @override
    async def async_shutdown(self) -> None:
        """Mark shut down so in-flight results are discarded, and clean up."""
        self._shutdown = True
        if self._expiry_unsub is not None:
            self._expiry_unsub()
            self._expiry_unsub = None
        if self._follow_up_unsub is not None:
            self._follow_up_unsub()
            self._follow_up_unsub = None
        if self._keep_alive_unsub is not None:
            # Removing the last listener unschedules any pending interval tick.
            self._keep_alive_unsub()
            self._keep_alive_unsub = None
        self._engine.async_unregister_zone(self.config_entry.entry_id)
        for state in self._routers.values():
            await state.host.async_close()
        self._routers.clear()
        await super().async_shutdown()
