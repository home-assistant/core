"""Coordinator for the Electra Air Conditioner integration."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import override

from electrasmart.api import ElectraAPI, ElectraApiError, WriteRegistry
from electrasmart.device import ElectraAirConditioner

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, SCAN_INTERVAL_SEC

_LOGGER = logging.getLogger(__name__)

type ElectraSmartConfigEntry = ConfigEntry[ElectraSmartCoordinator]


@dataclass
class ElectraWriteState:
    """What the integration keeps about the commands of a single AC.

    The AC outlives the coordinator that talks to it: an entry reloaded in the
    middle of a command builds a new coordinator and a new entity while the
    command of the previous one is still on its way, and both write the whole
    operation state of the same AC. So the lock a command of that AC queues on
    is kept here, on ``hass.data``, rather than on the coordinator that happened
    to be live when the command started.

    What became of a write, and whether the state the API serves has caught up
    with it, is the library's to say - the ``WriteRegistry`` of the account - so
    none of that is kept here.
    """

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """Serializes the writes to this AC, and the polls against them."""

    busy: int = 0
    """How many commands of this AC are queued or running."""

    idle: asyncio.Event = field(default_factory=asyncio.Event)
    """Set while no command of this AC is queued or running - see ``busy``."""


@dataclass
class ElectraEntryState:
    """What the integration keeps for one entry, and shares with its reloads.

    Both halves outlive the objects that use them - a command of the coordinator
    a reload replaced is written through this account's registry and queues on
    this AC's lock - and both are dropped when the entry is gone for good, so
    one object holds them.
    """

    registry: WriteRegistry = field(default_factory=WriteRegistry)
    """What became of the writes of this account - the library's record."""

    writes: dict[str, ElectraWriteState] = field(default_factory=dict)
    """The command state of each AC, by MAC."""

    holders: set[str] = field(default_factory=set)
    """The entries loaded on this account's state - the one loaded, and any that
    took it over while the one before it was still settling. An account's state
    is kept while any of them holds it, and dropped by the last one to leave."""

    device_ids: set[str] = field(default_factory=set)
    """The devices the account last reported, by id. A cleanup that wonders
    whether the writes of a load that is over have settled asks the registry
    about these - the registry answers per device, and the coordinator that
    fetched them is dropped before the state is."""

    closing: set[str] = field(default_factory=set)
    """The entries being forgotten, whose commands are refused - by entry, so
    that an account loaded again while an older entry settles runs its own."""

    live: ElectraSmartCoordinator | None = None
    """The coordinator the entry is loaded with - the one that holds the devices
    the entities read, and whose snapshot the marks below are about."""

    def mark_unreconciled(self, mac: str) -> None:
        """Say the snapshot the live coordinator holds may be missing a write.

        The command that writes is not necessarily one of the coordinator that
        holds those devices: a coordinator a reload replaced writes through the
        same account, and what it leaves behind is a write the snapshot the live
        one fetched can predate. Marking it is what makes its next command read
        the cloud back before it is built on that snapshot.
        """
        if self.live is not None:
            self.live.mark_unreconciled(mac)


ENTRY_STATES: HassKey[dict[str, ElectraEntryState]] = HassKey(f"{DOMAIN}_entry_states")


def _account_key(entry: ElectraSmartConfigEntry) -> str:
    """Return what the state of an account is kept under.

    The account rather than the entry, because Home Assistant removes an entry
    before it awaits ``async_remove_entry()``: the same account can be loaded
    again while the entry before it is still settling its writes. Keyed by entry
    the two would hold a lock and a registry each, and the writes of one AC
    would race through both.
    """
    return entry.unique_id or entry.entry_id


def _loaded_again(entry_state: ElectraEntryState, entry_id: str) -> bool:
    """Whether an entry other than this one holds the account's state."""
    return bool(entry_state.holders - {entry_id})


