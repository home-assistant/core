"""DataUpdateCoordinator for the OpenWrt (ubus) integration."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import TYPE_CHECKING, NamedTuple, override

from openwrt.ubus import Ubus

from homeassistant.components.device_tracker.const import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigSubentry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DHCP_SOFTWARE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    SIGNAL_CLIENTS_UPDATED,
)
from .poll_queue import MAX_CONCURRENT_POLLS, poll_queue

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
LEASE_REREAD_INTERVAL = timedelta(minutes=10)
# The expiry signal fires just after a keep-home deadline, because a stamp
# counts as present up to and including the deadline itself.
EXPIRY_SIGNAL_SLACK = timedelta(seconds=1)
# A client's reporter provenance outlives its stamps by this many
# keep-home windows, after which it is judged as never seen: the bound
# keeps the record's memory flat, whatever the routers report.
LAST_SEEN_BY_RETENTION_MULTIPLIER = 30
# With polling disabled there is no interval tick to anchor a keep-home
# window, so consider_home is a no-op for presence: a router's last
# successful response and its clients' last sightings stand valid
# indefinitely, until the next poll replaces them. This sentinel is the
# effective window in that mode — far enough out that no deadline lapses
# in practice, yet within range of the retention multiplier's and the
# datetime arithmetic's bounds.
INDEFINITE_CONSIDER_HOME = timedelta(days=36500)

type UbusConfigEntry = ConfigEntry["UbusDataUpdateCoordinator"]


@dataclass(frozen=True, slots=True)
class ClientState:
    """One tracker's observable: state, hostname and reporting source."""

    state: str
    hostname: str | None
    source: str | None


class InvalidCredentialsError(UpdateFailed):
    """The router rejected the configured credentials."""


class ClientStamp(NamedTuple):
    """The most recent sighting of a client by one router."""

    last_seen: datetime
    hostname: str | None


class ClientView(dict[str, ClientStamp]):
    """The client view of one router: MAC -> most recent sighting."""

    def merge(self, other: ClientView) -> ClientView:
        """Return a new view holding, per MAC, the entry with the later observation."""
        merged = ClientView(self)
        for mac, stamp in other.items():
            if mac not in merged or stamp.last_seen > merged[mac].last_seen:
                merged[mac] = stamp
        return merged

    def prune_older_than(self, now: datetime, keep: timedelta) -> None:
        """Drop, in place, the sightings that have left the `keep` window from `now`.

        A pruned sighting could no longer be reported anyway; the
        hostname fallback of ClientPresence.known_hostname is bounded
        by the same window, on purpose.
        """
        for mac in [mac for mac, stamp in self.items() if stamp.last_seen + keep < now]:
            del self[mac]


class ClientPresence(dict[str, dict[str, ClientStamp]]):
    """The merged presence: MAC -> subentry id -> stamp.

    Only the routers that hold a successful view feed, each with its
    fresh view merged with the retained sightings of earlier polls, so
    every stamp stands within the keep-home window, whatever tick its
    router last answered on.
    """

    def __init__(self, complete: bool = False) -> None:
        """Initialize the presence.

        Complete is True when every configured router holds a
        successful view answered within the keep-home window, so the
        absence of any client is established. A router which has not
        answered within the window establishes no absence, as its
        unqueried view may still hold the client.

        last_seen_by records, per client, the routers which saw it and
        when, retained past the keep-home window, and
        absence_established the clients whose absence this tick's
        outcomes establish per client, against the routers that could
        hold them.
        """
        super().__init__()
        self.complete = complete
        self.last_seen_by: dict[str, dict[str, datetime]] = {}
        self.absence_established: set[str] = set()

    def latest_stamp(
        self, mac: str, consider_home: timedelta
    ) -> tuple[str, ClientStamp] | None:
        """Return the reporting subentry id and the most recent stamp.

        A stamp counts while it is within consider_home, so this is None
        when the client is unknown to the presence, or its most recent
        sighting has left the window.
        """
        stamps = self.get(mac.lower())
        if not stamps:
            return None
        subentry_id = max(stamps, key=lambda sid: stamps[sid].last_seen)
        stamp = stamps[subentry_id]
        if dt_util.utcnow() - stamp.last_seen > consider_home:
            return None
        return subentry_id, stamp

    def has_reportable_stamp(self, mac: str, consider_home: timedelta) -> bool:
        """Return whether the client's most recent stamp is within consider_home."""
        return self.latest_stamp(mac, consider_home) is not None

    def reportable_macs(self, consider_home: timedelta) -> set[str]:
        """Return the MACs whose state is still within the keep-home window."""
        return {mac for mac in self if self.has_reportable_stamp(mac, consider_home)}

    def known_away(self, mac: str) -> bool:
        """Return whether the client's absence is established by the routers.

        A client's absence is established per client, per this
        presence: every router which saw it within the provenance
        retention still stands against the outcomes with a
        successful view. A client without a reporter record falls
        back to the complete view of the whole fleet, whether the
        fleet never saw it or its reporters are gone or rehosted.
        """
        key = mac.lower()
        if key not in self.last_seen_by:
            return self.complete
        return key in self.absence_established

    def known_hostname(self, mac: str) -> str | None:
        """Return the most recent hostname any router's view holds for a client.

        The newest stamp may have no lease, so the most recent named
        sighting of any of the client's routers stands in.
        """
        latest: ClientStamp | None = None
        for stamp in self.get(mac.lower(), {}).values():
            if stamp.hostname and (
                latest is None or stamp.last_seen >= latest.last_seen
            ):
                latest = stamp
        return latest.hostname if latest is not None else None


