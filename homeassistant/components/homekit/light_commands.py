"""The queue that sends the commands of a light one at a time."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.components.light import LightService
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey

from .const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
    CHAR_SATURATION,
    COLOR_ONLY_CHARS,
    DOMAIN,
)
from .light_reports import LightReports

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

DATA_LIGHT_COMMANDS: HassKey[dict[str, LightCommandSlot]] = HassKey(
    f"{DOMAIN}_light_commands"
)

MAX_ABANDONED_CALLS = 4
CURVE_RETRY_DELAY = 300
LIGHT_COMMAND_WAIT_TIMEOUT = 10

# How long before the next command goes. The call is not cancelled.
LIGHT_CALL_ABANDON_TIMEOUT = 30

# A polled light can confirm a power request late or never.
POWER_CONFIRM_TIMEOUT = 15

# Twice the polling interval of lights: an early curve point relights the light.
CURVE_HOLD_AFTER_OFF = 60

# How long a reloading bridge has to come back for its queue. A bridge that is
# disabled does not, and must not send an old request once it is enabled again.
UNLOADED_QUEUE_LIFETIME = 60


@dataclass
class LightCommand:
    """What a coalesced batch of characteristic writes asks of the light."""

    service: str
    # The bridge that sends it, or its colour when two requests were merged.
    entry_id: str
    # Kept as written: the service data is built when the command is sent.
    char_values: dict[str, Any] = field(default_factory=dict)
    # Whether the colour temperature in char_values is the curve's.
    curve: bool = False
    # What a turn-off reports in the event, which has no characteristics left.
    description: str = ""
    sets_colour: bool = False
    turn_on_token: int | None = None
    turn_off_token: int | None = None
    # Whether it only repeats what was asked before, after a late call.
    repeat: bool = field(default=False, compare=False)

    members: dict[LightCommandSlot, LightCommand] = field(
        default_factory=dict, compare=False, repr=False
    )

    @property
    def curve_only(self) -> bool:
        """Whether the curve's temperature is all the command holds."""
        return self.curve and self.char_values.keys() == {CHAR_COLOR_TEMPERATURE}

    def without_curve(self) -> LightCommand | None:
        """Return what a person asked for in this command, if anything."""
        if not self.curve:
            return replace(self, char_values=dict(self.char_values), members={})
        if self.curve_only:
            return None
        char_values = dict(self.char_values)
        del char_values[CHAR_COLOR_TEMPERATURE]
        return replace(self, char_values=char_values, curve=False, sets_colour=False)


class _ExpiringFlag:
    """A flag that drops by itself when its lifetime is over."""

    def __init__(self, hass: HomeAssistant, lifetime: int) -> None:
        """Create the flag, not set."""
        self._hass = hass
        self._lifetime = lifetime
        self._cancel: CALLBACK_TYPE | None = None
        self._expired = False

    @property
    def expired(self) -> bool:
        """Whether the timer elapsed without confirmation."""
        return self._expired

    def __bool__(self) -> bool:
        """Whether the flag is set."""
        return self._cancel is not None

    @callback
    def set(self) -> None:
        """Set the flag for a whole lifetime from now."""
        self.clear()
        self._cancel = async_call_later(
            self._hass,
            self._lifetime,
            HassJob(self._async_expire, cancel_on_shutdown=True),
        )

    @callback
    def restart(self) -> None:
        """Count the lifetime again, unless the flag was cleared."""
        if self or self._expired:
            self.set()

    @callback
    def clear(self) -> None:
        """Drop the flag now."""
        self._expired = False
        if self._cancel:
            self._cancel()
            self._cancel = None

    @callback
    def _async_expire(self, _now: datetime) -> None:
        self._cancel = None
        self._expired = True


@dataclass
class _Sender:
    """How the accessory of one bridge sends commands to the light."""

    run: Callable[[LightCommand], Coroutine[Any, Any, bool]]
    discard_curve: Callable[[], None]
    stop_curve: Callable[[], None]


class _SentCall(NamedTuple):
    """What a call in flight asked for."""

    service: str
    # How many requests had been sent, its own included.
    request: int
    ordered: bool
    group: bool
    cancel: CALLBACK_TYPE


