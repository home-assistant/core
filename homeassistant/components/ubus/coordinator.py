"""DataUpdateCoordinator for the OpenWrt (ubus) integration."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import NamedTuple, override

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
from .hub import hub_manager

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
LEASE_REREAD_INTERVAL = timedelta(minutes=10)
# The shared executor serves every integration, so a tick's polls are
# capped: a router beyond the cap waits its turn in the tick's queue
# instead of queueing a poll that occupies a shared worker.
MAX_CONCURRENT_POLLS = 8
# The expiry signal fires just after a keep-home deadline, because a stamp
# counts as present up to and including the deadline itself.
EXPIRY_SIGNAL_SLACK = timedelta(seconds=1)
# A client's reporter provenance outlives its stamps by this many
# keep-home windows, after which it is judged as never seen: the bound
# keeps the record's memory flat, whatever the routers report.
LAST_SEEN_BY_RETENTION_MULTIPLIER = 30

type UbusConfigEntry = ConfigEntry["UbusDataUpdateCoordinator"]


@dataclass(frozen=True, slots=True)
class ClientState:
    """One tracker's observable: state, hostname and reporting source."""

    state: str
    hostname: str | None
    source: str | None


class InvalidCredentialsError(UpdateFailed):
    """The router rejected the configured credentials."""


class DeadlineExceeded(UpdateFailed):
    """The poll did not finish before the tick's deadline passed."""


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
        successful view, at most a tick stale, so the absence of any
        client is established.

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

    def __init__(
        self,
        loop_time: Callable[[], float],
        subentry: ConfigSubentry,
    ) -> None:
        """Initialize the host state from the subentry's router data."""
        self._loop_time = loop_time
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
        self._poll_deadline: float | None = None
        self.mac2name: dict[str, str] | None = None
        self.unnamed: set[str] = set()
        self.last_lease_read: datetime = datetime.min.replace(tzinfo=dt_util.UTC)
        self.signature = subentry_signature(subentry)

    def _adjust_ubus_timeout_to_deadline(self) -> None:
        """Clamp the ubus timeout to the time left before the tick's deadline.

        A poll without a deadline leaves the timeout as configured, and
        a passed deadline raises DeadlineExceeded, so no request starts
        after the deadline and the poll fails at the next call boundary.
        """
        if (deadline := self._poll_deadline) is None:
            return
        remaining = deadline - self._loop_time()
        if remaining <= 0:
            raise DeadlineExceeded("Poll deadline exceeded")
        self.ubus.timeout = remaining

    def poll(self, deadline: float | None = None) -> ClientView:
        """Query the router, re-authenticating once if the session expired.

        Returns the client view, each client stamped at the read of its
        interface.

        Not reentrant or thread-safe since the session ID saved by
        self.ubus.login() can racily be overwritten by two concurrent
        poll() calls.

        The deadline and its use exist solely to cope with a deficiency
        inherent to running synchronous code in an asynchronous context
        such as HA's executor, which makes a simple timeout insufficient
        in the face of multiple chained calls to a router that may
        respond slowly.  Plans are underway to change the client library
        to work in an async context and with a proper deadline but, for
        now, this (admittedly less than elegant) workaround must suffice.

        The deadline is shared by every poll of the tick, and if it
        passes mid-poll, the next API call boundary raises
        DeadlineExceeded, so no request starts after the deadline and
        the poll fails. It is anchored to the event loop's monotonic
        clock, so a step of the wall clock, such as an NTP
        correction, cannot inflate or exhaust the polling budget.
        """
        saved_timeout: float | None = None
        if deadline is not None:
            saved_timeout = self.ubus.timeout
            self._poll_deadline = deadline
        try:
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
        finally:
            if saved_timeout is not None:
                self._poll_deadline = None
                self.ubus.timeout = saved_timeout

    def _login(self) -> None:
        """Open a ubus session, raising UpdateFailed on failure."""
        try:
            self._adjust_ubus_timeout_to_deadline()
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
            # The interface list is re-read on every poll, as the
            # router's wireless configuration can change without the
            # subentry's, and a cached list would miss new interfaces.
            self._adjust_ubus_timeout_to_deadline()
            if not (hostapd := self.ubus.get_hostapd()):
                raise UpdateFailed(f"No hostapd data from ubus at {self.host}")
            clients: list[dict] = []
            for interface in hostapd:
                self._adjust_ubus_timeout_to_deadline()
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
            # The leasefile path is re-read from UCI on every call, as
            # the router's configuration can change without the
            # subentry's, and a cached path would read a stale file.
            self._adjust_ubus_timeout_to_deadline()
            if not (result := self.ubus.get_uci_config("dhcp", "dnsmasq")):
                return None
            leasefile = next(iter(result["values"].values()))["leasefile"]
            self._adjust_ubus_timeout_to_deadline()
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
            self._adjust_ubus_timeout_to_deadline()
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