def subentry_signature(subentry: ConfigSubentry) -> tuple:
    """Return a signature of a router subentry, as the coordinator polls it."""
    return (
        tuple(sorted(subentry.data.items())),
        subentry.title,
        subentry.unique_id,
    )


class _UbusHost:
    """The ubus session and lease state of one router."""

    def __init__(self, subentry: ConfigSubentry) -> None:
        """Initialize the host state from the subentry's router data."""
        data = subentry.data
        self.subentry_id: str = subentry.subentry_id
        self.host: str = data[CONF_HOST]
        self.dhcp_software: str = data[CONF_DHCP_SOFTWARE]
        scheme = "https" if data.get(CONF_SSL, DEFAULT_SSL) else "http"
        self.ubus = Ubus(
            f"{scheme}://{self.host}/ubus",
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            verify=data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
            timeout=UPDATE_INTERVAL.total_seconds(),
        )
        self.mac2name: dict[str, str] | None = None
        self.unnamed: set[str] = set()
        self.last_lease_read: datetime = datetime.min.replace(tzinfo=dt_util.UTC)
        self.signature = subentry_signature(subentry)

    def poll(self) -> ClientView:
        """Query the router, re-authenticating once if the session expired.

        Returns the client view, each client stamped at the read of its
        interface.

        Not reentrant or thread-safe since the session ID saved by
        self.ubus.login() can racily be overwritten by two concurrent
        poll() calls: the shared poll queue keeps one poll per host in
        flight at most, so a host is never polled twice in parallel.

        The ubus client's per-request timeout bounds each call, not the
        whole poll: a slow router holds its slot for as long as its
        requests sum, and a failed poll frees it for the next submit.
        """
        if self.ubus.session_id is None:
            self._login()
        try:
            return self._read_clients()
        except PermissionError:
            # The router dropped our session (e.g. after a reboot); log back in.
            self._login()
        try:
            return self._read_clients()
        except PermissionError as err:
            raise UpdateFailed(f"Access denied by ubus at {self.host}") from err

    def _login(self) -> None:
        """Open a ubus session, raising UpdateFailed on failure."""
        try:
            session_id = self.ubus.connect()
        except PermissionError as err:
            raise InvalidCredentialsError(
                f"Invalid credentials for ubus at {self.host}"
            ) from err
        except (ConnectionError, TypeError) as err:
            # openwrt-ubus-rpc raises TypeError when the HTTP request itself
            # fails, because it subscripts a None response.
            raise UpdateFailed(f"Error connecting to ubus at {self.host}") from err
        if session_id is None:
            raise InvalidCredentialsError(
                f"Invalid credentials for ubus at {self.host}"
            )

    def _read_clients(self) -> ClientView:
        """Return the authorized clients' view, stamped per client.

        MAC addresses are lowercase, the one form every consumer keys on.
        Each client is stamped at the read of its interface, so a slow
        later interface does not stretch the earlier sightings.
        PermissionError is left to propagate so the caller can
        re-authenticate.
        """
        clients = self._fetch_hostapd_clients()
        # The lease names are resolved after the client table is read, as
        # a slow lease read must not stretch the clients' sighting times.
        now = dt_util.utcnow()
        # Filter list of client MAC addresses by authorization status, then
        # make sure they are unique to preserve the invariant that callers
        # expect unique MACs.  Sort the set so it is stable.
        authorized = sorted(
            {client["mac"] for client in clients if client["authorized"]}
        )
        known = self.mac2name or {}
        unnamed = {mac.upper() for mac in authorized} - known.keys()
        # Reread the leases for a new client without a hostname, and only
        # periodically for clients which never get one (e.g. static IPs).
        if (
            self.mac2name is None
            or unnamed - self.unnamed
            or (unnamed and now - self.last_lease_read >= LEASE_REREAD_INTERVAL)
        ):
            self.last_lease_read = now
            if (mac2name := self._generate_mac2name()) is not None:
                # Merge, as an empty or partial read must not forget names.
                self.mac2name = {**known, **mac2name}
                self.unnamed = unnamed - mac2name.keys()
        view = ClientView()
        for client in clients:
            if not client["authorized"]:
                continue
            mac = client["mac"].lower()
            # A client seen on several interfaces keeps its newest read.
            if mac not in view or client["observed_at"] > view[mac].last_seen:
                view[mac] = ClientStamp(
                    client["observed_at"], self._name_for(client["mac"])
                )
        return view

    def _fetch_hostapd_clients(self) -> list[dict]:
        """Return the raw hostapd client table from all interfaces.

        Each client record is stamped with the moment its interface was
        read, so a slow later interface does not stretch the earlier
        ones.
        """
        try:
            # The interface list can change without a subentry change.
            if not (hostapd := self.ubus.get_hostapd()):
                raise UpdateFailed(f"No hostapd data from ubus at {self.host}")
            clients: list[dict] = []
            for interface in hostapd:
                if result := self.ubus.get_hostapd_clients(interface):
                    observed_at = dt_util.utcnow()
                    # Keep per-interface records, even when a client
                    # appears to be "duplicate", as authorization can
                    # differ between interfaces for the same client due
                    # to band steering or other forms of roaming.
                    for mac, client_data in result["clients"].items():
                        clients.append(
                            {
                                **client_data,
                                "mac": mac,
                                "observed_at": observed_at,
                            }
                        )
        except ConnectionError as err:
            raise UpdateFailed(f"Error querying ubus at {self.host}") from err
        return clients

    def _name_for(self, mac: str) -> str | None:
        """Return the DHCP hostname for a MAC address, if known."""
        if self.mac2name is None:
            return None
        return self.mac2name.get(mac.upper())

    def _generate_mac2name(self) -> dict[str, str] | None:
        """Build the MAC-to-hostname map for the configured DHCP software."""
        if self.dhcp_software == "dnsmasq":
            return self._dnsmasq_mac2name()
        if self.dhcp_software == "odhcpd":
            return self._odhcpd_mac2name()
        return {}

    def _dnsmasq_mac2name(self) -> dict[str, str] | None:
        """Read the dnsmasq lease file. Returns None to retry if unavailable."""
        try:
            # The leasefile path can change without a subentry change.
            if not (result := self.ubus.get_uci_config("dhcp", "dnsmasq")):
                return None
            leasefile = next(iter(result["values"].values()))["leasefile"]
            result = self.ubus.file_read(leasefile)
        except ConnectionError as err:
            raise UpdateFailed(
                f"Error reading leases from ubus at {self.host}"
            ) from err

        if not result:
            return None

        mac2name = {}
        for line in result["data"].splitlines():
            hosts = line.split(" ")
            # dnsmasq writes "*" when the client did not send a hostname.
            if hosts[3] != "*":
                mac2name[hosts[1].upper()] = hosts[3]
        return mac2name

    def _odhcpd_mac2name(self) -> dict[str, str] | None:
        """Read the odhcpd leases. Returns None to retry if unavailable."""
        try:
            result = self.ubus.get_dhcp_method("ipv4leases")
        except ConnectionError as err:
            raise UpdateFailed(
                f"Error reading leases from ubus at {self.host}"
            ) from err

        if not result:
            return None

        mac2name = {}
        for device in result["device"].values():
            for lease in device["leases"]:
                mac = ":".join(
                    lease["mac"][i : i + 2] for i in range(0, len(lease["mac"]), 2)
                )
                if hostname := lease["hostname"]:
                    mac2name[mac.upper()] = hostname
        return mac2name