@dataclass(eq=False)
class _GroupWrite:
    """One reservation shared by the group and all exposed members."""

    owner: LightCommandSlot
    command: LightCommand

    def remove(self) -> None:
        """Release all reservations together."""
        for slot in (self.owner, *self.command.members):
            slot.reservations.remove(self)

    def dispatch(self) -> None:
        """Acquire every slot in submission order before starting the service."""
        slots = (self.owner, *self.command.members)
        if not self.owner.attached or any(
            slot.reservations[0] is not self or not slot.available for slot in slots
        ):
            return
        self.remove()
        for slot, member in self.command.members.items():
            slot.record(member)
        task = self.owner.start_call(self.command)
        if task is not None and not task.done():
            for slot in self.command.members:
                slot.track(task, self.command.service, group=True)
        else:
            for slot in slots:
                slot.release()


class LightCommandSlot:
    """Send the commands for one light one at a time.

    A call in flight is never cancelled. One waiting place keeps the newest
    intent, so a slow light builds up no backlog. The bridges that expose the
    light share the slot, and each command is sent by the one it came from.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the slot of a light."""
        self._hass = hass
        self._senders: dict[str, _Sender] = {}
        # Set while no bridge is loaded: the last one, and the end of the wait.
        self.unloaded_entry_id: str | None = None
        self._cancel_forget: CALLBACK_TYPE | None = None
        self.reservations: list[_GroupWrite] = []
        # Unconfirmed power requests live here to survive a reload. The tokens
        # tell a request from a newer one when its call ends.
        self.pending_turn_on = _ExpiringFlag(hass, POWER_CONFIRM_TIMEOUT)
        # The newest turn-on has not returned, it may still wait for its turn.
        self.on_in_flight = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        self.turn_on_token = 0
        self.pending_turn_off = _ExpiringFlag(hass, POWER_CONFIRM_TIMEOUT)
        self.awaiting_off = False
        self._curve_backoff = _ExpiringFlag(hass, CURVE_RETRY_DELAY)
        self.reports = LightReports()
        # The newest turn-off has not returned. Bounded, as it may never.
        self.off_in_flight = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        self.turn_off_token = 0
        self._active_calls: dict[asyncio.Task[bool], _SentCall] = {}
        self._waiting_value: LightCommand | None = None
        self._expiry_timer: CALLBACK_TYPE | None = None
        # Abandoned calls may still land, so what came after them is kept,
        # along with how many requests each one had seen when it was sent.
        self._requests = 0
        self._abandoned: dict[asyncio.Task[bool], _SentCall] = {}
        self._sent_since_abandon: LightCommand | None = None

    @property
    def in_use(self) -> bool:
        """Whether a replacement accessory would miss something without this slot."""
        return bool(
            self.busy
            or self._abandoned
            or self.turn_on_unconfirmed
            or self.turn_off_blocks_colour
            or self.turn_off_blocks_curve
        )

    @property
    def turn_on_unconfirmed(self) -> bool:
        """Whether a turn-on may still switch on a light that reads off."""
        return bool(
            self.pending_turn_on
            or self.on_in_flight
            or (
                self._waiting
                and self.pending_turn_on.expired
                and self._waiting.turn_on_token == self.turn_on_token
            )
        )

    @property
    def turn_off_blocks_colour(self) -> bool:
        """Whether a turn-off still holds back a colour a person writes."""
        return bool(self.pending_turn_off or self.off_in_flight)

    @property
    def turn_off_blocks_curve(self) -> bool:
        """Whether a turn-off still holds back the points of the curve."""
        return bool(self.awaiting_off or self.off_in_flight)

    @property
    def holds_unsent_turn_off_only(self) -> bool:
        """Whether a turn-off waits for its turn and none is on its way."""
        return (
            self._waiting is not None
            and self._waiting.service == LightService.TURN_OFF
            and all(
                call.service != LightService.TURN_OFF
                for call in self._active_calls.values()
            )
        )

    @callback
    def request_turn_on(self, *, entity_on: bool) -> int:
        """Expect the light to confirm a turn-on and return its token."""
        # A light already on confirms nothing, unless an Off that was sent
        # still makes its state stale. A repeated On keeps what is pending.
        if entity_on and self.holds_unsent_turn_off_only:
            self.forget_turn_on()
        elif self.turn_on_unconfirmed or not entity_on or self.turn_off_blocks_curve:
            self.pending_turn_on.set()
            self.on_in_flight.set()
        # An on state never clears an Off that waits for its confirmation.
        self.forget_turn_off()
        self.turn_on_token += 1
        return self.turn_on_token

    @callback
    def request_turn_off(self, *, confirmable: bool) -> int:
        """Start the guards of a turn-off and return its token.

        A light already off confirms nothing, so it holds no colour back.
        """
        self.forget_turn_on()
        self.pending_turn_off.clear()
        if confirmable:
            self.pending_turn_off.set()
        self.awaiting_off = confirmable
        self.off_in_flight.set()
        self.turn_off_token += 1
        return self.turn_off_token

    @callback
    def forget_turn_on(self) -> None:
        """Drop the guards of a turn-on that no longer waits."""
        self.pending_turn_on.clear()
        self.on_in_flight.clear()

    @callback
    def turn_on_returned(self) -> None:
        """Count the wait for the confirmation from the end of the call."""
        if self.turn_on_unconfirmed:
            self.on_in_flight.clear()
            self.pending_turn_on.set()

    @callback
    def forget_turn_off(self) -> None:
        """Drop the guards of a turn-off that no longer counts."""
        self.pending_turn_off.clear()
        self.awaiting_off = False
        self.off_in_flight.clear()

    @callback
    def turn_off_returned(self) -> None:
        """Count the wait for the confirmation from the end of the call."""
        self.off_in_flight.clear()
        self.pending_turn_off.restart()

    @property
    def group_calls(self) -> bool:
        """Whether another accessory still holds a reservation on this light."""
        return any(item.owner is not self for item in self.reservations) or any(
            sent.group
            for sent in (*self._active_calls.values(), *self._abandoned.values())
        )

    @property
    def attached(self) -> bool:
        """Whether a live accessory can dispatch a command."""
        return bool(self._senders)

    @property
    def available(self) -> bool:
        """A timed-out service still consumes capacity until it returns."""
        return not self._active_calls and len(self._abandoned) < MAX_ABANDONED_CALLS

    @property
    def busy(self) -> bool:
        """Whether a command is in flight or waits for its turn."""
        return bool(self._active_calls or self._waiting or self.reservations)

    @property
    def _waiting(self) -> LightCommand | None:
        return self._waiting_value

    @_waiting.setter
    def _waiting(self, command: LightCommand | None) -> None:
        self._waiting_value = command
        if command is None or not command.curve:
            self._cancel_expiry()

    def _cancel_expiry(self) -> None:
        if self._expiry_timer:
            self._expiry_timer()
            self._expiry_timer = None

    @callback
    def _async_expire_curve(self, _now: datetime) -> None:
        """Expire only the scheduled temperature, preserving manual writes."""
        self._expiry_timer = None
        self.drop_curve()

    def observe_change(self, *, turned_off: bool, colour_changed: bool) -> None:
        """An external action supersedes any pending corrective replay."""
        if (
            turned_off
            and self._sent_since_abandon
            and self._sent_since_abandon.service == LightService.TURN_OFF
        ):
            return
        if colour_changed:
            self.stop_curves()
        self._sent_since_abandon = None
        if self._waiting and self._waiting.repeat:
            self._waiting = None

    @callback
    def attach(
        self,
        entry_id: str,
        run: Callable[[LightCommand], Coroutine[Any, Any, bool]],
        discard_curve: Callable[[], None],
        stop_curve: Callable[[], None],
    ) -> None:
        """Send the commands of a bridge through its new accessory from now on."""
        self._senders[entry_id] = _Sender(run, discard_curve, stop_curve)
        self.unloaded_entry_id = None
        if self._cancel_forget:
            self._cancel_forget()
            self._cancel_forget = None
        if self._waiting or self.reservations:
            self._hass.loop.call_soon(self.release)

    def detach_sender(
        self, entry_id: str, run: Callable[[LightCommand], Coroutine[Any, Any, bool]]
    ) -> None:
        """A replacement may already own this entry when the old accessory stops."""
        if (sender := self._senders.get(entry_id)) and sender.run == run:
            self.detach(entry_id)

    def is_attached(self, entry_id: str) -> bool:
        """Whether the bridge exposes the light."""
        return entry_id in self._senders

    @callback
    def detach(self, entry_id: str) -> bool:
        """Forget a bridge and return whether another one still has the light.

        That one sends what waits. Without one it is kept for a replacement.
        """
        self.drop_curve(entry_id)
        del self._senders[entry_id]
        if self._senders:
            return True
        self.unloaded_entry_id = entry_id
        return False

    @callback
    def forget_later(self, forget: Callable[[], None]) -> None:
        """Give a replacement some time to take over."""
        if self._cancel_forget:
            return

        @callback
        def async_forget(_now: datetime) -> None:
            self.close()
            if self._active_calls or self._abandoned or self.reservations:
                # A bridge that is back by then has to know of these calls.
                self.forget_later(forget)
            else:
                forget()

        self._cancel_forget = async_call_later(
            self._hass,
            UNLOADED_QUEUE_LIFETIME,
            HassJob(async_forget, cancel_on_shutdown=True),
        )

    @callback
    def close(self) -> None:
        """Send nothing more. The call in flight is not cancelled."""
        for group in list(self.reservations):
            if group.owner is self:
                group.remove()
                for slot in group.command.members:
                    slot.release()
        self._waiting = None
        self._sent_since_abandon = None
        if self._cancel_forget:
            self._cancel_forget()
            self._cancel_forget = None

    def _run(self, command: LightCommand) -> Coroutine[Any, Any, bool]:
        """Send the command through its bridge, or another if that one is gone."""
        sender = self._senders.get(command.entry_id)
        return (sender or next(iter(self._senders.values()))).run(command)

    def _discard_curve(self) -> None:
        """Let the curves send again a point that did not reach the light."""
        for sender in self._senders.values():
            sender.discard_curve()

    @callback
    def stop_curves(self) -> None:
        """End adaptive lighting on every bridge, a person chose a colour."""
        for sender in self._senders.values():
            sender.stop_curve()

    @callback
    def submit(self, command: LightCommand, *, parallel: bool = False) -> None:
        """Allow independent plain writes until an ordered write needs the slot."""
        if (
            parallel
            and self._senders
            and not (
                self.reservations
                or self._waiting
                or self._abandoned
                or any(sent.ordered for sent in self._active_calls.values())
                or len(self._active_calls) >= MAX_ABANDONED_CALLS
            )
        ):
            self.start_call(command, parallel=True)
            return
        if (
            self.available
            and not self.reservations
            and not self._waiting
            and self._senders
        ):
            self.start_call(command)
            return
        self._waiting = self._merge(self._waiting, command)
        if command.curve and self._waiting.curve:
            self._cancel_expiry()
            self._expiry_timer = async_call_later(
                self._hass, LIGHT_COMMAND_WAIT_TIMEOUT, self._async_expire_curve
            )

    @callback
    def track(
        self,
        call: asyncio.Task[bool],
        service: str,
        *,
        group: bool = False,
        ordered: bool = False,
    ) -> None:
        """Track a service directly, including when several slots share it."""
        if call.done():
            return
        cancel = async_call_later(
            self._hass,
            LIGHT_CALL_ABANDON_TIMEOUT,
            partial(self._async_abandon_call, call),
        )
        self._active_calls[call] = _SentCall(
            service, self._requests, ordered or group, group, cancel
        )
        call.add_done_callback(self._async_done)

    @callback
    def drop_curve(self, entry_id: str | None = None) -> None:
        """Forget the temperature of the curve, or of one bridge's, that waits."""
        waiting = self._waiting
        if (
            waiting is None
            or not waiting.curve
            or entry_id not in (None, waiting.entry_id)
        ):
            return
        self._cancel_expiry()
        self._discard_curve()
        if waiting.curve_only:
            self._waiting = None
            return
        del waiting.char_values[CHAR_COLOR_TEMPERATURE]
        waiting.curve = False
        waiting.sets_colour = False

    def submit_group(
        self, command: LightCommand, members: dict[LightCommandSlot, bool]
    ) -> None:
        """Coalesce a waiting group before reserving its new position."""
        previous = next(
            (item for item in self.reservations if item.owner is self), None
        )
        if previous:
            previous.remove()
            command = self._merge(previous.command, command)
        command.members = {
            slot: slot.reserve_member(command, entity_on=on)
            for slot, on in members.items()
        }
        group = _GroupWrite(self, command)
        for slot in (self, *members):
            slot.reservations.append(group)
        if previous:
            for slot in previous.command.members:
                slot.release()
        self.release()

    def reserve_member(self, command: LightCommand, *, entity_on: bool) -> LightCommand:
        """Keep unsent member fields that the group does not replace."""
        member = replace(command, turn_on_token=None, turn_off_token=None, members={})
        if (
            not command.repeat
            and not command.curve
            and command.char_values.keys() & COLOR_ONLY_CHARS
        ):
            self.stop_curves()
        self.drop_curve()
        if command.service == LightService.TURN_OFF:
            self._waiting = None
            member.turn_off_token = self.request_turn_off(
                confirmable=entity_on or self.turn_on_unconfirmed
            )
        else:
            member.turn_on_token = self.request_turn_on(entity_on=entity_on)
            if self._waiting:
                self._waiting = self._after_group(self._waiting, member)
        return member

    def _after_group(
        self, earlier: LightCommand, member: LightCommand
    ) -> LightCommand | None:
        """Retain only intent the subsequent group write cannot satisfy."""
        merged = self._merge(earlier, member)
        if merged.char_values == member.char_values:
            return None
        return replace(merged, repeat=earlier.repeat)

    def power_call_finished(
        self, on: int | None, off: int | None, *, succeeded: bool
    ) -> None:
        """A late response cannot clear a newer power request."""
        if off == self.turn_off_token:
            if succeeded:
                self.turn_off_returned()
            else:
                self.forget_turn_off()
        if on == self.turn_on_token:
            if succeeded:
                self.turn_on_returned()
            else:
                self.forget_turn_on()

    @callback
    def record(self, command: LightCommand) -> None:
        """Remember what is sent while an abandoned call may still land."""
        if (intent := command.without_curve()) is None:
            return
        if not command.repeat:
            self._requests += 1
        if self._abandoned:
            self._sent_since_abandon = self._merge(self._sent_since_abandon, intent)

    def start_call(
        self, command: LightCommand, *, parallel: bool = False
    ) -> asyncio.Task[bool] | None:
        """Send a command and track the service until completion."""
        if self._abandoned and self._curve_backoff and command.curve:
            # No more curve calls pile up on a light that has not answered.
            self._discard_curve()
            if (person := command.without_curve()) is None:
                return None
            command = person
        if command.turn_on_token == self.turn_on_token:
            self.pending_turn_on.restart()
            self.on_in_flight.restart()
        # Each member corrects its own late writes, including newer individual overrides.
        if not command.members:
            self.record(command)
        task = self._hass.async_create_task(self._run(command), eager_start=True)
        if not task.done():
            self.track(task, command.service, ordered=not parallel)
        return task

    @callback
    def _async_done(self, task: asyncio.Task[bool]) -> None:
        if sent := self._active_calls.pop(task, None):
            sent.cancel()
        elif sent := self._abandoned.pop(task, None):
            self._send_again(overwrote_newer=sent.request < self._requests)
        self.release()

    @callback
    def _async_abandon_call(self, task: asyncio.Task[bool], _now: datetime) -> None:
        """Release the ordering constraint but retain this call's generation."""
        if task.done():
            return
        self._curve_backoff.set()
        self._abandoned[task] = self._active_calls.pop(task)
        self.release()

    def _send_again(self, *, overwrote_newer: bool) -> None:
        """Repeat what was asked since a call that has only now landed.

        A call of the newest request leaves the light as asked, which is what
        ends the repeats.
        """
        intent = self._sent_since_abandon
        if not self._abandoned:
            self._sent_since_abandon = None
        # The late call may have overwritten the colour of the curve too.
        self._discard_curve()
        if intent is None or not overwrote_newer:
            return
        intent = replace(intent, char_values=dict(intent.char_values), repeat=True)
        for group in self.reservations:
            if (member := group.command.members.get(self)) is not None:
                if (intent := self._after_group(intent, member)) is None:
                    return
        if (waiting := self._waiting) is not None:
            # What waits is newer than what is repeated. A request is still one
            # to count, a curve point is not.
            intent = replace(
                self._merge(intent, waiting),
                repeat=waiting.repeat or waiting.curve_only,
            )
        if self.reservations:
            self._waiting = intent
            return
        if intent.repeat and intent.turn_off_token is not None:
            # The light may have confirmed the first Off before the late call.
            intent.turn_off_token = self.request_turn_off(confirmable=True)
        elif intent.repeat and intent.turn_on_token is not None:
            intent.turn_on_token = self.request_turn_on(entity_on=False)
        self._waiting = intent

    @callback
    def release(self) -> None:
        """Drain only when all earlier work has finished or timed out."""
        if not self.available:
            return
        if self.reservations:
            self.reservations[0].dispatch()
        elif self._waiting and self._senders:
            waiting, self._waiting = self._waiting, None
            self.start_call(waiting)

    def _merge(
        self, waiting: LightCommand | None, command: LightCommand
    ) -> LightCommand:
        """Keep the newest intent of the waiting command and the new one."""
        if command.service == LightService.TURN_OFF:
            if waiting is not None and waiting.curve:
                self._discard_curve()
            return command
        if waiting is None:
            return command
        if waiting.service == LightService.TURN_OFF:
            if command.curve_only:
                # A curve point must not undo a waiting turn-off.
                self._discard_curve()
                return waiting
            return command

        char_values = dict(waiting.char_values)
        curve = waiting.curve
        person = {
            char: value
            for char, value in command.char_values.items()
            if not (command.curve and char == CHAR_COLOR_TEMPERATURE)
        }
        if command.curve and (
            char_values.keys() & {CHAR_HUE, CHAR_SATURATION}
            or (CHAR_COLOR_TEMPERATURE in char_values and not curve)
        ):
            # The colour of the person is newer than the curve's point.
            self._discard_curve()
            if command.curve_only:
                return waiting
            command = LightCommand(
                command.service,
                command.entry_id,
                person,
                turn_on_token=command.turn_on_token,
            )
        elif waiting.curve and person.keys() & (COLOR_ONLY_CHARS | {CHAR_BRIGHTNESS}):
            # The person replaced what the point was computed for.
            if not command.curve:
                self._discard_curve()
            char_values.pop(CHAR_COLOR_TEMPERATURE, None)
            curve = False

        if CHAR_COLOR_TEMPERATURE in char_values and (
            CHAR_SATURATION in command.char_values or CHAR_HUE in command.char_values
        ):
            del char_values[CHAR_COLOR_TEMPERATURE]
            curve = False
        if CHAR_COLOR_TEMPERATURE in command.char_values:
            char_values.pop(CHAR_HUE, None)
            char_values.pop(CHAR_SATURATION, None)
            curve = command.curve
        # The colour depends on the settings of the bridge it came from.
        keeps_colour = bool(char_values.keys() & COLOR_ONLY_CHARS) and not (
            command.char_values.keys() & COLOR_ONLY_CHARS
        )
        char_values.update(command.char_values)
        return LightCommand(
            command.service,
            waiting.entry_id if keeps_colour else command.entry_id,
            char_values,
            curve=curve and CHAR_COLOR_TEMPERATURE in char_values,
            sets_colour=CHAR_COLOR_TEMPERATURE in char_values,
            # A curve point joining a repeat asks for nothing new.
            repeat=waiting.repeat and command.curve_only,
            turn_on_token=(
                command.turn_on_token
                if command.turn_on_token is not None
                else waiting.turn_on_token
            ),
        )


