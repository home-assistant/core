"""DataUpdateCoordinator for the OpenWrt (ubus) integration."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Sequence
import contextlib
from datetime import datetime, timedelta
import logging
from typing import NamedTuple, override

from openwrt.ubus import Ubus

from homeassistant.components.device_tracker.const import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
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

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
LEASE_REREAD_INTERVAL = timedelta(minutes=10)
# A tick's shared poll deadline, and the per-request ubus timeout: a
# router that responds slower than this times out, and every poll in a
# tick is awaited against the tick start plus this, so the tick itself
# cannot run past the poll interval.
REQUEST_TIMEOUT = UPDATE_INTERVAL - timedelta(seconds=2)
# The shared executor serves every integration, so a tick's polls are
# capped: a router beyond the cap waits its turn in the tick's queue
# instead of queueing a poll that occupies a shared worker.
MAX_CONCURRENT_POLLS = 8
# The expiry signal fires just after a keep-home deadline, because a stamp
# counts as present up to and including the deadline itself.
EXPIRY_SIGNAL_SLACK = timedelta(seconds=1)

type UbusConfigEntry = ConfigEntry["UbusDataUpdateCoordinator"]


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

    Failed routers feed no view; unpolled and lame routers keep feeding
    their retained views, so every stamp stands within the keep-home
    window, whatever tick its router last answered on.
    """

    def __init__(self, complete: bool = False) -> None:
        """Initialize the presence.

        Complete is True when every configured router answered the
        last tick, so the absence of any client is established.
        """
        super().__init__()
        self.complete = complete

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

    def known_away(self) -> bool:
        """Return whether the client's absence is established by the routers.

        The absence of any client is established only when every
        configured router answered the last tick.
        """
        return self.complete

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
            timeout=REQUEST_TIMEOUT.total_seconds(),
        )
        self._poll_deadline: datetime | None = None
        self.mac2name: dict[str, str] | None = None
        self.unnamed: set[str] = set()
        self.last_lease_read: datetime = datetime.min.replace(tzinfo=dt_util.UTC)
        self.signature = subentry_signature(subentry)

    def _adjust_ubus_timeout_to_deadline(self) -> None:
        """Set the ubus timeout to the time left before the poll's deadline.

        A poll without a deadline leaves the timeout as configured, and
        a passed deadline floors the timeout at 0.1 seconds, so a late
        call fails fast instead of running a full request timeout.
        """
        if (deadline := self._poll_deadline) is None:
            return
        self.ubus.timeout = max((deadline - dt_util.utcnow()).total_seconds(), 0.1)

    def poll(self, deadline: datetime | None = None) -> ClientView:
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
    it wants them polled, and gets every one of them back, so the
    state of a poll which outlived its tick is neither lost nor
    double-pollable.
    """

    __slots__ = ("host", "result")

    def __init__(self, host: _UbusHost, result: ClientView | None) -> None:
        self.host = host
        self.result: ClientView | None = result

    @classmethod
    def fresh_from_host(cls, host: _UbusHost) -> _UbusHostUnpolled:
        return _UbusHostUnpolled(_UbusHostOutcome(host, None))

    def replace_host(self, host: _UbusHost) -> _UbusHostOutcome:
        """Replace the host.

        Callers should discard the prior outcome, use the returned one.

        If the host name differs between old and new, clear sightings.
        It is not reasonable to hold onto old sightings if the CONF_HOST
        has changed; a new CONF_HOST strongly hints towards the chance
        that the outcome will see an entirely different view.
        """
        old = self.host
        if host.host != old.host:
            # CONF_HOST changed.
            # This *new router* should not have any sightings and shall
            # be deemed as unpolled.  Otherwise we run the risk of the
            # sightings from the old router be reused to mark clients as
            # not_home instead of unavailable (incorrectly).
            if isinstance(self, _UbusHostLame):
                # In this case, we keep this state instead of creating
                # a new state.  This prevents the host from being polled
                # until the future is done, counting against the concurrency
                # budget calculated by the coordinator.
                self.host = host
                self.result = None
                return self
            return self.fresh_from_host(host)
        self.host = host
        return self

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

    A poll which settled after the deadline with a result counts as
    unpolled, its late view discarded. Preserve the last result if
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


class _UbusHostLame(_UbusHostOutcome):
    """The router's poll still runs in the executor past its tick's deadline.

    Result contains the last good poll before the router went lame.
    """

    __slots__ = ("future",)

    def __init__(
        self, host: _UbusHostOutcome, future: asyncio.Future[ClientView]
    ) -> None:
        super().__init__(host.host, host.result)
        self.future = future

    def delamify_if_possibly(
        self,
    ) -> _UbusHostLame | _UbusHostUnpolled | _UbusHostFailed:
        # By the time this is called, it is too late to merge any
        # successful results into the view, so we discard the view.
        # Doing otherwise opens a gap whereby presence data points
        # would not retrigger the recomputation of the notify
        # deadline for signals updated.
        # TL;DR: we don't accept even useful outcomes when outside
        # the poll deadline — it'd be an invariant-breaking action.
        # The settled poll's own outcome decides the router's: a late
        # failure keeps its failure, and is deprioritized and excluded
        # from presence with every other failure; a late success goes
        # unpolled, as nothing is wrong with it, its poll merely
        # finished late, and its retained view keeps feeding presence
        # under the keep-home window.
        if not self.future.done():
            return self
        if self.future.cancelled():
            return _UbusHostFailed(self, asyncio.CancelledError())
        if (exc := self.future.exception()) is not None:
            return _UbusHostFailed(self, exc)
        _LOGGER.error(
            "Router %s is slow: its poll settled after the deadline",
            self.host.host,
        )
        return _UbusHostUnpolled(self)


# The order a tick polls its routers: the unpolled first, so a fixed
# host order cannot starve the routers a stalled queue keeps behind
# the cap, then the answered, the failed, and last the lame, whose
# previous poll still holds a shared executor worker. Within a class
# the stalest view goes first, so a capacity deficit is shared fairly
# instead of going to the hosts that happen to sort first.
_OUTCOME_ORDER = {
    _UbusHostUnpolled: 0,
    _UbusHostSucceeded: 1,
    _UbusHostFailed: 2,
    _UbusHostLame: 3,
}


class _PollQueue:
    """Run a tick's router polls, bounded, against the tick's deadline.

    The coordinator submits its outcomes in the order it wants them
    polled and gets every one back: a poll which settles before the
    deadline comes back as its result or failure, a poll still
    running at the deadline comes back as lame holding its running
    future, and an outcome which never got a poll slot comes back as
    it was. At most `concurrency` of the tick's own polls run at
    once; the coordinator subtracts the still-running lame polls from
    MAX_CONCURRENT_POLLS before submitting, so a host is never polled
    twice in parallel, and its stale worker holds no slot of the
    tick's.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        outcomes: Sequence[_UbusHostOutcome],
        deadline: float,
        concurrency: int,
    ) -> None:
        self._hass = hass
        self._queued: deque[_UbusHostOutcome] = deque(outcomes)
        self._inflight: dict[
            asyncio.Task[ClientView],
            tuple[_UbusHostOutcome, asyncio.Future[ClientView]],
        ] = {}
        self._lame: list[_UbusHostOutcome] = []
        self._deadline = deadline
        self._concurrency = concurrency

    def _feed(self) -> None:
        """Start the next queued polls while slots are free."""
        loop = self._hass.loop
        while self._queued and len(self._inflight) < self._concurrency:
            if self._deadline - loop.time() <= 0:
                # A poll started now cannot settle before the
                # deadline; the rest comes back as it was.
                return
            outcome = self._queued.popleft()
            if isinstance(outcome, _UbusHostLame) and not outcome.future.done():
                # The host's previous poll still runs in the executor
                # and holds the host's session and lease state, so
                # this tick cannot start a second one: the host goes
                # lame again, and the worker's slot is already
                # counted against the cap.
                self._lame.append(outcome)
                continue

            # Each poll budgets its blocking calls against its own
            # deadline, two seconds inside the tick's, so a poll can
            # settle before the tick's deadline even when it starts late.
            deadline = dt_util.utcnow() + REQUEST_TIMEOUT - timedelta(seconds=2)

            def _settled_poll(host: _UbusHost, deadline: datetime) -> ClientView:
                """Fetch one router's client view, stamped per client.

                The per-client timestamps are captured when each interface is read,
                as a slow later interface must not stretch the earlier sightings.
                """
                return host.poll(deadline)

            poll = self._hass.async_add_executor_job(
                _settled_poll, outcome.host, deadline
            )

            # A poll which goes lame is never awaited again, so a
            # cancelled tick would leave its failure unreported
            # without this.
            def _poll_exception_retrieved(poll: asyncio.Future) -> None:
                """Mark a finished poll's exception as retrieved.

                A poll whose router is removed or reconfigured while it runs is never
                awaited again; without this its failure would be logged as an unhandled
                exception.
                """
                with contextlib.suppress(asyncio.CancelledError):
                    poll.exception()

            poll.add_done_callback(_poll_exception_retrieved)
            self._inflight[asyncio.create_task(self._awaited(poll))] = (
                outcome,
                poll,
            )

    async def _awaited(self, poll: asyncio.Future[ClientView]) -> ClientView:
        """Await one poll until the tick's deadline."""
        remaining = self._deadline - self._hass.loop.time()
        if remaining <= 0:
            raise TimeoutError
        return await asyncio.wait_for(asyncio.shield(poll), remaining)

    def _settled(
        self,
        outcome: _UbusHostOutcome,
        poll: asyncio.Future[ClientView],
        task: asyncio.Task[ClientView],
    ) -> _UbusHostOutcome:
        """Classify a settled wait, as the poll's own future decides.

        The deadline wait may time out while the poll settles the
        same instant, so only the poll's own future decides: a poll
        which outlived the deadline goes lame with its running
        future, and is not polled again until it settles.
        """
        with contextlib.suppress(asyncio.CancelledError):
            task.exception()
        if not poll.done():
            return _UbusHostLame(outcome, poll)
        if poll.cancelled():
            return _UbusHostFailed(outcome, asyncio.CancelledError())
        if (exc := poll.exception()) is not None:
            return _UbusHostFailed(outcome, exc)
        return _UbusHostSucceeded(outcome, poll.result())

    def __aiter__(self) -> AsyncIterator[_UbusHostOutcome]:
        """Iterate the outcomes as the polls settle, the rest at the end."""
        return self._pump()

    async def _pump(self) -> AsyncIterator[_UbusHostOutcome]:
        self._feed()
        try:
            while self._inflight:
                done, _ = await asyncio.wait(
                    set(self._inflight), return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    outcome, poll = self._inflight.pop(task)
                    yield self._settled(outcome, poll, task)
                    self._feed()
            # Every poll the tick started has come back; the rest
            # never got a slot, and comes back as it was: a stale
            # result counts as unpolled, a still-running poll stays
            # lame.
            while self._queued:
                outcome = self._queued.popleft()
                if not isinstance(outcome, _UbusHostLame):
                    outcome = _UbusHostUnpolled(outcome)
                yield outcome
            for outcome in self._lame:
                yield outcome
        finally:
            # The tick is done or cancelled, so the deadline waits are
            # abandoned; the polls they shield keep running to their
            # own request timeouts, and their failures are retrieved
            # by the done callbacks.
            inflight = list(self._inflight)
            for task in inflight:
                task.cancel()
            if inflight:
                await asyncio.gather(*inflight, return_exceptions=True)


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
        # The signature last published to the trackers; the first
        # signal always dispatches.
        self._last_signature: tuple | None = None
        self._expiry_handle: asyncio.TimerHandle | None = None
        self._abandoned_but_still_running_lame_outcomes: list[_UbusHostLame] = []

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

    def _compute_presence(self) -> ClientPresence:
        """Sum the client views of the polled hosts, into one presence.

        The routers report MACs in whatever case they keep, so the
        presence is keyed by lowercase MAC, as the trackers are.
        Failed hosts feed nothing, as their retained views are
        unverifiable; unpolled and lame hosts keep feeding theirs, so
        a host's staleness is bounded by the keep-home window, not by
        the tick that last polled it.
        """
        complete = bool(self._outcome_by_subentry) and all(
            isinstance(outcome, _UbusHostSucceeded)
            for outcome in self._outcome_by_subentry.values()
        )
        presence = ClientPresence(complete)
        for outcome in self._outcome_by_subentry.values():
            if not isinstance(outcome, _UbusHostSucceeded):
                continue
            result = outcome.result
            if result is None:
                continue
            for mac, stamp in result.items():
                presence.setdefault(mac.lower(), {})[outcome.host.subentry_id] = stamp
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

        The polls run bounded against the tick's deadline, so a router
        that hangs holds up no other router's sighting, and the tick
        itself cannot run past the poll interval. A poll which outlives
        the deadline keeps running in the executor, and its host is not
        polled again until it settles, or its late result would race a
        fresh poll on the host's session and lease state.

        The outcomes are published once, when every poll has come back,
        as a subentry added, removed or rehosted mid-tick must not leave
        a stale or orphaned outcome behind.
        """
        outcomes = self._reconcile_outcomes(dict(self._outcome_by_subentry))
        if not outcomes:
            # No routers configured; nothing to fetch, and the clients
            # lose every stamp, as no router monitors them anymore.
            self._outcome_by_subentry = outcomes
            return ClientPresence()

        poll_order = sorted(
            outcomes.values(),
            key=lambda outcome: (
                _OUTCOME_ORDER[type(outcome)],
                outcome.newest_sighting(),
                outcome.host.subentry_id,
            ),
        )

        # Count still-running lame outcomes, even ones deleted in the past.
        lame_count = sum(isinstance(o, _UbusHostLame) for o in poll_order) + len(
            self._abandoned_but_still_running_lame_outcomes
        )
        poll_concurrency = max(0, MAX_CONCURRENT_POLLS - lame_count)

        if poll_concurrency:
            queue = _PollQueue(
                self.hass,
                poll_order,
                self.hass.loop.time() + REQUEST_TIMEOUT.total_seconds(),
                poll_concurrency,
            )

            async for outcome in queue:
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
                elif isinstance(outcome, _UbusHostLame):
                    if not isinstance(old_outcome, _UbusHostLame):
                        _LOGGER.error(
                            "Router %s did not finish updating", outcome.host.host
                        )
                elif isinstance(outcome, _UbusHostSucceeded):
                    self._async_delete_credentials_issue(outcome.host.subentry_id)
                    if not isinstance(old_outcome, _UbusHostSucceeded):
                        _LOGGER.info("Router %s is reachable", outcome.host.host)

                outcomes[outcome.host.subentry_id] = outcome
        else:
            # No budget for running more polls, so all routers that would have
            # been polled (due to not being lame) become unpolled.
            for subentry_id, outcome in outcomes.items():
                if not isinstance(outcome, _UbusHostLame):
                    outcomes[subentry_id] = _UbusHostUnpolled(outcome)
            _LOGGER.error(
                "%d routers did not finish updating last round, so this update round is skipped",
                lame_count,
            )

        # A subentry may have been added, removed or rehosted while the
        # tick polled; reconcile against the live subentries before
        # publishing.
        self._outcome_by_subentry = self._reconcile_outcomes(outcomes)
        self._prune_stale_sightings()
        return self._compute_presence()

    def _reconcile_outcomes(
        self, outcomes: dict[str, _UbusHostOutcome]
    ) -> dict[str, _UbusHostOutcome]:
        """Align a set of outcomes with the entry's subentries.

        Drops the state of gone routers, releasing their credential
        issues, adds an unpolled outcome for each new router, and
        replaces the host of a router whose data changed, potentially
        clearing the router's sightings (if the CONF_HOST changed); a
        still-running poll keeps its future, and a poll which has since
        settled goes failed with its failure, or unpolled if it
        succeeded, its late result discarded either way.
        """
        subentries = self.config_entry.subentries
        for subentry_id in list(outcomes):
            if subentry_id not in subentries:
                maybe_lame = outcomes.pop(subentry_id)
                if (
                    isinstance(maybe_lame, _UbusHostLame)
                    and not maybe_lame.future.done()
                ):
                    self._abandoned_but_still_running_lame_outcomes.append(maybe_lame)
                self._async_delete_credentials_issue(subentry_id)

        # Figure out if router config changed, then adapt.
        for subentry_id, subentry in subentries.items():
            outcome = outcomes.get(subentry_id)
            if outcome is None:
                # New router!  Let's add it.
                outcomes[subentry_id] = _UbusHostUnpolled(
                    _UbusHostOutcome.fresh_from_host(_UbusHost(subentry))
                )
            elif subentry_signature(subentry) != outcome.host.signature:
                # New router config!
                outcomes[subentry_id] = outcome.replace_host(_UbusHost(subentry))
                self._async_delete_credentials_issue(subentry_id)

        # Restore routers that were lame and their poll finished finally.
        for subentry_id, outcome in outcomes.items():
            if isinstance(outcome, _UbusHostLame):
                outcomes[subentry_id] = outcome.delamify_if_possibly()

        # Clean up deleted lame outcomes that finished.
        self._abandoned_but_still_running_lame_outcomes = [
            outcome
            for outcome in self._abandoned_but_still_running_lame_outcomes
            if not outcome.future.done()
        ]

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
        signature, so a deadline whose change it already reflects sends
        nothing.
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
    def async_signal_clients_updated(self) -> None:
        """Signal the trackers when the presence, health or options changed.

        The signal names the clients whose presence entry changed, so a
        settled router leaves the other clients' trackers and the
        discovery scans quiet; a router-health, subentry or options
        change affects every client and signals all of them.
        """
        signature = self._signature()
        if signature == self._last_signature:
            return
        changed: set[str] | None = None
        if (
            self._last_signature is not None
            and signature[1:] == self._last_signature[1:]
        ):
            last_home = {mac: rest for mac, *rest in self._last_signature[0]}
            home = {mac: rest for mac, *rest in signature[0]}
            changed = {
                mac
                for mac in set(home) | set(last_home)
                if home.get(mac) != last_home.get(mac)
            }
        self._last_signature = signature
        async_dispatcher_send(self.hass, SIGNAL_CLIENTS_UPDATED, changed)

    def _signature(self) -> tuple:
        """Return a signature of the presence, router health and setup."""
        presence = self.data_or_none or ClientPresence()
        home: list[tuple[str, str | None, str | None, bool]] = []
        for mac in presence:
            if (latest := presence.latest_stamp(mac, self.consider_home())) is None:
                home.append((mac, None, None, False))
            else:
                subentry_id, _ = latest
                # The reporting router and the resolved hostname, so a
                # client roaming or a hostname learned by another router
                # signals even when the tracker state is unchanged.
                home.append(
                    (
                        mac,
                        subentry_id,
                        presence.known_hostname(mac),
                        True,
                    )
                )
        return (
            tuple(sorted(home)),
            tuple(
                sorted(
                    (
                        subentry_id,
                        isinstance(outcome, _UbusHostSucceeded),
                    )
                    for subentry_id, outcome in self._outcome_by_subentry.items()
                )
            ),
            self._signature_from_subentries(),
            self.consider_home(),
        )

    def consider_home(self) -> timedelta:
        """Return the configured keep-home window, defaulting to the standard one."""
        seconds = self.config_entry.options.get(CONF_CONSIDER_HOME)
        if seconds is None:
            return DEFAULT_CONSIDER_HOME
        return timedelta(seconds=seconds)