class _UbusHostOutcome:
    """The outcome of one router's last poll, holding the polled host.

    The outcome travels between the coordinator and the tick's poll
    queue, and back: the coordinator submits its outcomes in the order
    it wants them polled, and gets every one of them back.
    """

    __slots__ = ("host", "result")

    def __init__(self, host: _UbusHost, result: ClientView | None) -> None:
        self.host = host
        self.result: ClientView | None = result

    @classmethod
    def fresh_from_host(cls, host: _UbusHost) -> _UbusHostUnpolled:
        return _UbusHostUnpolled(_UbusHostOutcome(host, None))

    def replace_host(self, host: _UbusHost) -> _UbusHostOutcome:
        """Replace the host, as a fresh outcome.

        Callers should discard the prior outcome, use the returned one.

        If the host name differs between old and new, clear sightings.
        It is not reasonable to hold onto old sightings if the CONF_HOST
        has changed; a new CONF_HOST strongly hints towards the chance
        that the outcome will see an entirely different view.

        A fresh outcome is returned even when the host name stands, as
        a running tick may still hold the prior one, where its
        signature must not change under it.
        """
        old = self.host
        if host.host != old.host:
            # CONF_HOST changed.
            # This *new router* should not have any sightings and shall
            # be deemed as unpolled.  Otherwise we run the risk of the
            # sightings from the old router be reused to mark clients as
            # not_home instead of unavailable (incorrectly).
            return self.fresh_from_host(host)
        if isinstance(self, _UbusHostFailed):
            return _UbusHostFailed(_UbusHostOutcome(host, self.result), self.exception)
        if isinstance(self, _UbusHostSucceeded):
            return _UbusHostSucceeded(
                _UbusHostOutcome(host, None), self.result or ClientView()
            )
        if isinstance(self, _UbusHostPolling):
            return _UbusHostPolling(_UbusHostOutcome(host, self.result))
        return _UbusHostUnpolled(_UbusHostOutcome(host, self.result))

    def newest_sighting(self) -> datetime:
        """Return the newest stamp's time, or the epoch if there is none."""
        epoch = datetime.fromtimestamp(0, tz=dt_util.UTC)
        if self.result is None:
            return epoch
        return max(
            (stamp.last_seen for stamp in self.result.values()),
            default=epoch,
        )

    def prune_older_than(self, now: datetime, keep: timedelta) -> None:
        """Drop the sightings that have left the keep-home window."""
        if self.result is not None:
            self.result.prune_older_than(now, keep)


class _UbusHostUnpolled(_UbusHostOutcome):
    """The router did not get a fresh poll on the last tick.

    Preserve the last result if any.
    """

    __slots__ = ()

    def __init__(self, host: _UbusHostOutcome) -> None:
        super().__init__(host.host, host.result)


class _UbusHostPolling(_UbusHostOutcome):
    """The router's poll is already running in the executor.

    A drain cancelled by an entry unload, or a deadline the poll
    outran, left it running, where it settles within the older tick's
    deadline; this tick, polling under the settings the poll was
    produced under, reuses it instead of opening a concurrent session,
    as poll() is not reentrant per host. Preserve the last result if
    any.
    """

    __slots__ = ()

    def __init__(self, host: _UbusHostOutcome) -> None:
        super().__init__(host.host, host.result)


class _UbusHostSucceeded(_UbusHostOutcome):
    """The router's last fresh poll settled with its client view.

    Result contains the freshest poll result alongside stale results
    from devices not seen in the freshest poll.  We need to keep
    stale results around because a device tracker isn't "not_home"
    the instant a device signs off from the router — it's only "not_home"
    when consider_home has elapsed.  Sightings which leave the window
    are pruned from the result at the tick's publication.
    """

    __slots__ = ()

    def __init__(self, host: _UbusHostOutcome, result: ClientView) -> None:
        super().__init__(host.host, (host.result or ClientView()).merge(result))


class _UbusHostFailed(_UbusHostOutcome):
    """The router's last fresh poll settled with its failure.

    Result contains the last good poll before the router failed;
    exception is the failure.
    """

    __slots__ = ("exception",)

    def __init__(self, host: _UbusHostOutcome, exception: BaseException) -> None:
        super().__init__(host.host, host.result)
        self.exception = exception