def _drop_account_state(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry, entry_state: ElectraEntryState
) -> None:
    """Drop the state of an account, which nothing holds any more.

    The coordinator it was loaded with is dropped first: what a coordinator
    holds - its client, the devices it fetched - is what the entities of a
    setup that is over reach through, and one still pointing at them would let a
    service call write through locks and a registry that the setup which follows
    does not share.
    """
    registry = entry_state.registry
    if any(state.busy for state in entry_state.writes.values()) or any(
        not registry.is_settled(device_id) for device_id in entry_state.device_ids
    ):
        # A command of a load that is over is still running on these locks, or a
        # write of it is still on its way - or the API is still serving the state
        # from before one - and a lock or a registry built in their place would
        # let that write land beside a newer one. The state is kept for the
        # cleanup that finds it quiet: an unload cancelled while it waited for
        # the writes it was settling leaves them running, and the next unload
        # settles them and drops this.
        return

    entry_state.live = None
    states = hass.data.get(ENTRY_STATES, {})
    states.pop(_account_key(entry), None)
    if not states:
        hass.data.pop(ENTRY_STATES, None)


def release_account_state(hass: HomeAssistant, entry: ElectraSmartConfigEntry) -> None:
    """Say an entry holds its account's state no longer.

    A setup that does not finish holds nothing, and the state goes with the last
    entry holding it - a cancelled cleanup keeps it, because the commands it was
    waiting for are still running on it.
    """
    entry_state = hass.data.get(ENTRY_STATES, {}).get(_account_key(entry))
    if entry_state is not None:
        entry_state.holders.discard(entry.entry_id)
        if not entry_state.holders:
            _drop_account_state(hass, entry, entry_state)


def forget_live(hass: HomeAssistant, entry: ElectraSmartConfigEntry) -> None:
    """Drop the coordinator an entry was loaded with, keeping its state.

    A reload keeps the registry and the command locks - a command of the
    coordinator that is gone is still on them - but not the coordinator itself:
    the client, its credentials and the devices it fetched are what an unloaded
    coordinator holds, and a setup that fails would leave them here for good.
    A command of a coordinator that is not the live one reconciles before it
    writes, so it does not need the reference either.

    Only the coordinator of this entry is dropped, and not the live one of the
    state they share: the account can be loaded again while this entry settles,
    and what the entry that took it over is loaded with is not this.
    """
    state = hass.data.get(ENTRY_STATES, {}).get(_account_key(entry))
    if (
        state is not None
        and state.live is not None
        and state.live.config_entry.entry_id == entry.entry_id
    ):
        state.live = None