@dataclass(slots=True)
class _RouterState:
    """One router's poll state, as the coordinator keeps it.

    The host is the ubus session and lease state, the view the
    retained sightings (None while no view stands for the host),
    healthy whether the last poll under the current settings
    succeeded, last_success when that successful poll settled (None
    while none has), last_failure the class of the last failure, so
    the failure log repeats only on a new or a different error, and
    last_submitted the submit round the router last got a poll
    started in, or None while none stands, as the order's fairness
    token: the oldest-unserved router submits first, so the cap's
    skips rotate instead of starving one router.
    """

    host: _UbusHost
    view: ClientView | None
    healthy: bool
    last_success: datetime | None = None
    last_failure: type[BaseException] | None = None
    last_submitted: int | None = None


class UbusDataUpdateCoordinator(DataUpdateCoordinator[ClientPresence]):
    """Fetch the authorized wireless clients of every router over ubus.

    Every tick polls all routers in parallel, each with its own ubus session
    and lease state. The per-tick results are merged into one presence map,
    so a client roaming between routers, or between the bands of one router,
    keeps one fresh stamp.
    """

    config_entry: UbusConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: UbusConfigEntry,
    ) -> None:
        """Initialize the coordinator on the hub entry.

        The entry-level "disable polling" preference acts on every router,
        as they are all polled by this one coordinator.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        # The routers, keyed by subentry id, in the subentries' order.
        self._routers: dict[str, _RouterState] = {}
        # The per-client reporter provenance, as the last publication
        # stood it: which routers saw each client, and when, pruned to
        # the retention at every publication, so it outlives the
        # stamps it backs.
        self._last_seen_by: dict[str, dict[str, datetime]] = {}
        # The signatures the last tick submitted each router under, as
        # the follow-up's missed-change chase judges a change against
        # them with polling disabled.
        self._submitted_signatures: dict[str, tuple] = {}
        # The routers the last tick's cap skipped, as the drains poll
        # them in the slots their settles free, instead of standing
        # them unpolled for the next tick.
        self._deferred: set[str] = set()
        # The polls the submit round started, as the round's record:
        # the round's submissions and the drains of its deferrals, each
        # router's first future for the round, settled or not. The
        # blocking wait holds the record of the round it started in; a
        # later round swaps in its own record, so the polls a later
        # round submits never join the wait — with polls slower than
        # the interval they would keep it from ever ending.
        self._round_polls: dict[str, asyncio.Future[ClientView]] = {}
        # The submit round, so the oldest-unserved router submits
        # first and the cap's skips rotate instead of starving one
        # router behind the config order.
        self._submit_round = 0
        # The per-client state last published to the trackers, as the
        # signal is their diff; the first signal always dispatches.
        self._last_client_states: dict[str, ClientState] = {}
        # The clients a live tracker watches, so their state is
        # signalled even while no router sees them.
        self._tracked_macs: set[str] = set()
        self._expiry_handle: asyncio.TimerHandle | None = None
        # A follow-up refresh for a subentry change, pending or in
        # flight, or None.
        self._followup: asyncio.Task[None] | None = None
        # Every settle on the shared queue frees a slot and spends it
        # on this coordinator's cap-deferred routers, so the drains do
        # not stand on the settling poll's coordinator: a shut-down
        # coordinator's polls free their slots too, and their results
        # stand for no router, yet the slots must not stand unspent.
        poll_queue(self.hass).async_add_settle_listener(self._drain_deferred_polls)

    @callback
    def subentries_changed(self) -> bool:
        """Return whether the entry's subentries diverge from the polled routers.

        A divergence means a router was added, removed or rehosted and
        needs a poll; an options-only change does not.
        """
        return self._signature_from_subentries() != self._signature_from_routers()

    def _signature_from_subentries(self) -> tuple:
        """Return a signature of the entry's router subentries."""
        return tuple(
            sorted(
                (subentry_id, subentry_signature(subentry))
                for subentry_id, subentry in self.config_entry.subentries.items()
            )
        )

    def _signature_from_routers(self) -> tuple:
        """Return a signature of the routers the coordinator polls."""
        return tuple(
            sorted(
                (
                    subentry_id,
                    state.host.signature,
                )
                for subentry_id, state in self._routers.items()
            )
        )

    @callback
    def async_schedule_subentry_refresh(
        self, hass: HomeAssistant, entry: UbusConfigEntry
    ) -> None:
        """Schedule the follow-up refresh of the entry's routers.

        One follow-up is kept pending, as its tick reads the subentries
        live: a change while it waits for the refresh lock rides the
        same tick, and a change the tick misses is reconciled by the
        entry's update listener, which schedules another follow-up.
        The task is owned by the entry, so removing the hub mid-poll
        cancels it instead of letting the old coordinator finish the
        tick. It starts lazily, as an empty hub's follow-up completes
        without suspending: a done task left in the pending slot would
        coalesce away every later schedule.
        """
        if self._followup is not None:
            return
        self._followup = entry.async_create_background_task(
            hass,
            self._async_followup_refresh(),
            name=f"{DOMAIN}_subentry_refresh_{entry.entry_id}",
            eager_start=False,
        )

    async def async_wait_for_router_polls(self) -> None:
        """Wait for the polls the requested round started, and their drains.

        A manual refresh's caller reads the presence right after the
        call, so the update path waits for the round's results: the
        polls the round submitted, and, for the routers its cap
        deferred, the poll their drains started for them — settled or
        not, so a deferral that lands mid-wait counts as answered
        instead of keeping the caller waiting on unrelated later
        polls. A deferral's drain can start its poll after a later
        round swapped the record in, so the wait adopts the
        deferral's poll wherever it stands — the round's record, a
        later round's record, or in flight on the router's host — and
        each router is watched with the first poll that stands for it,
        so the polls a later round submits for the routers the round
        already stands answered do not join the wait: with polls
        slower than the interval the periodic ticks keep the queue
        busy, and adopting them would keep the caller waiting after
        every requested router has answered. The interval tick stays
        nonblocking, publishing as the routers stand.
        """
        queue = poll_queue(self.hass)
        # The record of the round the wait starts in: the round's
        # submissions and the drains of its deferrals write to it, and
        # a later round swaps in its own record.
        round_polls = self._round_polls
        deferred = set(self._deferred)
        polls = {
            subentry_id: poll
            for subentry_id, poll in round_polls.items()
            if subentry_id not in deferred
        }
        while True:
            for subentry_id in deferred:
                if subentry_id in polls:
                    continue
                # The deferral's poll stands wherever it is: in this
                # round's record, in a later round's record — the
                # drain that starts it can run after the swap — or in
                # flight on the router's host.
                poll = round_polls.get(subentry_id)
                if poll is None:
                    poll = self._round_polls.get(subentry_id)
                if poll is None:
                    if (state := self._routers.get(subentry_id)) is not None:
                        poll = queue.async_pending_poll(state.host.host)
                if poll is not None:
                    polls[subentry_id] = poll
            pending = {poll for poll in polls.values() if not poll.done()}
            if not pending:
                # The watched polls all settled. A deferred router that
                # stands no poll anywhere waits for a settle to free a
                # slot for its drain; with no poll in flight to free
                # one, the router stands for the next round.
                if not any(
                    subentry_id not in polls and subentry_id in self._routers
                    for subentry_id in deferred
                ):
                    return
                blocked = queue.async_pending_polls()
                if not blocked:
                    return
                await asyncio.wait(blocked, return_when=asyncio.FIRST_COMPLETED)
                continue
            # Each settle recomputes the wait: a deferral's drain can
            # start its poll at any settle, and a poll that settled
            # since the last recompute stands answered.
            await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)

    async def _async_followup_refresh(self) -> None:
        """Run the follow-up refresh, clearing the pending flag on exit.

        With polling disabled no interval tick exists, so a change the
        refresh's tick missed — one that landed after it read the
        subentries, its own listener's schedule coalesced into this
        pending follow-up — is chased with another follow-up, held
        until the missed routers' resubmits would not be skipped, as
        the chase's tick would otherwise busy-skip or spin.
        """
        try:
            await self.async_refresh()
        finally:
            self._followup = None
            if (
                self.config_entry.state is ConfigEntryState.LOADED
                and self.config_entry.pref_disable_polling
                and self._async_missed_change()
            ):
                await self._async_wait_for_resubmit_headroom()
                self.async_schedule_subentry_refresh(self.hass, self.config_entry)

    async def _async_wait_for_resubmit_headroom(self) -> None:
        """Wait until the missed routers' resubmits would not be skipped.

        A resubmit is skipped while the router's old poll is still in
        flight on its host, or while the cap is full, and resubmitting
        into either blocker spins the chase. Waiting on the whole
        queue instead delays the retry behind unrelated slow routers,
        even after the blocking router settled and freed its slot, so
        the wait covers the missed routers' in-flight polls and, while
        the cap is full, any poll whose settle frees a slot.
        """
        queue = poll_queue(self.hass)
        while self._async_missed_change():
            missed = self._async_missed_subentries()
            blocked = {
                poll
                for subentry_id, state in self._routers.items()
                if subentry_id in missed
                and (poll := queue.async_pending_poll(state.host.host)) is not None
            }
            if not blocked and queue.concurrency < MAX_CONCURRENT_POLLS:
                return
            if not blocked:
                blocked = set(queue.async_pending_polls())
            await asyncio.wait(blocked, return_when=asyncio.FIRST_COMPLETED)

    def _async_missed_subentries(self) -> set[str]:
        """Return the subentry ids whose change stands against the last submitted tick.

        The tick records the signature it submitted each router under;
        a subentry whose signature differs from the one submitted, or
        which none was submitted for, was added or rehosted after the
        tick read the subentries, or its submit was skipped by the
        queue while the poll it rode on is still in flight.
        """
        submitted = self._submitted_signatures
        return {
            subentry_id
            for subentry_id, subentry in self.config_entry.subentries.items()
            if subentry_signature(subentry) != submitted.get(subentry_id)
        }

    def _async_missed_change(self) -> bool:
        """Return whether a subentry change stands against the last submitted tick."""
        return bool(self._async_missed_subentries())

    @callback
    def async_reconcile_subentry_change(self) -> None:
        """Publish the presence reconciled with the entry's subentries.

        A removed or rehosted router's stamps would otherwise stand
        until the tick's reconcile, so the change publishes the
        reconciled presence right away.
        """
        if self.data_or_none is None:
            # Nothing is published yet; the in-flight tick's reconcile
            # and publication carry the change.
            return
        self._reconcile_routers()
        self._publish()

    @callback
    def async_recompute_presence(self) -> None:
        """Recompute the presence against the live options, and publish.

        The keep-home window and the retention live in the options,
        so an options change moves what the stored stamps and records
        say; publishing re-prunes them against the new ones, signals
        the trackers and re-arms the expirations on the new deadlines.
        """
        if self.data_or_none is None:
            # Nothing is published yet; the first refresh publishes.
            return
        self._publish()

    def _compute_presence(self) -> ClientPresence:
        """Sum the routers' standing views, into one presence.

        The routers report MACs in whatever case they keep, so the
        presence is keyed by lowercase MAC, as the trackers are.
        Only the healthy routers feed, each with its retained view
        pruned to the keep-home window, so a router's staleness is
        bounded by the window, not by the tick that last polled it.

        A router's last successful response is its evidence, and it
        stands only within the keep-home window: past the window the
        router's view is pruned empty and nothing attests what an
        unqueried router holds, so a lapsed router establishes no
        absence until a fresh response arrives. Complete is claimed
        when every configured router is healthy and fresh, and a
        client's absence is established per client, against the
        routers that stand against it: the macs whose last-seen
        reporters are all healthy and fresh, provided some router
        monitors at all, as an unmonitored fleet establishes no
        absence.
        """
        now = dt_util.utcnow()
        window = self.consider_home()
        fresh = {
            subentry_id
            for subentry_id, state in self._routers.items()
            if state.last_success is not None and now - state.last_success <= window
        }
        complete = bool(self._routers) and all(
            state.healthy and subentry_id in fresh
            for subentry_id, state in self._routers.items()
        )
        presence = ClientPresence(complete)
        # Carry the per-client reporter provenance forward, pruned to
        # the retention, as it outlives the stamps it backs.
        last_seen_by: dict[str, dict[str, datetime]] = {}
        if self._last_seen_by:
            horizon = LAST_SEEN_BY_RETENTION_MULTIPLIER * window
            for mac, seen_by in self._last_seen_by.items():
                if kept := {
                    subentry_id: seen
                    for subentry_id, seen in seen_by.items()
                    if seen + horizon >= now
                }:
                    last_seen_by[mac] = kept
        for subentry_id, state in self._routers.items():
            if not state.healthy or state.view is None:
                continue
            for mac, stamp in state.view.items():
                presence.setdefault(mac.lower(), {})[subentry_id] = stamp
        # The per-client established absences: the macs whose
        # reporters all hold healthy, fresh views, provided some
        # router monitors at all, as an unmonitored fleet establishes
        # no absence.
        established: set[str] = set()
        if any(
            state.healthy and subentry_id in fresh
            for subentry_id, state in self._routers.items()
        ):
            established = {
                mac
                for mac, seen_by in last_seen_by.items()
                if all(
                    subentry_id in self._routers
                    and self._routers[subentry_id].healthy
                    and subentry_id in fresh
                    for subentry_id in seen_by
                )
            }
        presence.last_seen_by = last_seen_by
        presence.absence_established = established
        return presence

    def _prune_stale_sightings(self) -> None:
        """Bound the retained sightings to the keep-home window.

        A successful poll merges its result into the previous one, so
        without pruning the retained sightings grow with every MAC
        seen since start, and so do the per-publication presence
        scans.
        """
        now = dt_util.utcnow()
        horizon = self.consider_home()
        for state in self._routers.values():
            if state.view is not None:
                state.view.prune_older_than(now, horizon)

    def _publish(self) -> ClientPresence:
        """Publish the presence as the records stand, and signal the trackers.

        The data is set directly, not via async_set_updated_data, so a
        router's response does not re-arm the interval; the trackers
        refresh at every publication instead of waiting for the
        fleet's slowest wave. The expiry is re-armed at every
        publication, as a tick publishes before its polls settle, and
        the stamps that back a deadline arrive with their settles.
        """
        self._prune_stale_sightings()
        presence = self._compute_presence()
        self.data = presence
        self._last_seen_by = presence.last_seen_by
        self.async_update_listeners()
        self.async_signal_clients_updated()
        self.async_schedule_expiry_signal()
        return presence

    def _router_submit_order(self) -> list[tuple[str, _RouterState]]:
        """Return the routers in submit order, the oldest-unserved first.

        A router never submitted stands ahead of the rest, ordered by
        the submit round it last got a poll started in, so the tick's
        and the drain's submits serve the routers waiting longest.
        """
        return sorted(
            self._routers.items(),
            key=lambda item: (
                item[1].last_submitted is not None,
                item[1].last_submitted or 0,
            ),
        )

    @override
    async def _async_update_data(self) -> ClientPresence:
        """Submit every router to the shared poll queue, and publish as it stands.

        The queue starts at most one poll per host, and at most
        MAX_CONCURRENT_POLLS across every coordinator: a host it
        skips logs a warning, and the drain started by the next
        settle polls it in the freed slot, so the skip does not stand
        a router unpolled for a tick. Every settled poll publishes
        through its callback, so a router's response reaches the
        trackers without waiting for the fleet's slowest wave, and a
        subentry added, removed or rehosted mid-tick is reconciled and
        published at once by the entry's update listener, whose late
        settle is a no-op.
        """
        self._reconcile_routers()
        queue = poll_queue(self.hass)
        self._submit_round += 1
        self._deferred.clear()
        # The round's own record: the wait holds the record of the
        # round it started in, and a later round swaps in its own.
        self._round_polls = {}
        for subentry_id, state in self._router_submit_order():
            if (
                poll := queue.submit(
                    state.host,
                    partial(self._on_poll_result, subentry_id, state.host.signature),
                )
            ) is not None:
                state.last_submitted = self._submit_round
                self._submitted_signatures[subentry_id] = state.host.signature
                self._round_polls[subentry_id] = poll
            elif (inflight := queue.async_pending_poll(state.host.host)) is not None:
                # The submit was skipped because a poll for this host
                # is already in flight: the round's record stands it,
                # so the blocking wait watches it instead of returning
                # before the router answers.
                self._round_polls[subentry_id] = inflight
            else:
                # The cap turned this submit down, and no poll of the
                # host is in flight; a settle's drain polls it in a
                # freed slot.
                self._deferred.add(subentry_id)
        return self._publish()

    @callback
    def _on_poll_result(
        self,
        subentry_id: str,
        signature: tuple,
        view: ClientView | None,
        exc: BaseException | None,
    ) -> None:
        """Apply one settled poll to the router's record, and publish.

        A poll settles on the loop, possibly after the coordinator
        shut down, the subentry was removed, or the subentry was
        reconfigured while it ran: the result stands for none of
        those, and the next submit polls the host under its current
        settings.
        """
        if self._shutdown_requested:
            return
        state = self._routers.get(subentry_id)
        if state is None or state.host.signature != signature:
            return
        old_healthy = state.healthy
        if exc is None:
            if TYPE_CHECKING:
                assert view is not None
            if self.config_entry.pref_disable_polling:
                # With polling disabled the response is the current truth
                # and consider_home is a no-op: replace the view, so a
                # client the latest poll did not see does not stand home
                # on a stale sighting, and the view stays bounded by the
                # latest response.
                state.view = view
            else:
                state.view = (state.view or ClientView()).merge(view)
            state.healthy = True
            state.last_success = dt_util.utcnow()
            state.last_failure = None
            self._record_reporter(subentry_id, view)
            self._async_delete_credentials_issue(subentry_id)
            if not old_healthy:
                _LOGGER.info("Router %s is reachable", state.host.host)
        else:
            failure_class = type(exc)
            if old_healthy or failure_class != state.last_failure:
                _LOGGER.error("Router %s failed to update: %s", state.host.host, exc)
            state.healthy = False
            state.last_failure = failure_class
            if isinstance(exc, InvalidCredentialsError):
                self._async_create_credentials_issue(state.host)
        self._publish()

    @callback
    def _drain_deferred_polls(self) -> None:
        """Start one cap-deferred router's poll now that a settle freed a slot.

        The tick submits without awaiting, so a router the cap
        skipped stands unpolled until the next tick — a gap which,
        past the keep-home window, flips its clients to not_home. A
        settle frees its slot before the queue notifies the listeners,
        so the oldest-unserved router this coordinator deferred
        submits at once, one per settle in the tick's own order, and
        the gap falls to the poll latency. The drain rides every
        settle of the shared queue, not only this coordinator's own:
        a shut-down coordinator's polls, and polls whose result stands
        for a removed or reconfigured router, free their slots too,
        and those slots must not stand unspent.
        """
        queue = poll_queue(self.hass)
        for subentry_id, state in self._router_submit_order():
            if subentry_id not in self._deferred:
                continue
            if queue.async_pending_poll(state.host.host) is not None:
                continue
            if (
                poll := queue.submit(
                    state.host,
                    partial(self._on_poll_result, subentry_id, state.host.signature),
                )
            ) is None:
                # Another listener's drain took the freed slot first;
                # the router stands deferred for the next settle.
                return
            self._deferred.discard(subentry_id)
            state.last_submitted = self._submit_round
            self._submitted_signatures[subentry_id] = state.host.signature
            self._round_polls[subentry_id] = poll
            return

    @callback
    def _record_reporter(self, subentry_id: str, view: ClientView) -> None:
        """Record the settled view as its clients' reporter provenance.

        A sighting which left the keep-home window while its poll was
        in flight is pruned from the view before the presence is
        computed, so the provenance is recorded at the settle instead.
        A lease file keeps entries past the retention, which must not
        create provenance, and an older settle does not overwrite a
        newer sighting.
        """
        now = dt_util.utcnow()
        retention = LAST_SEEN_BY_RETENTION_MULTIPLIER * self.consider_home()
        for mac, stamp in view.items():
            key = mac.lower()
            if stamp.last_seen + retention < now:
                continue
            seen_by = self._last_seen_by.setdefault(key, {})
            last = seen_by.get(subentry_id)
            if last is None or stamp.last_seen > last:
                seen_by[subentry_id] = stamp.last_seen

    def _reconcile_routers(self) -> None:
        """Align the routers with the entry's subentries, in config order.

        Adds a record for each new router, replaces the host of a
        router whose data changed — clearing the router's view and
        reporter records when the CONF_HOST changed — and drops the
        state of gone routers, releasing their credential issues and
        reporter records.
        """
        subentries = self.config_entry.subentries
        routers: dict[str, _RouterState] = {}
        for subentry_id, subentry in subentries.items():
            state = self._routers.get(subentry_id)
            if state is None:
                routers[subentry_id] = _RouterState(_UbusHost(subentry), None, False)
                continue
            if subentry_signature(subentry) == state.host.signature:
                routers[subentry_id] = state
                continue
            host = _UbusHost(subentry)
            if host.host == state.host.host:
                # A same-host reconfigure: the retained view, and the
                # records it backs, still stand for the host; only the
                # settings moved.
                routers[subentry_id] = _RouterState(
                    host, state.view, state.healthy, state.last_success
                )
            else:
                # A rehosted router stands nothing for the new host:
                # the old host's sightings and records would claim an
                # absence on their own strength.
                self._drop_records(subentry_id)
                routers[subentry_id] = _RouterState(host, None, False)
            self._async_delete_credentials_issue(subentry_id)
        for subentry_id in self._routers:
            if subentry_id not in routers:
                self._drop_records(subentry_id)
                self._async_delete_credentials_issue(subentry_id)
        self._routers = routers
        self._submitted_signatures = {
            subentry_id: signature
            for subentry_id, signature in self._submitted_signatures.items()
            if subentry_id in subentries
        }

    def _drop_records(self, subentry_id: str) -> None:
        """Drop the reporter records a gone or rehosted router no longer stands."""
        for mac, seen_by in list(self._last_seen_by.items()):
            if subentry_id not in seen_by:
                continue
            if kept := {
                sid: seen for sid, seen in seen_by.items() if sid != subentry_id
            }:
                self._last_seen_by[mac] = kept
            else:
                del self._last_seen_by[mac]

    @override
    async def async_shutdown(self) -> None:
        """Cancel the keep-home expiry signal, and leave the queue's settles."""
        self._cancel_expiry_handle()
        poll_queue(self.hass).async_remove_settle_listener(self._drain_deferred_polls)
        await super().async_shutdown()

    def _cancel_expiry_handle(self) -> None:
        if self._expiry_handle is not None:
            self._expiry_handle.cancel()
            self._expiry_handle = None

    @callback
    def async_schedule_expiry_signal(self) -> None:
        """Signal when a stamp or a reporter record leaves its window.

        Without this signal the trackers would stay home in the state
        machine until the next tick re-signals, which with polling
        disabled never comes and with polling enabled can land a full
        interval past the window. The reporter provenance lapses later
        than the stamps it backs; a lapsed record falls the client back
        to the fleet's completeness, so its deadlines are armed too.
        The signal deduplicates on the per-client state, so a deadline
        whose change it already reflects sends nothing.
        """
        self._cancel_expiry_handle()
        if self._shutdown_requested or self.hass.is_stopping:
            return
        data = self.data_or_none
        if data is None:
            # Nothing is published yet; there are no deadlines to arm.
            return
        consider_home = self.consider_home()
        retention = LAST_SEEN_BY_RETENTION_MULTIPLIER * consider_home
        now = dt_util.utcnow()
        # A deadline which arrived while the loop was busy still needs its
        # signal; the signal re-evaluates the trackers and sends nothing if
        # an earlier signal already reflects the expiry.
        stamp_deadlines = (
            stamp.last_seen + consider_home
            for per_host in data.values()
            for stamp in per_host.values()
            if stamp.last_seen + consider_home >= now
        )
        retention_deadlines = (
            seen + retention
            for seen_by in data.last_seen_by.values()
            for seen in seen_by.values()
            if seen + retention >= now
        )
        next_deadline = min([*stamp_deadlines, *retention_deadlines], default=None)
        if next_deadline is None:
            return
        delay = (
            next_deadline - now
        ).total_seconds() + EXPIRY_SIGNAL_SLACK.total_seconds()
        self._expiry_handle = self.hass.loop.call_at(
            self.hass.loop.time() + delay,
            self._async_expiry_signal,
        )

    @callback
    def _async_expiry_signal(self) -> None:
        """Signal one keep-home deadline and re-arm for the next.

        The signal republishes instead of signalling the stored
        presence: an absence is only established by a publication that
        pruned the stamp that expired, and the stored one predates it.
        """
        self._publish()

    @callback
    def _async_create_credentials_issue(self, host: _UbusHost) -> None:
        """Keep a repair issue open while the credentials keep failing.

        There is no subentry reauth, so persistent invalid credentials are
        surfaced as a repair right away instead of prompting for them.
        """
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"invalid_credentials_{host.subentry_id}",
            config_entry_id=self.config_entry.entry_id,
            config_subentry_id=host.subentry_id,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key="persistent_invalid_credentials",
            translation_placeholders={"host": host.host},
        )

    @callback
    def _async_delete_credentials_issue(self, subentry_id: str) -> None:
        """Close the credential repair when the router answers again."""
        ir.async_delete_issue(self.hass, DOMAIN, f"invalid_credentials_{subentry_id}")

    @callback
    def track_client(self, mac: str) -> None:
        """Register a live tracker for a client.

        The client joins the signal's universe, so its state is
        signalled even while no router sees it.
        """
        self._tracked_macs.add(mac.lower())

    @callback
    def untrack_client(self, mac: str) -> None:
        """Forget a client whose tracker is gone."""
        self._tracked_macs.discard(mac.lower())
        self._last_client_states.pop(mac.lower(), None)

    @callback
    def async_signal_clients_updated(self) -> None:
        """Signal the trackers whose per-client state changed, naming them.

        The signal is the diff of the per-client state — home, not_home
        or unavailable, with the hostname and reporting source — as a
        tracker computes it, so a router change names only the clients
        it affects, and nothing is sent when it affects none.
        """
        states = self._client_states()
        if states == self._last_client_states:
            return
        changed = {
            mac
            for mac in set(states) | set(self._last_client_states)
            if states.get(mac) != self._last_client_states.get(mac)
        }
        self._last_client_states = states
        async_dispatcher_send(self.hass, SIGNAL_CLIENTS_UPDATED, changed)

    def _client_states(self) -> dict[str, ClientState]:
        """Return each client's state, as a tracker would compute it now.

        Home while a reportable stamp stands, not_home while the
        client's absence is established, unavailable otherwise; the
        hostname and reporting source ride along, as a tracker's
        attributes do.
        """
        presence = self.data_or_none
        if presence is None:
            return {
                mac: ClientState(STATE_UNAVAILABLE, None, None)
                for mac in self._tracked_macs
            }
        consider_home = self.consider_home()
        subentries = self.config_entry.subentries
        states: dict[str, ClientState] = {}
        for mac in set(presence) | set(presence.last_seen_by) | self._tracked_macs:
            if (latest := presence.latest_stamp(mac, consider_home)) is not None:
                subentry = subentries.get(latest[0])
                states[mac] = ClientState(
                    STATE_HOME,
                    presence.known_hostname(mac),
                    subentry.data[CONF_HOST] if subentry is not None else None,
                )
            elif presence.known_away(mac):
                states[mac] = ClientState(STATE_NOT_HOME, None, None)
            else:
                states[mac] = ClientState(STATE_UNAVAILABLE, None, None)
        return states

    def consider_home(self) -> timedelta:
        """Return the effective keep-home window for presence claims.

        A polling-disabled entry has no interval tick to anchor the
        window, so consider_home is effectively indefinite for it:
        clients never go not_home as time passes, and a router's last
        response and its clients' sightings stand valid until the next
        poll replaces them. The indefinite sentinel is that window.
        """
        if self.config_entry.pref_disable_polling:
            return INDEFINITE_CONSIDER_HOME
        seconds = self.config_entry.options.get(CONF_CONSIDER_HOME)
        if seconds is None:
            return DEFAULT_CONSIDER_HOME
        return timedelta(seconds=seconds)