# The order a tick polls its routers: a host the previous ticks left
# unserved first, as a capacity deficit must not re-poll the same slow
# wave while another host stands without a poll, then the polls
# already running first, as a cancelled drain left them in the
# executor and reusing them frees a concurrency slot for a fresh poll,
# then the failed, so the routers that were slow or left unserved last
# tick get the tick's freshest budget, then the unpolled, and last the
# answered. Within a class the stalest view goes first, so a capacity
# deficit is shared fairly instead of going to the hosts that happen
# to sort first.
_OUTCOME_ORDER = {
    _UbusHostPolling: 0,
    _UbusHostFailed: 1,
    _UbusHostUnpolled: 2,
    _UbusHostSucceeded: 3,
}


class _PollQueue:
    """Run a tick's router polls, draining until every outcome has settled.

    The coordinator submits its outcomes in the order it wants them
    polled and gets every one back: the queue fills the concurrency
    slots from the submitted outcomes, counting every poll the
    manager's registry still runs, so the cap spans the ticks,
    entries and reloads that share it, then awaits and yields one
    outcome per settled poll, feeding one more poll per yielded one,
    until every outcome has gone through the loop. When no poll of
    the tick's runs, the queue waits on the foreign polls that hold
    the concurrency, polling the queued outcomes within the remaining
    deadline as they settle. An outcome whose host a still-running
    poll it does not own serializes behind that poll, polling within
    the remaining deadline once it settles, as poll() is not
    reentrant per host. Every poll is bounded by the tick's shared
    deadline, so the drain takes as long as the fleet's slowest
    wave, up to the deadline, where any still-running poll fails as
    DeadlineExceeded and ends the drain, the waiting and queued
    outcomes standing as they stand, as they polled nothing.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        outcomes: Sequence[_UbusHostOutcome],
        concurrency: int,
        deadline: float,
    ) -> None:
        self._hass = hass
        self._queued: deque[_UbusHostOutcome] = deque(outcomes)
        self._inflight: dict[asyncio.Future[ClientView], _UbusHostOutcome] = {}
        # The outcomes serialized behind a poll the tick does not own,
        # keyed by the poll's future, as the host cannot take a second
        # concurrent session while it runs.
        self._waiting: dict[asyncio.Future[ClientView], list[_UbusHostOutcome]] = {}
        self._concurrency = concurrency
        self._deadline = deadline

    def _start(self, outcome: _UbusHostOutcome) -> None:
        """Submit one outcome's poll, bounded by the tick's deadline.

        A host whose poll is still running in the executor, from a
        cancelled drain or a passed deadline, is not polled again, as
        poll() is not reentrant per host: an outcome which polls under
        the settings the running poll was produced under adopts it,
        whose deadline is anchored to the older tick that submitted
        it, so it settles within this tick's budget; any other outcome
        serializes behind it, polling within the remaining deadline
        once the poll settles, and standing as it stands, retaining
        its result and its previous signature, when the deadline
        passes before the poll settles, so the missed-change chase
        stands against the difference.
        """
        manager = hub_manager(self._hass)
        if (inflight := manager.async_inflight_poll(outcome.host.host)) is not None:
            if (
                isinstance(outcome, _UbusHostPolling)
                and inflight[0] == outcome.host.signature
            ):
                self._inflight[inflight[1]] = outcome
                return
            self._waiting.setdefault(inflight[1], []).append(outcome)
            return

        def _settled_poll(host: _UbusHost, deadline: float) -> ClientView:
            """Fetch one router's client view, stamped per client."""
            return host.poll(deadline)

        poll = self._hass.async_add_executor_job(
            _settled_poll, outcome.host, self._deadline
        )
        # The drain may end before the poll settles, cancelled by an
        # entry unload or by the deadline; the manager keeps the poll
        # trackable by host so the next tick can reuse it instead of
        # opening a concurrent session.
        manager.async_register_inflight(outcome.host.host, outcome.host.signature, poll)

        # A poll whose tick is cancelled while it runs is never
        # awaited again, so a cancelled tick would leave its failure
        # unreported without this.
        def _poll_exception_retrieved(poll: asyncio.Future) -> None:
            """Mark a finished poll's exception as retrieved."""
            with contextlib.suppress(asyncio.CancelledError):
                poll.exception()

        poll.add_done_callback(_poll_exception_retrieved)
        self._inflight[poll] = outcome

    def _settled(
        self,
        outcome: _UbusHostOutcome,
        poll: asyncio.Future[ClientView],
    ) -> _UbusHostOutcome:
        """Classify a settled poll, as the poll's own future decides."""
        if poll.cancelled():
            return _UbusHostFailed(outcome, asyncio.CancelledError())
        if (exc := poll.exception()) is not None:
            return _UbusHostFailed(outcome, exc)
        return _UbusHostSucceeded(outcome, poll.result())

    def __aiter__(self) -> AsyncIterator[_UbusHostOutcome]:
        """Iterate the outcomes as the polls settle."""
        return self._pump()

    async def _pump(self) -> AsyncIterator[_UbusHostOutcome]:
        manager = hub_manager(self._hass)
        while self._inflight or self._waiting or self._queued:
            # Fill the concurrency slots from the queued outcomes,
            # counting every poll in the manager's registry, so the
            # cap spans the ticks, entries and reloads that share it.
            while (
                self._queued
                and self._hass.loop.time() < self._deadline
                and manager.async_inflight_poll_count() < self._concurrency
            ):
                self._start(self._queued.popleft())
            if not self._inflight and not self._waiting:
                # The fill started nothing, so every poll that holds
                # the concurrency belongs to a passed tick or a
                # reload, or the deadline passed, standing the queued
                # outcomes as they stand, as they polled nothing.
                if self._hass.loop.time() >= self._deadline:
                    return
                # Wait for a foreign poll to settle, as the queued
                # outcomes poll within the remaining deadline once it
                # frees a slot.
                done, _ = await asyncio.wait(
                    manager.async_inflight_polls(),
                    timeout=max(0.0, self._deadline - self._hass.loop.time()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    # The deadline passed with the queued outcomes
                    # holding for capacity they will not get; they
                    # stand as they stand, as they polled nothing.
                    return
                continue
            # A cancelled drain, or a passed deadline, leaves its
            # in-flight polls running in the executor; the manager
            # keeps them trackable by host, and the next tick on the
            # host reuses them instead of opening a concurrent
            # session.
            done, _ = await asyncio.wait(
                set(self._inflight) | set(self._waiting),
                timeout=max(0.0, self._deadline - self._hass.loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for poll in done:
                held = self._waiting.pop(poll, None)
                if held is not None and self._hass.loop.time() < self._deadline:
                    # The poll the outcomes waited on settled; start
                    # them now, or behind a poll that took its place,
                    # within the remaining deadline.
                    for waiting in held:
                        self._start(waiting)
                outcome = self._inflight.pop(poll, None)
                if outcome is None:
                    continue
                yield self._settled(outcome, poll)
            if not done:
                # The deadline passed with polls still running in the
                # executor; they keep running, and the next tick reuses
                # them instead of opening a concurrent session, as
                # poll() is not reentrant per host. The waiting
                # outcomes polled nothing, so they stand as they stand,
                # keeping their previous signature, where a
                # reconfigure's difference shows for the missed-change
                # chase.
                for outcome in self._inflight.values():
                    yield _UbusHostFailed(
                        outcome, DeadlineExceeded("Poll deadline exceeded")
                    )
                self._inflight.clear()
                self._waiting.clear()


def _reporter_stands(
    outcomes: dict[str, _UbusHostOutcome],
    prior_hosts: dict[str, str],
    subentry_id: str,
) -> bool:
    """Return whether the subentry's reporter records still stand.

    A gone router no longer stands, and neither does a rehosted one,
    as its last view is discarded with the host: its records must fall
    back to the fleet's completeness instead of establishing an
    absence on their own.
    """
    outcome = outcomes.get(subentry_id)
    if outcome is None:
        return False
    prior = prior_hosts.get(subentry_id)
    return prior is None or outcome.host.host == prior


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
            phase_anchored=True,
        )
        # The routers polled on the last tick, keyed by subentry id.
        self._outcome_by_subentry: dict[str, _UbusHostOutcome] = {}
        # The signatures the drains last polled each subentry under,
        # recorded as each host's poll yields: a host whose poll the
        # deadline left waiting behind an incompatible in-flight poll
        # never yields, and keeps its previous signature, where a
        # same-host reconfigure's difference shows for the
        # missed-change chase until the poll settles and the host
        # polls fresh; a reconfigure which lands mid-drain shows the
        # same way, as the drain polled under the signature it read.
        self._polled_signatures: dict[str, tuple] = {}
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
        # The outcomes the drain in flight publishes from, so the
        # entry's update listener reconciles a mid-drain subentry
        # change against the drain's settlements instead of the
        # committed map, one tick behind them.
        self._tick_outcomes: dict[str, _UbusHostOutcome] | None = None
        # Ticks a host went unserved — no poll started nor adopted —
        # so a tick whose capacity the slow wave consumed reaches the
        # host the wave left behind instead of re-polling the wave.
        self._unserved_ticks: dict[str, int] = {}

    @callback
    def subentries_changed(self) -> bool:
        """Return whether the entry's subentries diverge from the polled hosts.

        A divergence means a router was added, removed or rehosted and
        needs a poll; an options-only change does not.
        """
        return self._signature_from_subentries() != self._signature_from_polled_hosts()

    def _signature_from_subentries(self) -> tuple:
        """Return a signature of the entry's router subentries."""
        return tuple(
            sorted(
                (subentry_id, subentry_signature(subentry))
                for subentry_id, subentry in self.config_entry.subentries.items()
            )
        )

    def _signature_from_polled_hosts(self) -> tuple:
        """Return a signature of the routers polled on the last tick."""
        return tuple(
            sorted(
                (
                    subentry_id,
                    self._outcome_by_subentry[subentry_id].host.signature,
                )
                for subentry_id in self._outcome_by_subentry
            )
        )

    @callback
    def async_schedule_subentry_refresh(
        self, hass: HomeAssistant, entry: UbusConfigEntry
    ) -> None:
        """Schedule the follow-up refresh of the entry's routers.

        One follow-up is kept pending, as its tick reads the subentries
        live: a change while it waits for the refresh lock rides the
        same tick, and a change the tick misses is recorded by its
        final reconcile, which the next tick polls, or a second
        follow-up when polling is disabled. The task is owned
        by the entry, so removing the hub mid-poll cancels it instead
        of letting the old coordinator finish the tick. It starts
        lazily, as an empty hub's follow-up completes without
        suspending: a done task left in the pending slot would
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

    async def _async_followup_refresh(self) -> None:
        """Run the follow-up refresh, clearing the pending flag on exit.

        A change the refresh missed is chased with another follow-up
        when polling is disabled, as no interval tick exists to poll
        it: the final reconcile records a new or rehosted router as
        unpolled, and a same-host reconfigure keeps its retained
        result under the new host, where it differs only from the
        signature the refresh polled under. A missed host the deadline
        left waiting behind an incompatible in-flight poll is chased
        only once that poll settles, as the chase's tick would
        otherwise wait behind the same poll again, and its deadline
        would pass before the poll settles, standing the host
        unpolled once more with polling disabled.
        """
        try:
            await self.async_refresh()
        finally:
            self._followup = None
            if (
                self.config_entry.state is ConfigEntryState.LOADED
                and self.config_entry.pref_disable_polling
            ):
                missed = self._async_missed_change()
                if missed:
                    # The missed host a still-running poll keeps
                    # waiting polls fresh on the chase's tick once the
                    # poll settles, so the chase waits for it: waiting
                    # on the futures, not the polls, as a failed
                    # poll's exception is not the chase's to raise.
                    manager = hub_manager(self.hass)
                    settle = [
                        inflight[1]
                        for host in missed
                        if (inflight := manager.async_inflight_poll(host)) is not None
                    ]
                    if settle:
                        await asyncio.wait(settle)
                    self.async_schedule_subentry_refresh(self.hass, self.config_entry)

    def _async_missed_change(self) -> list[str]:
        """Return the hosts the last refresh missed a subentry change on.

        A change landing after the refresh read the subentries either
        leaves an unpolled outcome behind, a still-polling one
        included, as its settle was discarded or skipped, or, for a
        same-host reconfigure, keeps the retained result under the new
        host, where it differs only from the signature the refresh
        polled under; a subentry absent from both maps fails safe, as
        its last poll is unknown.
        """
        return [
            subentry.data[CONF_HOST]
            for subentry_id, subentry in self.config_entry.subentries.items()
            if isinstance(
                self._outcome_by_subentry.get(subentry_id),
                (_UbusHostUnpolled, _UbusHostPolling),
            )
            or subentry_signature(subentry) != self._polled_signatures.get(subentry_id)
        ]

    @callback
    def async_reconcile_subentry_change(self) -> None:
        """Publish the presence reconciled with the entry's subentries.

        A removed or rehosted router's stamps would otherwise stand
        until a tick's reconcile, so the change publishes the
        reconciled presence right away; the drain in flight reconciles
        its own per-settle publications, so the stale view stands for
        no part of the drain.
        """
        if self.data_or_none is None:
            # Nothing is published yet; the in-flight tick's reconcile
            # and publication carry the change.
            return
        if (tick := self._tick_outcomes) is None:
            # No drain in flight; the committed map is reconciled in
            # place, and the prune bounds its retained sightings.
            prior_hosts = {
                subentry_id: outcome.host.host
                for subentry_id, outcome in self._outcome_by_subentry.items()
            }
            self._outcome_by_subentry = self._reconcile_outcomes(
                self._outcome_by_subentry
            )
            self._prune_stale_sightings()
            self.data = self._compute_presence(self._outcome_by_subentry, prior_hosts)
        else:
            # The drain's map leads the committed one by its
            # settlements, and the drain owns the committed map's
            # replacement; reconcile a copy, so the drain's outcomes
            # are never replaced under it.
            prior_hosts = {
                subentry_id: outcome.host.host for subentry_id, outcome in tick.items()
            }
            self.data = self._reconciled_presence(tick, prior_hosts)
        self.async_update_listeners()

    def _reconciled_presence(
        self,
        outcomes: dict[str, _UbusHostOutcome],
        prior_hosts: dict[str, str],
    ) -> ClientPresence:
        """Return the presence, as the map reconciled with the subentries stands it.

        A subentry added, removed or rehosted since the map was read
        must not stand its stale view, and a rehosted router's absence
        is claimed only once its reconfigured host has polled, so the
        map is reconciled on a copy before the presence is summed.
        """
        return self._compute_presence(
            self._reconcile_outcomes(dict(outcomes)), prior_hosts
        )

    def _compute_presence(
        self,
        outcomes: dict[str, _UbusHostOutcome],
        prior_hosts: dict[str, str],
    ) -> ClientPresence:
        """Sum the client views of the polled hosts, into one presence.

        The routers report MACs in whatever case they keep, so the
        presence is keyed by lowercase MAC, as the trackers are.
        Failed hosts feed nothing, as their retained views are
        unverifiable; each answered host feeds its fresh view merged
        with its retained sightings, so a host's staleness is bounded
        by the keep-home window, not by the tick that last polled it.

        Complete is claimed whenever every outcome in the map is a
        successful one, the in-flight ones included, as a view stands
        up to a tick stale. A router added or rehosted mid-tick
        blocks it only from the tick's reconciling on, the map
        lagging the subentries until then.

        Each mac's reporter record is carried from the prior
        presence, pruned to the retention and to the routers that
        stand against this map: a gone or rehosted router drops its
        records, as its last view is discarded with the host. Its
        absence is established per client, against this map's
        outcomes, and a mac without a record falls back to the
        complete view.
        """
        complete = bool(outcomes) and all(
            isinstance(outcome, _UbusHostSucceeded) for outcome in outcomes.values()
        )
        presence = ClientPresence(complete)
        # Carry the per-client reporter provenance forward, pruned to
        # the retention, as it outlives the stamps it backs.
        last_seen_by: dict[str, dict[str, datetime]] = {}
        if (prev := self.data_or_none) is not None:
            now = dt_util.utcnow()
            horizon = LAST_SEEN_BY_RETENTION_MULTIPLIER * self.consider_home()
            for mac, seen_by in prev.last_seen_by.items():
                if kept := {
                    subentry_id: seen
                    for subentry_id, seen in seen_by.items()
                    if _reporter_stands(outcomes, prior_hosts, subentry_id)
                    and seen + horizon >= now
                }:
                    last_seen_by[mac] = kept
        for outcome in outcomes.values():
            if not isinstance(outcome, _UbusHostSucceeded):
                continue
            result = outcome.result
            if result is None:
                continue
            for mac, stamp in result.items():
                key = mac.lower()
                presence.setdefault(key, {})[outcome.host.subentry_id] = stamp
                seen_by = last_seen_by.setdefault(key, {})
                last = seen_by.get(outcome.host.subentry_id)
                if last is None or stamp.last_seen > last:
                    seen_by[outcome.host.subentry_id] = stamp.last_seen
        # The per-client established absences: the macs whose
        # reporters all hold successful views, provided some router
        # monitors at all, as an unmonitored fleet establishes no
        # absence.
        established: set[str] = set()
        if any(isinstance(o, _UbusHostSucceeded) for o in outcomes.values()):
            established = {
                mac
                for mac, seen_by in last_seen_by.items()
                if all(
                    isinstance(outcomes[subentry_id], _UbusHostSucceeded)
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
        seen since start, and so do the per-tick presence scans.
        """
        now = dt_util.utcnow()
        horizon = self.consider_home()
        for outcome in self._outcome_by_subentry.values():
            outcome.prune_older_than(now, horizon)

    @override
    async def _async_update_data(self) -> ClientPresence:
        """Poll every router and merge the client views as they settle.

        Every poll of the tick is bounded by one shared deadline, the
        tick's polling budget computed before the first poll is fed:
        a poll which outruns it fails as DeadlineExceeded without
        stalling the fleet, and keeps running in the executor. A drain
        cancelled by an entry unload leaves its in-flight polls
        running there too. The next tick on a host with a poll still
        running reuses the ones it polls under the same settings, as
        poll() is not reentrant per host; the poll's deadline is the
        older tick's, which is no later than the newer tick's, so it
        settles within the newer tick's budget. A host whose poll the
        tick serializes behind an incompatible in-flight poll records
        no signature for the drain until it polls, as it polled
        nothing, and a deadline which passes before the poll settles
        leaves it standing visibly unpolled under its new signature
        for the missed-change chase. The drain takes as
        long as the fleet's slowest wave, up to the deadline, and the
        phase-anchored interval clamps the next tick to the round's
        end.

        The presence is published at every settle, so a router's fresh
        view reaches the trackers without waiting for the fleet's
        slowest wave, and once more, reconciled and pruned, when every
        poll has come back, as a subentry added, removed or rehosted
        mid-tick must not leave a stale or orphaned outcome behind.
        The settle of a subentry which outlived its change is
        discarded, as its late result would feed a repair or a
        publication for a host the subentry no longer polls.

        A subentry change landing mid-drain is reconciled and
        published right away by the entry's update listener, against
        the drain's map, so its stale view stands for no part of the
        drain; the drain's per-settle publications reconcile the map
        the same way.
        """
        # Two seconds short of the interval, so the drain's overrun
        # margin ends the round before the next tick's nominal start.
        deadline = self.hass.loop.time() + UPDATE_INTERVAL.total_seconds() - 2
        # The prior tick's hosts, as the carry-over judges a rehost
        # against them; the reconcile below may replace the hosts.
        prior_hosts = {
            subentry_id: outcome.host.host
            for subentry_id, outcome in self._outcome_by_subentry.items()
        }
        outcomes = self._reconcile_outcomes(dict(self._outcome_by_subentry))
        # A host which the drain left waiting behind an incompatible
        # in-flight poll keeps the signature the drain before it
        # polled it under, so a same-host reconfigure
        # stands visibly unpolled for the missed-change chase; drop
        # the signatures of routers the entry no longer polls.
        self._polled_signatures = {
            subentry_id: signature
            for subentry_id, signature in self._polled_signatures.items()
            if subentry_id in outcomes
        }
        # The drain's map, visible to the entry's update listener,
        # which reconciles a mid-drain subentry change against it, one
        # settlement ahead of the committed map.
        self._tick_outcomes = outcomes
        try:
            if not outcomes:
                # No routers configured; nothing to fetch, and the
                # clients lose every stamp, as no router monitors them
                # anymore.
                self._outcome_by_subentry = outcomes
                self._unserved_ticks = {}
                return ClientPresence()

            # A drain cancelled by an entry unload, or a deadline a
            # poll outran, leaves its in-flight polls running in the
            # executor; the tick adopts a poll it polls under the same
            # settings instead of opening a concurrent session, as
            # poll() is not reentrant per host. A poll produced under
            # different settings is not adopted, as its view stands
            # only for them: the outcome serializes behind it, and the
            # host polls fresh once the poll settles, within the
            # remaining deadline.
            manager = hub_manager(self.hass)
            for subentry_id, outcome in outcomes.items():
                if (
                    inflight := manager.async_inflight_poll(outcome.host.host)
                ) is not None and inflight[0] == outcome.host.signature:
                    outcomes[subentry_id] = _UbusHostPolling(outcome)

            poll_order = sorted(
                outcomes.values(),
                key=lambda outcome: (
                    -self._unserved_ticks.get(outcome.host.host, 0),
                    _OUTCOME_ORDER[type(outcome)],
                    outcome.newest_sighting(),
                    outcome.host.subentry_id,
                ),
            )

            queue = _PollQueue(self.hass, poll_order, MAX_CONCURRENT_POLLS, deadline)

            served_hosts: set[str] = set()
            async for outcome in queue:
                served_hosts.add(outcome.host.host)
                # Record the signature the host polled under, as the
                # missed-change chase compares it to the subentry's;
                # a host which the drain left waiting behind an
                # incompatible in-flight poll never yields here, and
                # keeps its previous signature, where the
                # reconfigure's difference shows until the poll
                # settles and the host polls fresh.
                self._polled_signatures[outcome.host.subentry_id] = (
                    outcome.host.signature
                )
                # A subentry may have been removed or rehosted while
                # the tick polled; skip the settle of a subentry which
                # is gone or no longer polls the host it did, so no
                # gone or reconfigured host feeds a repair or a
                # publication.
                subentry = self.config_entry.subentries.get(outcome.host.subentry_id)
                if (
                    subentry is None
                    or subentry_signature(subentry) != outcome.host.signature
                ):
                    continue
                old_outcome = self._outcome_by_subentry.get(outcome.host.subentry_id)
                if isinstance(outcome, _UbusHostFailed):
                    if (
                        not isinstance(old_outcome, _UbusHostFailed)
                        or outcome.exception.__class__
                        != old_outcome.exception.__class__
                    ):
                        _LOGGER.error(
                            "Router %s failed to update: %s",
                            outcome.host.host,
                            outcome.exception,
                        )
                    if isinstance(outcome.exception, InvalidCredentialsError):
                        self._async_create_credentials_issue(outcome.host)
                elif isinstance(outcome, _UbusHostSucceeded):
                    self._async_delete_credentials_issue(outcome.host.subentry_id)
                    if not isinstance(old_outcome, _UbusHostSucceeded):
                        _LOGGER.info("Router %s is reachable", outcome.host.host)

                outcomes[outcome.host.subentry_id] = outcome
                # The trackers refresh at every settle instead of
                # waiting for the fleet's slowest wave. Publish the
                # data directly, not via async_set_updated_data, which
                # would re-arm the interval per settle, queueing
                # full-fleet polls behind the refresh lock during an
                # overrun. The map is reconciled on a copy, as a
                # subentry which outlived its change must not feed the
                # publication.
                self.data = self._reconciled_presence(outcomes, prior_hosts)
                self.async_update_listeners()
                self.async_signal_clients_updated()

            # A host the drain neither started nor adopted stands one
            # tick farther from its turn; a served host, its poll
            # adopted included, stands for its place again.
            self._unserved_ticks = {
                outcome.host.host: 0
                if outcome.host.host in served_hosts
                else self._unserved_ticks.get(outcome.host.host, 0) + 1
                for outcome in outcomes.values()
            }
            # A subentry may have been added, removed or rehosted
            # while the tick polled; reconcile against the live
            # subentries before publishing.
            self._outcome_by_subentry = self._reconcile_outcomes(outcomes)
            self._prune_stale_sightings()
            return self._compute_presence(self._outcome_by_subentry, prior_hosts)
        finally:
            self._tick_outcomes = None

    def _reconcile_outcomes(
        self, outcomes: dict[str, _UbusHostOutcome]
    ) -> dict[str, _UbusHostOutcome]:
        """Align a set of outcomes with the entry's subentries.

        Drops the state of gone routers, releasing their credential
        issues, adds an unpolled outcome for each new router, and
        replaces the host of a router whose data changed, potentially
        clearing the router's sightings (if the CONF_HOST changed).
        """
        subentries = self.config_entry.subentries
        for subentry_id in list(outcomes):
            if subentry_id not in subentries:
                outcomes.pop(subentry_id)
                self._async_delete_credentials_issue(subentry_id)

        # Figure out if router config changed, then adapt.
        for subentry_id, subentry in subentries.items():
            outcome = outcomes.get(subentry_id)
            if outcome is None:
                # New router!  Let's add it.
                outcomes[subentry_id] = _UbusHostUnpolled(
                    _UbusHostOutcome.fresh_from_host(
                        _UbusHost(self.hass.loop.time, subentry)
                    )
                )
            elif subentry_signature(subentry) != outcome.host.signature:
                # New router config!
                outcomes[subentry_id] = outcome.replace_host(
                    _UbusHost(self.hass.loop.time, subentry)
                )
                self._async_delete_credentials_issue(subentry_id)

        return outcomes

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        """Signal the trackers and re-arm the expiry once the data is published."""
        self.async_signal_clients_updated()
        self.async_schedule_expiry_signal()

    @override
    async def async_shutdown(self) -> None:
        """Cancel the keep-home expiry signal, then shut down."""
        self._cancel_expiry_handle()
        await super().async_shutdown()

    def _cancel_expiry_handle(self) -> None:
        if self._expiry_handle is not None:
            self._expiry_handle.cancel()
            self._expiry_handle = None

    @callback
    def async_schedule_expiry_signal(self) -> None:
        """Signal when a stamp leaves the keep-home window, re-arming per deadline.

        Without this signal the trackers would stay home in the state
        machine until the next tick re-signals, which with polling
        disabled never comes and with polling enabled can land a full
        interval past the window. The signal deduplicates on the
        per-client state, so a deadline whose change it already
        reflects sends nothing.
        """
        self._cancel_expiry_handle()
        if self._shutdown_requested or self.hass.is_stopping:
            return
        consider_home = self.consider_home()
        now = dt_util.utcnow()
        data = self.data_or_none or ClientPresence()
        # A deadline which arrived while the loop was busy still needs its
        # signal; the signal re-evaluates the trackers and sends nothing if
        # an earlier signal already reflects the expiry.
        next_deadline = min(
            (
                stamp.last_seen + consider_home
                for per_host in data.values()
                for stamp in per_host.values()
                if stamp.last_seen + consider_home >= now
            ),
            default=None,
        )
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
        """Signal one keep-home deadline and re-arm for the next."""
        self.async_signal_clients_updated()
        self.async_schedule_expiry_signal()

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
        """Return the configured keep-home window, defaulting to the standard one."""
        seconds = self.config_entry.options.get(CONF_CONSIDER_HOME)
        if seconds is None:
            return DEFAULT_CONSIDER_HOME
        return timedelta(seconds=seconds)
