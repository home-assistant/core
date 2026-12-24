"""The queue that sends the commands of a light one at a time."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
import itertools
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components.light import LightService
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
    CHAR_SATURATION,
    COLOR_ONLY_CHARS,
    DATA_LIGHT_COMMANDS,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Iterable

# How long a curve point waits behind the call in flight.
LIGHT_COMMAND_WAIT_TIMEOUT = 10

# How long before the next command goes. The call is not cancelled.
LIGHT_CALL_ABANDON_TIMEOUT = 30

# A polled light can confirm a power request late or never.
POWER_CONFIRM_TIMEOUT = 15

# Twice the polling interval of lights: an early curve point relights the light.
CURVE_HOLD_AFTER_OFF = 60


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
    # The guards a turn-off started, in the slot of each light it switches off.
    turn_off_guards: tuple[tuple[LightCommandSlot, int], ...] = field(
        default=(), compare=False
    )
    # Whether it only repeats what was asked before, after a late call.
    repeat: bool = field(default=False, compare=False)

    @property
    def curve_only(self) -> bool:
        """Whether the curve's temperature is all the command holds."""
        return self.curve and self.char_values.keys() == {CHAR_COLOR_TEMPERATURE}

    def without_curve(self) -> LightCommand | None:
        """Return what a person asked for in this command, if anything."""
        if not self.curve:
            return replace(self, char_values=dict(self.char_values))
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
        """Count the lifetime again, if the flag is still set."""
        if self:
            self.set()

    @callback
    def clear(self) -> None:
        """Drop the flag now."""
        if self._cancel:
            self._cancel()
            self._cancel = None

    @callback
    def _async_expire(self, _now: datetime) -> None:
        self._cancel = None


@dataclass
class _Sender:
    """How the accessory of one bridge sends commands to the light."""

    run: Callable[[LightCommand], Coroutine[Any, Any, bool]]
    discard_curve: Callable[[], None]
    stop_curve: Callable[[], None]


# Orders the requests of different lights, those sent and those that wait.
_request_numbers = itertools.count(1)


class _Reservation(asyncio.Future[bool]):
    """The place of a command that waits, done once its call has returned.

    A command only waits for the places taken before its own, so a group and
    its lights never wait for each other.
    """

    def __init__(self) -> None:
        """Take the next place."""
        super().__init__()
        self.number = next(_request_numbers)

    @callback
    def settle(self, _call: asyncio.Future[bool] | None = None) -> None:
        """Let the commands that wait for this one go on."""
        if not self.done():
            self.set_result(True)


