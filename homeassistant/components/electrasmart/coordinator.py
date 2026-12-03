"""Coordinator for the Electra Air Conditioner integration."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import time
from typing import override

from electrasmart.api import ElectraAPI, ElectraApiError
from electrasmart.device import ElectraAirConditioner

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util.hass_dict import HassKey

from .const import API_DELAY, DOMAIN, SCAN_INTERVAL_SEC

_LOGGER = logging.getLogger(__name__)

type ElectraSmartConfigEntry = ConfigEntry[ElectraSmartCoordinator]


@dataclass
class ElectraWriteState:
    """What the integration knows about the write of a single AC.

    The AC outlives the coordinator that talks to it: an entry reloaded in the
    middle of a command builds a new coordinator and a new entity while the
    command of the previous one is still on its way, and both write the whole
    operation state of the same AC. So everything a command needs to know about
    that AC is kept here, on ``hass.data``, rather than on the coordinator that
    happened to be live when the command started.
    """

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """Serializes the writes to this AC, and the polls against them."""

    busy: int = 0
    """How many commands of this AC are queued or running."""

    skip_until: float = 0.0
    """The monotonic time until which the API still serves the state from
    before a write, so a poll would read and publish the state that write
    replaced."""

    uncertain_until: float = 0.0
    """The monotonic time a write whose answer never came may still land;
    nothing builds on the device until the cloud is asked what it holds."""

    written_at: float = 0.0
    """The monotonic time a write of this AC went out, so a snapshot of its
    devices taken since then cannot be assumed to be the state it left."""


WRITE_STATES: HassKey[dict[str, dict[str, ElectraWriteState]]] = HassKey(
    f"{DOMAIN}_write_states"
)


def async_forget_write_states(hass: HomeAssistant, entry_id: str) -> None:
    """Drop the write state of an entry that will not be loaded again.

    A reload has to keep it - the locks and the markers it holds are what one
    of its commands still waiting on needs - while an entry that is gone for
    good takes its ACs with it and leaves nothing for them to outlive.
    """
    states = hass.data.get(WRITE_STATES)
    if states is None:
        return

    states.pop(entry_id, None)
    if not states:
        hass.data.pop(WRITE_STATES, None)


class ElectraSmartCoordinator(DataUpdateCoordinator[None]):
    """Poll the telemetry of every AC on the account.

    The library keeps the fetched state on the device objects themselves, so
    the coordinator fetches the telemetry and the entities read their state
    from the device they belong to.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ElectraSmartConfigEntry,
        api: ElectraAPI,
        devices_fetched_at: float,
    ) -> None:
        """Initialize the coordinator.

        ``devices_fetched_at`` is when the setup fetch of the devices it was
        built from started: a write that went out since then, or that was still
        on its way, may not be in what they carry.
        """
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SEC),
        )
        self.api = api
        self._consecutive_failures: dict[str, int] = {}
        self._device_by_mac: dict[str, ElectraAirConditioner] = {
            device.mac: device for device in api.devices
        }
        self._confirmed_macs: set[str] = set()
        # The ACs whose devices this coordinator holds may not be current.
        self._unreconciled_macs: set[str] = set()
        self._write_states: dict[str, ElectraWriteState] = hass.data.setdefault(
            WRITE_STATES, {}
        ).setdefault(config_entry.entry_id, {})
        # A device that is no longer on the account cannot have carried a write
        # into this snapshot, so its state is not kept for the next reload -
        # unless it still has something the next snapshot must be checked
        # against: a command in flight, a write whose fate is unknown, or the
        # window of one that was accepted. Dropping those hands a device that
        # comes back a fresh lock beside the write they describe.
        for mac in self._write_states.keys() - self._device_by_mac.keys():
            state = self._write_states[mac]
            if not (
                state.busy
                or state.uncertain_until
                or state.skip_until > time.monotonic()
            ):
                del self._write_states[mac]

        for mac, state in self._write_states.items():
            # A write of that AC whose window had not ended when the devices
            # were fetched can be missing from what they carry, and one still on
            # its way here may land after them: either way the first command of
            # that AC reads the cloud back before building on the snapshot.
            if mac in self._device_by_mac and (
                state.busy
                or (
                    state.written_at
                    and state.written_at + API_DELAY > devices_fetched_at
                )
            ):
                self._unreconciled_macs.add(mac)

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

        An AC with a command outstanding is skipped for the cycle rather than
        waited for, and the pause a command leaves behind is re-checked under
        the lock, so neither a slow write nor telemetry the cloud served before
        one can hold up the other units or land after it.
        """
        if self._write_state(device.mac).busy:
            return

        async with self.command_lock(device.mac):
            if time.monotonic() < self._write_state(device.mac).skip_until:
                return

            await self._async_fetch_now(device)

    async def _async_fetch_now(self, device: ElectraAirConditioner) -> None:
        """Ask the cloud for the telemetry of a single AC and remember it.

        A fetch that fails is logged and counted rather than raised: the poll
        keeps the last known state, and a read-back leaves the write it was
        asked about unresolved, which is what the caller acts on. An answer the
        cloud gave IS its state for that AC - a write it accepted is in it, once
        the window that keeps serving the old one has passed - so it is taken as
        the answer even when the AC itself has not reported since.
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
        self._resolve_uncertain(device.mac)

    def _resolve_uncertain(self, mac: str) -> None:
        """Take a fetch that answered after a write's window as its answer.

        A poll only reaches this AC once that window has passed, so what it read
        is the state the cloud serves after the write: the write needs no
        separate read-back, and the pause has nothing left to hide.
        """
        state = self._write_state(mac)
        if not state.uncertain_until or time.monotonic() < state.uncertain_until:
            return

        state.uncertain_until = 0.0
        state.skip_until = 0.0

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

    def async_command_uncertain(self, device: ElectraAirConditioner) -> None:
        """Remember that a write went out without a definite answer.

        The cloud can apply a write whose answer was lost, so what the device
        object carries is not the state to build the next command on: the AC is
        fetched again before that command is written, once the API has stopped
        serving the state from before the write. The polls are paused for that
        same window, because until it ends the cloud reports the state from
        before the write and a poll would publish it over a change that landed.
        """
        state = self._write_state(device.mac)
        until = time.monotonic() + API_DELAY
        state.uncertain_until = until
        state.skip_until = until
        state.written_at = time.monotonic()
        # This coordinator's device is the one that went out unconfirmed, so
        # only a fetch of it answers the write - another one clears the shared
        # marker without refreshing this device.
        self._unreconciled_macs.add(device.mac)

    async def _async_reconcile(self, mac: str) -> None:
        """Take the state the cloud reports for an AC with an unknown write.

        The marker stays until the cloud has answered: a fetch that fails
        leaves the write unresolved and the command that asked for it is
        aborted, rather than one built on a state nobody confirmed.
        """
        # The device of the coordinator that runs the command, which is the one
        # the reload the write may have outlived brought in.
        device = self._device_by_mac[mac]
        state = self._write_state(mac)

        # The API serves the state from before a write until that window ends,
        # and a write that outlived this coordinator's reload arms it late, so
        # the deadline is whichever of the two runs later.
        until = max(state.uncertain_until, state.skip_until)
        if until > time.monotonic():
            await asyncio.sleep(until - time.monotonic())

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

        # The write is answered, and the fetch above is the one that made this
        # coordinator's device current. Nothing left for the pause to hide.
        state.uncertain_until = 0.0
        state.skip_until = 0.0
        # The entities have not seen what this fetch brought in.
        self.async_update_listeners()

    def async_command_sent(self, mac: str) -> None:
        """Keep the state a command just set, as the API lags behind it."""
        state = self._write_state(mac)
        state.skip_until = time.monotonic() + API_DELAY
        state.written_at = time.monotonic()

    def command_lock(self, mac: str) -> asyncio.Lock:
        """Return the lock that serializes the writes to a single AC.

        Every platform writes through the same device object and a write
        carries the whole operation state, and the library puts the state it
        holds back when the cloud refuses one, so a command has to run its
        change, its write and whatever the answer brings with it before the next
        command touches the device. The lock lives on ``hass.data`` rather than
        on this object, so the entry that comes out of a reload queues behind a
        command the coordinator the reload replaced still has in flight.
        """
        return self._write_state(mac).lock

    def async_command_changed(self, mac: str) -> None:
        """Forget the confirmation of the AC a command is about to change.

        The device carries the value the command set, which the cloud has not
        accepted, so a refresh still on its way must not publish it. Called
        after the change and before the write, so a command that changes nothing
        leaves the confirmation alone.
        """
        self._confirmed_macs.discard(mac)

    @asynccontextmanager
    async def async_command(self, mac: str) -> AsyncIterator[None]:
        """Run a command of a single AC as one operation against its polls.

        The AC is counted busy before the lock is queued for, so a poll never
        waits behind a command that has not taken the lock yet and stays busy
        while another command of the same AC is queued or running behind it.
        """
        state = self._write_state(mac)
        state.busy += 1
        try:
            async with self.command_lock(mac):
                if state.uncertain_until or mac in self._unreconciled_macs:
                    # The write that went out without an answer may have landed,
                    # or the devices this coordinator holds were fetched while
                    # one was still on its way, so what they carry is not what
                    # this command may be built on.
                    await self._async_reconcile(mac)

                yield
        finally:
            state.busy -= 1