@callback
def async_get_light_command_slot(
    hass: HomeAssistant,
    entry_id: str,
    entity_id: str,
    run: Callable[[LightCommand], Coroutine[Any, Any, bool]],
    discard_curve: Callable[[], None],
    stop_curve: Callable[[], None],
    *,
    adaptive: bool,
) -> LightCommandSlot:
    """Return the queue of a light for a new accessory."""
    # It outlives the accessory, for a call that may still be in flight when
    # the replacement is created.
    slots = hass.data.setdefault(DATA_LIGHT_COMMANDS, {})
    if (slot := slots.get(entity_id)) is None:
        slot = slots[entity_id] = LightCommandSlot(hass)
    if not adaptive:
        # No curve runs here, so its point left behind is not sent.
        slot.drop_curve(entry_id)
    slot.attach(entry_id, run, discard_curve, stop_curve)
    return slot


@callback
def async_drop_light_commands(
    hass: HomeAssistant, entry_id: str, *, keep_in_use: bool
) -> None:
    """Take a config entry off the light command queues.

    Those left without a bridge are forgotten, the ones in use only after a
    while if the entry may be reloading.
    """
    slots = hass.data.get(DATA_LIGHT_COMMANDS, {})

    @callback
    def async_forget(entity_id: str) -> None:
        slots.pop(entity_id).close()

    for entity_id, slot in list(slots.items()):
        if slot.is_attached(entry_id):
            if slot.detach(entry_id):
                continue
        elif slot.unloaded_entry_id != entry_id:
            continue
        if not keep_in_use and slot.group_calls:
            slot.close()
        if (keep_in_use and slot.in_use) or slot.group_calls:
            slot.forget_later(partial(async_forget, entity_id))
        else:
            async_forget(entity_id)