async def _wait_for_calls(calls: Iterable[asyncio.Future[bool]]) -> bool:
    """Return once all the calls have."""
    await asyncio.wait(calls)
    return True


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
        # Calls that reach the light without going through this slot: those of
        # plain accessories and those of a group the light is in.
        # The places of commands that still wait elsewhere are kept with them.
        self._outside: dict[asyncio.Future[bool], str] = {}
        self._group_calls: set[asyncio.Future[bool]] = set()
        # The place of the command that waits here, and those not done yet.
        self._reservation: _Reservation | None = None
        self._own_reservations: set[asyncio.Future[bool]] = set()
        self._members: list[LightCommandSlot] = []
        self._active: asyncio.Task[bool] | None = None
        # Unconfirmed power requests live here to survive a reload. The tokens
        # tell a request from a newer one when its call ends.
        self.pending_turn_on = _ExpiringFlag(hass, POWER_CONFIRM_TIMEOUT)
        # The newest turn-on has not returned, it may still wait for its turn.
        self.on_in_flight = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        self.turn_on_token = 0
        self.pending_turn_off = _ExpiringFlag(hass, POWER_CONFIRM_TIMEOUT)
        self.curve_hold = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        # The newest turn-off has not returned. Bounded, as it may never.
        self.off_in_flight = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        self.turn_off_token = 0
        # The calls that hold the slot, and those it stopped waiting for.
        self._active_calls: dict[asyncio.Future[bool], str] = {}
        self._abandoned_calls: set[asyncio.Future[bool]] = set()
        self._waiting_value: LightCommand | None = None
        self._expiry_timer: CALLBACK_TYPE | None = None
        self._abandon_timer: CALLBACK_TYPE | None = None
        # Abandoned calls may still land, so what came after them is kept,
        # along with how many requests each one had seen when it was sent.
        self._requests = 0
        self.last_request = 0
        self._active_request = 0
        self._abandoned: dict[asyncio.Future[bool], int] = {}
        self._sent_since_abandon: LightCommand | None = None

    @property
    def in_use(self) -> bool:
        """Whether a replacement accessory would miss something without this slot."""
        return bool(
            self.busy
            or self._outside
            or self._abandoned
            or self.turn_on_unconfirmed
            or self.turn_off_blocks_colour
            or self.turn_off_blocks_curve
        )

    @property
    def turn_on_unconfirmed(self) -> bool:
        """Whether a turn-on may still switch on a light that reads off."""
        return bool(self.pending_turn_on or self.on_in_flight)

    @property
    def turn_off_blocks_colour(self) -> bool:
        """Whether a turn-off still holds back a colour a person writes."""
        return bool(self.pending_turn_off or self.off_in_flight)

    @property
    def turn_off_blocks_curve(self) -> bool:
        """Whether a turn-off still holds back the points of the curve."""
        return bool(self.curve_hold or self.off_in_flight)

    @property
    def holds_unsent_turn_off_only(self) -> bool:
        """Whether a turn-off waits for its turn and none is on its way."""
        return (
            self._waiting is not None
            and self._waiting.service == LightService.TURN_OFF
            and LightService.TURN_OFF not in self._active_calls.values()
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
        self.curve_hold.set()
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
        self.curve_hold.clear()
        self.off_in_flight.clear()

    @callback
    def turn_off_ended(self, token: int, *, succeeded: bool) -> None:
        """Let the guards of a turn-off run out, or drop them if it failed.

        An older Off that ends after a newer one was accepted changes nothing.
        """
        if self.turn_off_token != token:
            return
        if succeeded:
            self.turn_off_returned()
        else:
            self.forget_turn_off()

    @callback
    def turn_off_returned(self) -> None:
        """Count the wait for the confirmation from the end of the call."""
        self.off_in_flight.clear()
        self.pending_turn_off.restart()
        self.curve_hold.restart()

    @property
    def busy(self) -> bool:
        """Whether the next command has to wait for its turn."""
        return bool(self._active or self._waiting or self._group_calls)

    @property
    def _waiting(self) -> LightCommand | None:
        return self._waiting_value

    @_waiting.setter
    def _waiting(self, command: LightCommand | None) -> None:
        """Keep the expiry timer running while, and only while, a command waits."""
        was_empty = self._waiting_value is None
        self._waiting_value = command
        if command is None:
            if self._expiry_timer:
                self._expiry_timer()
                self._expiry_timer = None
            if self._reservation:
                self._reservation.settle()
                self._reservation = None
        elif was_empty:
            self._arm_expiry()

    def _arm_expiry(self) -> None:
        self._expiry_timer = async_call_later(
            self._hass, LIGHT_COMMAND_WAIT_TIMEOUT, self._async_expire_curve
        )

    @callback
    def _async_expire_curve(self, _now: datetime) -> None:
        """Drop the curve's point that waited for a call that has not finished."""
        self._expiry_timer = None
        self.drop_curve()
        if self._waiting is not None:
            # A person's command still waits, and a point of the curve may
            # join it before the call is done.
            self._arm_expiry()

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

    @property
    def is_exposed(self) -> bool:
        """Whether any bridge exposes the light itself, not just its group."""
        return bool(self._senders)

    def is_attached(self, entry_id: str) -> bool:
        """Whether the bridge exposes the light."""
        return entry_id in self._senders

    @callback
    def detach(self, entry_id: str) -> bool:
        """Forget a bridge and return whether another one still has the light.

        That one sends what waits. Without one it is dropped, but the call in
        flight is not cancelled.
        """
        self.drop_curve(entry_id)
        del self._senders[entry_id]
        if self._senders:
            return True
        self.discard_unsent()
        return False

    @callback
    def discard_unsent(self) -> None:
        """Forget what was not sent. The call in flight is not cancelled."""
        self._waiting = None
        self._sent_since_abandon = None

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
    def submit(self, command: LightCommand) -> None:
        """Send the command now, or keep it until the call in flight is done."""
        if self._active is None and self._outside:
            self._wait_for(self._outside)
        if self._active is None:
            self._start(command)
            return
        self._waiting = self._merge(self._waiting, command)
        if not command.curve_only:
            self._reserve()

    def _reserve(self) -> None:
        """Take a place for what waits, behind all that was asked before.

        The curve takes none: it is checked against every light when sent.
        """
        if self._waiting is None:
            return
        if self._reservation:
            self._reservation.settle()
        self._reservation = _Reservation()
        self._own_reservations.add(self._reservation)
        self._reservation.add_done_callback(self._own_reservations.discard)
        for member in self._members:
            member.track(self._reservation, self._waiting.service, of_group=True)

    @callback
    def track(
        self, call: asyncio.Future[bool], service: str, *, of_group: bool = False
    ) -> None:
        """Remember a call that reaches the light without going through here.

        A plain accessory does not wait for its own calls, only for a group's.
        """
        if (
            call.done()
            or call in self._active_calls
            or call in self._abandoned_calls
            or call in self._own_reservations
        ):
            return
        self._outside[call] = service
        call.add_done_callback(lambda done: self._outside.pop(done, None))
        if of_group:
            self._group_calls.add(call)
            call.add_done_callback(self._group_calls.discard)

    @callback
    def track_calls_of(self, members: Iterable[LightCommandSlot]) -> None:
        """Remember what is on its way, or waits, to the lights of this group.

        Even a plain group waits for what the member itself has to wait for.
        """
        self._members = list(members)
        for member in self._members:
            for call, service, blocks_plain in member.unfinished_calls():
                self.track(call, service, of_group=blocks_plain)
            for call in member.abandoned_calls:
                self._watch_abandoned(call, member)

    @property
    def abandoned_calls(self) -> tuple[asyncio.Future[bool], ...]:
        """Return the calls no longer waited for, which may still land."""
        return tuple(self._abandoned_calls)

    def _watch_abandoned(
        self, call: asyncio.Future[bool], member: LightCommandSlot
    ) -> None:
        """Repeat what is sent from here on if this call lands after it."""
        if (
            call.done()
            or call in self._active_calls
            or call in self._abandoned_calls
            or call in self._own_reservations
        ):
            return
        self._abandoned_calls.add(call)
        call.add_done_callback(self._abandoned_calls.discard)
        self._abandoned[call] = self._requests

        @callback
        def async_landed(landed: asyncio.Future[bool]) -> None:
            if member.last_request > self.last_request:
                # The member was asked for something newer, which it repeats.
                self._abandoned[landed] = self._requests
            self._async_done(landed)

        call.add_done_callback(async_landed)

    def unfinished_calls(self) -> list[tuple[asyncio.Future[bool], str, bool]]:
        """Return what is on its way, or waits, to the light.

        Each with its service and whether a plain accessory waits for it too.
        """
        calls = [(call, service, True) for call, service in self._active_calls.items()]
        calls += [
            (call, service, call in self._group_calls)
            for call, service in self._outside.items()
        ]
        if self._reservation and self._waiting:
            calls.append((self._reservation, self._waiting.service, True))
        return calls

    def _calls_before_the_waiting(self) -> dict[asyncio.Future[bool], str]:
        """Return the calls that what waits here may not overtake."""
        return {
            call: service
            for call, service in self._outside.items()
            if self._reservation is None
            or not isinstance(call, _Reservation)
            or call.number < self._reservation.number
        }

    def _wait_for(self, calls: dict[asyncio.Future[bool], str]) -> None:
        """Hold the slot until these calls that went around it have returned."""
        # Holding the slot is what makes the others wait for them from here on.
        self._outside = {
            call: service
            for call, service in self._outside.items()
            if call not in calls
        }
        self._group_calls -= calls.keys()
        self._occupy(
            self._hass.async_create_task(_wait_for_calls(calls), eager_start=True),
            calls,
        )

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
        self._discard_curve()
        if waiting.curve_only:
            self._waiting = None
            return
        del waiting.char_values[CHAR_COLOR_TEMPERATURE]
        waiting.curve = False
        waiting.sets_colour = False

    @callback
    def record(self, command: LightCommand) -> None:
        """Remember what is sent while an abandoned call may still land."""
        if (intent := command.without_curve()) is None:
            return
        if not command.repeat:
            self._requests += 1
            self.last_request = next(_request_numbers)
        if self._abandoned:
            self._sent_since_abandon = self._merge(self._sent_since_abandon, intent)

    def _start(self, command: LightCommand) -> None:
        if self._abandoned and command.curve:
            # No more curve calls pile up on a light that has not answered.
            self._discard_curve()
            if (person := command.without_curve()) is None:
                return
            command = person
        self.record(command)
        task = self._hass.async_create_task(self._run(command), eager_start=True)
        if not task.done():
            self._occupy(task, {task: command.service})

    def _occupy(
        self, task: asyncio.Task[bool], calls: dict[asyncio.Future[bool], str]
    ) -> None:
        """Hold the slot until the task ends or takes too long."""
        self._active = task
        self._active_calls = calls
        self._active_request = self._requests
        self._abandon_timer = async_call_later(
            self._hass, LIGHT_CALL_ABANDON_TIMEOUT, self._async_abandon_call
        )
        task.add_done_callback(self._async_done)

    @callback
    def _async_done(self, task: asyncio.Future[bool]) -> None:
        if task in self._abandoned:
            # Whatever came after it owns the slot now.
            request = self._abandoned.pop(task)
            self._send_again(overwrote_newer=request < self._requests)
            return
        if task is not self._active:
            # The wait for calls that were given up on one by one.
            return
        if self._abandon_timer:
            self._abandon_timer()
            self._abandon_timer = None
        self._release()

    @callback
    def _async_abandon_call(self, _now: datetime) -> None:
        """Stop waiting for a call that has not returned, without cancelling it."""
        self._abandon_timer = None
        if self._active is not None:
            for call in self._active_calls:
                # Each may land, and need correcting, long before the others.
                self._abandoned[call] = self._active_request
                if call is not self._active:
                    call.add_done_callback(self._async_done)
                self._abandoned_calls.add(call)
                call.add_done_callback(self._abandoned_calls.discard)
        self._release()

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
        if self._active is None:
            self.submit(intent)
            return
        # What waits is newer than what is repeated.
        if (waiting := self._waiting) is None:
            self._waiting = intent
            self._reserve()
            return
        # A request that waits is still one to count, a curve point is not.
        self._waiting = replace(
            self._merge(intent, waiting),
            repeat=waiting.repeat or waiting.curve_only,
        )

    def _release(self) -> None:
        """Free the slot for the next command, the one waiting first."""
        self._active = None
        self._active_calls = {}
        if self._waiting is None:
            return
        if calls := self._calls_before_the_waiting():
            self._wait_for(calls)
            return
        reservation, self._reservation = self._reservation, None
        waiting, self._waiting = self._waiting, None
        self._start(waiting)
        if reservation is None:
            return
        # Still None if the call returned at once, or if nothing was sent.
        if (call := cast("asyncio.Task[bool] | None", self._active)) is None:
            reservation.settle()
        else:
            call.add_done_callback(reservation.settle)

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
    slots: dict[str, LightCommandSlot] = hass.data.setdefault(DATA_LIGHT_COMMANDS, {})
    if (slot := slots.get(entity_id)) is None:
        slot = slots[entity_id] = LightCommandSlot(hass)
    if not adaptive:
        # No curve runs here, so its point left behind is not sent.
        slot.drop_curve(entry_id)
    slot.attach(entry_id, run, discard_curve, stop_curve)
    return slot


@callback
def async_get_member_slots(
    hass: HomeAssistant, members: Iterable[str]
) -> dict[str, LightCommandSlot]:
    """Return the queues of the lights of a group.

    One that HomeKit does not expose has a queue too, as other groups may share
    the light. Nothing is sent through it.
    """
    slots: dict[str, LightCommandSlot] = hass.data[DATA_LIGHT_COMMANDS]
    for entity_id in members:
        if entity_id not in slots:
            slots[entity_id] = LightCommandSlot(hass)
    return {entity_id: slots[entity_id] for entity_id in members}


@callback
def async_drop_light_commands(
    hass: HomeAssistant, entry_id: str, *, keep_in_use: bool
) -> None:
    """Forget the light command queues of a config entry."""
    slots: dict[str, LightCommandSlot] = hass.data.get(DATA_LIGHT_COMMANDS, {})
    for entity_id, slot in list(slots.items()):
        if not slot.is_attached(entry_id) or (keep_in_use and slot.in_use):
            continue
        if not slot.detach(entry_id):
            del slots[entity_id]
    # The lights of groups that no bridge exposes belong to no entry.
    keep_in_use = keep_in_use or any(slot.is_exposed for slot in slots.values())
    for entity_id, slot in list(slots.items()):
        if not slot.is_exposed and not (keep_in_use and slot.in_use):
            del slots[entity_id]
