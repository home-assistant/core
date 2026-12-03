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

from .const import API_DELAY, DOMAIN, SCAN_INTERVAL_SEC, WRITE_STATES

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
    ) -> None:
        """Initialize the coordinator."""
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
        # The write state of an AC outlives this coordinator on purpose: see
        # ElectraWriteState.
        self._write_states: dict[str, ElectraWriteState] = hass.data.setdefault(
            WRITE_STATES, {}
        )
        for mac, state in self._write_states.items():
            # The devices this coordinator was built from were fetched while the
            # window of that write may still have been open, so what they carry
            # can be the state from before it landed. The next command of such
            # an AC reconciles before it is built on them, whether or not the
            # write's answer arrived.
            if mac in self._device_by_mac and state.skip_until > time.monotonic():
                state.uncertain_until = max(state.uncertain_until, state.skip_until)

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
        asked about unresolved, which is what the caller acts on.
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

        # The API keeps serving the state from before a write for a few
        # seconds, so the window that write opened is waited out. Fetching
        # inside it reads the pre-write state, and the command would resend it
        # and undo a change the cloud had accepted.
        if (until := state.uncertain_until) > time.monotonic():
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

        state.uncertain_until = 0.0
        # Nothing left for the pause to hide.
        state.skip_until = 0.0
        # The entities have not seen what this fetch brought in.
        self.async_update_listeners()

    def async_command_sent(self, mac: str) -> None:
        """Keep the state a command just set, as the API lags behind it."""
        self._write_state(mac).skip_until = time.monotonic() + API_DELAY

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
                if state.uncertain_until:
                    # The write that went out without an answer may have landed,
                    # so what the device carries is not what this command may be
                    # built on.
                    await self._async_reconcile(mac)

                yield
        finally:
            state.busy -= 1