def async_entry_state(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> ElectraEntryState:
    """Return the state of an account, kept across its reloads.

    An entry reloaded in the middle of a write builds a client of its own and
    hands it this registry, so the client that follows answers for the write the
    one it replaced sent, and it queues on the same locks. So does an account
    removed and added again: the entry before it settles its writes through the
    same registry, and the two queue on the same locks rather than racing. An
    account that is gone for good takes it all with it - see
    ``async_forget_entry()``.
    """
    state = hass.data.setdefault(ENTRY_STATES, {}).setdefault(
        _account_key(entry), ElectraEntryState()
    )
    # Held before this returns: a setup awaits the account before it builds a
    # coordinator, and an entry removed while that runs would find nothing live
    # on the state and drop what the client this setup is building already
    # holds.
    state.holders.add(entry.entry_id)
    return state


async def async_forget_entry(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> None:
    """Settle what an entry still has in flight, then drop what it kept.

    Unloading the platforms does not stop a command that is already running, and
    a lock or a registry built in its place would let that command's write land
    after a newer one - so the commands are waited for, and what they wrote is
    settled: every write is answered, and the state the API serves is given the
    lag it keeps serving the state from before them for. An entry enabled again
    after this reads the state every write left behind.

    What it kept is dropped only once no other entry is on it: the account can
    be loaded again while this settles, and the entry that took it over holds
    the locks and the registry this one's writes are still on.
    """
    states = hass.data.get(ENTRY_STATES, {})
    entry_state = states.get(_account_key(entry))
    if entry_state is None:
        return

    # Nothing of this entry enters while this runs. An account loaded again
    # while it does is another entry, and its commands are its own.
    entry_state.closing.add(entry.entry_id)

    try:
        while True:
            busy = [state for state in entry_state.writes.values() if state.busy]
            if not busy:
                break

            # The counts, not the locks: a cancelled command is not on one.
            await asyncio.gather(*(state.idle.wait() for state in busy))

        await entry_state.registry.settle_all()
    except asyncio.CancelledError:
        entry_state.closing.discard(entry.entry_id)
        entry_state.holders.discard(entry.entry_id)
        # The commands this was waiting for are still running, and a lock or a
        # registry dropped here is one an account loaded again would not share.
        # The state stays for the setup that follows to settle through it, and
        # for the cleanup that completes to drop.
        #
        # The cancellation is not raised on: Home Assistant resets the state of
        # an entry whose unload raises only for an ``Exception``, so one left
        # mid-unload stays at ``UNLOAD_IN_PROGRESS`` with no way to be loaded
        # from it. The unload completes instead, and what this kept is on the
        # state the setup that follows settles through.
        return

    entry_state.closing.discard(entry.entry_id)

    if _loaded_again(entry_state, entry.entry_id):
        # The account was loaded again while this settled, and that entry is on
        # this state: dropping it would leave the two with a lock each for the
        # same AC. This entry is not one of its holders any more - leaving it
        # there would have the cleanup of the entry that took it over see
        # another owner, and never drop what nothing holds.
        entry_state.holders.discard(entry.entry_id)
        return

    entry_state.holders.discard(entry.entry_id)
    _drop_account_state(hass, entry, entry_state)


class ElectraSmartCoordinator(DataUpdateCoordinator[None]):
    """Poll the telemetry of every AC on the account.

    The library keeps the fetched state on the device objects themselves, so
    the coordinator fetches the telemetry and the entities read their state
    from the device they belong to.
    """

    config_entry: ElectraSmartConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ElectraSmartConfigEntry,
        api: ElectraAPI,
        read_at: float,
    ) -> None:
        """Initialize the coordinator.

        ``read_at`` is the moment the devices were fetched, on the clock
        ``time.monotonic()`` reads: the library is asked whether the state it
        served then already had every write of a device applied.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SEC),
        )
        self.api = api
        self._entry_state = async_entry_state(hass, config_entry)
        # The entry holds the devices the entities read through this one, so the
        # marks of a write that goes out elsewhere belong to it.
        self._entry_state.live = self
        self._consecutive_failures: dict[str, int] = {}
        self._device_by_mac: dict[str, ElectraAirConditioner] = {
            device.mac: device for device in api.devices
        }
        # What a cleanup asks the registry about: the registry answers per
        # device, and this coordinator is dropped before the state is. The ids
        # are added to rather than replaced: an AC this setup no longer reports
        # can still have a write of an earlier setup on its lock, and a cleanup
        # that no longer asks about it would drop the registry that write is on.
        self._entry_state.device_ids |= {
            device.id for device in self._device_by_mac.values()
        }
        self._confirmed_macs: set[str] = set()
        self._write_states = self._entry_state.writes
        self._read_at = read_at
        # The state these devices carry may be missing a write: one the library
        # has not applied to what it served when they were fetched, or one a
        # queued or running command has not written yet. Both are marked, so the
        # next command reads the cloud back before it is built on them.
        self._unreconciled_macs: set[str] = {
            mac
            for mac, device in self._device_by_mac.items()
            if not api.state_is_settled(device, since=read_at)
            or self._write_states.get(mac, ElectraWriteState()).busy
        }
        # A device the account no longer reports cannot have carried a write
        # into this snapshot, so its state is dropped - unless a command of it
        # is still queued or running, which needs the lock it holds.
        for mac in self._write_states.keys() - self._device_by_mac.keys():
            if not self._write_states[mac].busy:
                del self._write_states[mac]

    def _write_state(self, mac: str) -> ElectraWriteState:
        """Return the write state of an AC, shared with the reloads of this entry."""
        return self._write_states.setdefault(mac, ElectraWriteState())

    @override
    async def _async_update_data(self) -> None:
        """Fetch the state of every AC.

        A failed poll keeps the last known state instead of marking the
        entities unavailable: this cloud API answers with errors often enough
        that an AC is reported as unavailable only once its telemetry stops
        arriving for UNAVAILABLE_THRESH_SEC.
        """
        # Only the ACs this refresh fetched carry a state the cloud confirmed.
        self._confirmed_macs = set()
        await asyncio.gather(
            *(self._async_fetch_telemetry(device) for device in self.api.devices)
        )

    async def _async_fetch_telemetry(self, device: ElectraAirConditioner) -> None:
        """Fetch the telemetry of a single AC.

        An AC whose lock is held - by a command, or by a refresh that outlived
        the coordinator that started it - is skipped for the cycle rather than
        waited for, and the state of the API is re-checked under the lock, so
        neither a slow write nor telemetry the cloud served before one can hold
        up the other units or land after it.
        """
        state = self._write_state(device.mac)
        if state.busy or state.lock.locked():
            return

        async with state.lock:
            if not self.api.state_is_settled(device):
                # A write of this AC is still on its way, or the API is still
                # serving the state from before one: the AC is left for a later
                # cycle, and not marked - the mark is for a snapshot that may be
                # missing a write, and this one is not built on.
                return

            await self._async_fetch_now(device)

    async def _async_fetch_now(self, device: ElectraAirConditioner) -> None:
        """Ask the cloud for the telemetry of a single AC and remember it.

        A fetch that fails is logged and counted rather than raised: the poll
        keeps the last known state, and a read-back leaves the write it was
        asked about unresolved, which is what the caller acts on. An answer the
        cloud gave IS its state for that AC - a write it accepted is in it, once
        the API has caught up with it - so it is taken as the answer even when
        the AC itself has not reported since.
        """
        try:
            await self.api.get_last_telemtry(device)
        except ElectraApiError as err:
            self._consecutive_failures[device.mac] = (
                self._consecutive_failures.get(device.mac, 0) + 1
            )
            _LOGGER.warning(
                "Failed to get %s (%s) state: %s"
                " (try #%i since last success), keeping the last known state",
                device.name,
                device.mac,
                err,
                self._consecutive_failures[device.mac],
            )
            return

        self._consecutive_failures.pop(device.mac, None)
        self._confirmed_macs.add(device.mac)
        # This fetch is what makes this coordinator's device current.
        self._unreconciled_macs.discard(device.mac)

    def last_refresh_confirmed(self, mac: str) -> bool:
        """Return whether the refresh that just ran confirmed this AC's state.

        An AC is confirmed when the refresh fetched its telemetry and the
        cloud answered. One whose polls are paused, because the API still
        serves the state from before a command, and one whose fetch failed
        both keep the state they already had, which is the state a command
        left behind when the cloud did not accept it. The entities use this to
        decide whether they may publish the state the device object carries.
        """
        return mac in self._confirmed_macs

    def mark_unreconciled(self, mac: str) -> None:
        """Remember that the snapshot this coordinator holds may miss a write.

        Only a fetch this coordinator ran clears the mark: the mark is on the
        device object it holds, and another coordinator's read-back answers for
        its own device rather than for this one.
        """
        self._unreconciled_macs.add(mac)

    def async_command_uncertain(self, device: ElectraAirConditioner) -> None:
        """Remember that a write went out without a definite answer.

        The cloud can apply a write whose answer was lost, so what the device
        object carries is not the state to build the next command on: the AC is
        read back from the cloud before that command is written, once the
        library says the state it serves has caught up with the write.
        """
        # This coordinator's device is the one that went out unconfirmed, so
        # only a fetch of it answers the write - and the write may have changed
        # the AC under the snapshot the live coordinator holds as well.
        self.mark_unreconciled(device.mac)
        self._entry_state.mark_unreconciled(device.mac)

    async def _async_reconcile(self, mac: str) -> None:
        """Take the state the cloud reports for an AC with an unknown write.

        A write whose answer never came may still land, and the library is the
        only one that can say what became of it: the write is settled here - its
        answer waited for, bounded by the session's timeout, and the lag the API
        keeps serving the state from before it for - before the cloud is read,
        so nothing of that write is in flight when the next command is built on
        what the read brought in.
        """
        device = self._device_by_mac[mac]

        # A request that died without an answer may still have reached the cloud
        # - a timeout is not a refusal - so settling reports it just as an
        # answer does.
        try:
            taken = await self.api.settle(device)
        except ElectraApiError as err:
            _LOGGER.debug(
                "Write of %s was never answered by the cloud: %s", device.name, err
            )
        else:
            if taken is not None:
                _LOGGER.debug("Write of %s came back %s", device.name, taken.outcome)

        # A poll's confirmation is not the answer to this fetch, so it goes
        # first.
        self._confirmed_macs.discard(mac)
        await self._async_fetch_now(device)
        if mac not in self._confirmed_macs:
            # The fetch failed: the device still carries an unconfirmed state.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="reconcile_failed",
                translation_placeholders={"name": device.name},
            )

        # The write is settled and the fetch above is the one that made this
        # coordinator's device current. The entities have not seen what it
        # brought in.
        self.async_update_listeners()

    def command_lock(self, mac: str) -> asyncio.Lock:
        """Return the lock that serializes the writes to a single AC.

        A write carries the whole operation state of the AC and the library
        puts the state it holds back when the cloud refuses one, so a command
        has to run its change, its write and whatever the answer brings with it
        before the next command touches the device. The lock lives on
        ``hass.data`` rather than on this object, so the entry that comes out of
        a reload queues behind a command the coordinator the reload replaced
        still has in flight.
        """
        return self._write_state(mac).lock

    def async_command_changed(self, mac: str) -> None:
        """Forget the confirmation of the AC a command is about to change.

        The device carries the value the command set, which the cloud has not
        accepted, so a refresh still on its way must not publish it. Called
        after the change and before the write, so a command that changes nothing
        leaves the confirmation alone.

        A coordinator the entry is no longer loaded with writes the same AC
        through the same account, and the snapshot the live one holds was read
        before this write: it is marked, so that a command of it - or the
        read-back this one schedules when it finishes - reads the cloud back
        rather than trusting what it holds.
        """
        self._confirmed_macs.discard(mac)
        if self._is_replaced():
            self._entry_state.mark_unreconciled(mac)

    def _is_replaced(self) -> bool:
        """Return whether the entry is loaded with another coordinator.

        Also true while none is loaded, when what a coordinator holds are the
        devices of a setup that has ended.
        """
        return self._entry_state.live is not self

    def mode_confirmed_after(
        self, device: ElectraAirConditioner, since: float | None
    ) -> str | None:
        """Return the account's mode for an AC when a write confirmed it later.

        ``since`` is when the mode the caller holds was read, so an answer here
        is one an accepted write confirmed after that moment - the newer of the
        two - and no answer means the mode the caller holds still is.
        """
        return self._entry_state.registry.last_confirmed_mode(device.id, since=since)

    def mode_to_resume_to(self, device: ElectraAirConditioner) -> str | None:
        """Return the mode an AC resumes to, for the entities to store.

        The device carries the mode the cloud last reported for it, and the
        account carries the one its last accepted write confirmed. The library
        orders the two: asked with the moment the cloud reported the mode the
        device holds, it answers the account's only when a write confirmed it
        after that, so what comes back is the newer of them rather than whichever
        the caller happens to hold.

        A device the cloud reports no mode for - an off and idle unit - has the
        account's whatever the moment, because the read reported none to weigh.
        """
        mode = device.get_last_mode()
        if mode is None:
            return self._entry_state.registry.last_confirmed_mode(device.id)

        return (
            self._entry_state.registry.last_confirmed_mode(
                device.id, since=device.current_mode_at
            )
            or mode
        )

    def async_reconcile_after_a_write(self, mac: str) -> None:
        """Read an AC back once a write of another coordinator has landed.

        The write was not this coordinator's, and the entity that ran it is
        gone, so its own publish says nothing: the AC is read back here, as a
        task the command that wrote does not wait for, and the state the write
        left is published for the entities of this coordinator. Without it the
        AC reports the snapshot until the next poll, even though the write the
        service call made was accepted.

        The task belongs to the entry, so an unload cancels a read-back that is
        still queued for the lock or still fetching, rather than leaving it to
        outlive the coordinator and the client it holds.
        """
        self.config_entry.async_create_background_task(
            self.hass,
            self._async_reconcile_after_a_write(mac),
            f"{DOMAIN} reconcile {mac}",
        )

    async def _async_reconcile_after_a_write(self, mac: str) -> None:
        """Read an AC back and publish what it reports.

        Run as a command, so the AC is counted busy while it runs and a poll
        skips it instead of waiting behind the read-back: what matters is that
        the state is published, not the moment it is read at. Nothing here is
        waited for and nothing here raises: a cloud that cannot be read back, an
        AC the account no longer reports, or an entry on its way out leave the
        mark where it was, for the next command to clear by reading the cloud
        back itself.
        """
        if mac not in self._device_by_mac:
            # An AC this coordinator does not hold has nothing to read back, and
            # a command of it would be command state of its own.
            return

        with suppress(HomeAssistantError):
            async with self.async_command(mac):
                pass

    @asynccontextmanager
    async def async_command(self, mac: str) -> AsyncIterator[None]:
        """Run a command of a single AC as one operation against its polls.

        The AC is counted busy before the lock is queued for, so a poll never
        waits behind a command that has not taken the lock yet and stays busy
        while another command of the same AC is queued or running behind it. An
        entry on its way out refuses the command instead: the state this would
        queue on is what its cleanup is dropping. So does a coordinator the
        entry is no longer loaded with: the entity that runs this command is
        gone, and the device it holds was fetched before the live one read its
        own, so the command would be built on what the live one has written
        since. One that began before the replacement finishes normally.
        """
        if (
            self.config_entry.entry_id in self._entry_state.closing
            or self._is_replaced()
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="entry_closing",
            )

        state = self._write_state(mac)
        state.busy += 1
        state.idle.clear()
        try:
            async with self.command_lock(mac):
                if mac in self._unreconciled_macs or self._is_replaced():
                    # The write that went out without an answer may have landed,
                    # the devices this coordinator holds may have been fetched
                    # while one was on its way, or this command may have queued
                    # before the entry was loaded with another coordinator,
                    # whose device has been written since: the cloud is read
                    # back before the command is built on what is held here.
                    await self._async_reconcile(mac)

                yield
        finally:
            state.busy -= 1
            if not state.busy:
                # Taken after the lock this command held was released, so what
                # waits on it waits for the write to have gone out too.
                state.idle.set()

            live = self._entry_state.live
            if live is not None and live is not self:
                # This command may have begun before the entry was loaded with
                # another coordinator and finished after, and its write is
                # answered for by that one: its AC is read back as a task, so
                # what the write left is what the AC reports.
                live.async_reconcile_after_a_write(mac)
