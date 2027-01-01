"""The queue that sends the commands of a light one at a time."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

DATA_LIGHT_COMMANDS: HassKey[dict[str, LightCommandSlot]] = HassKey(
    f"{DOMAIN}_light_commands"
)

# How long a curve point waits behind the call in flight.
LIGHT_COMMAND_WAIT_TIMEOUT = 10

# How long before the next command goes. The call is not cancelled, and what
# it does to the light if it lands later is not corrected. No point of the curve
# is sent while it is out.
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
    # How the bridge it was written on sends it, once that bridge has left.
    run: Callable[[LightCommand], Coroutine[Any, Any, bool]] | None = field(
        default=None, compare=False, repr=False
    )

    @property
    def curve_only(self) -> bool:
        """Whether the curve's temperature is all the command holds."""
        return self.curve and self.char_values.keys() == {CHAR_COLOR_TEMPERATURE}


class _ExpiringFlag:
    """A flag that drops by itself when its lifetime is over."""

    def __init__(self, hass: HomeAssistant, lifetime: int) -> None:
        """Create the flag, not set."""
        self._hass = hass
        self._lifetime = lifetime
        self._cancel: CALLBACK_TYPE | None = None
        self._expired = False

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
        # Bridges that left and may come back, and those of them that did not
        # hear of a colour chosen meanwhile.
        self._away: set[str] = set()
        self._missed_colour: set[str] = set()
        # Set while what waits is still worth sending for a replacement.
        self._kept_for_replacement = _ExpiringFlag(hass, UNLOADED_QUEUE_LIFETIME)
        # Set while no bridge is loaded: the last one, and the end of the wait.
        self.unloaded_entry_id: str | None = None
        self._cancel_forget: CALLBACK_TYPE | None = None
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
        # Plain calls run concurrently until an adaptive command needs the slot.
        self._active_calls: dict[asyncio.Task[bool], str] = {}
        # Calls given up on that have not returned.
        self._late_calls: dict[asyncio.Task[bool], str] = {}
        self._waiting: LightCommand | None = None
        self._expiry_timer: CALLBACK_TYPE | None = None
        self._abandon_timer: CALLBACK_TYPE | None = None

    @property
    def in_use(self) -> bool:
        """Whether a replacement accessory would miss something without this slot."""
        return bool(
            self.busy
            or self._active_calls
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
    def turn_off_waits(self) -> bool:
        """Whether the newest turn-off still waits for its turn."""
        return (
            self._waiting is not None and self._waiting.service == LightService.TURN_OFF
        )

    @property
    def holds_unsent_turn_off_only(self) -> bool:
        """Whether a turn-off waits for its turn and none is on its way."""
        return (
            self.turn_off_waits
            and LightService.TURN_OFF not in self._active_calls.values()
            and LightService.TURN_OFF not in self._late_calls.values()
        )

    @property
    def holds_unsent_turn_on_only(self) -> bool:
        """Whether a turn-on waits behind nothing but turn-offs."""
        return (
            self._waiting is not None
            and self._waiting.turn_on_token is not None
            and LightService.TURN_ON not in self._active_calls.values()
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
        self.on_in_flight.clear()
        # A slow call may have outlived both flags, not a confirmation.
        self.pending_turn_on.restart()

    @callback
    def forget_turn_off(self) -> None:
        """Drop the guards of a turn-off that no longer counts."""
        self.pending_turn_off.clear()
        self.curve_hold.clear()
        self.off_in_flight.clear()

    @callback
    def turn_off_returned(self) -> None:
        """Count the wait for the confirmation from the end of the call."""
        self.off_in_flight.clear()
        self.pending_turn_off.restart()
        self.curve_hold.restart()

    @property
    def busy(self) -> bool:
        """Whether a command is in flight or waits for its turn."""
        return self._abandon_timer is not None or self._waiting is not None

    def _set_waiting(
        self, command: LightCommand | None, *, new_point: bool = False
    ) -> None:
        """Keep an expiry timer only while a schedule point waits."""
        self._waiting = command
        if command and command.curve and not new_point:
            return
        if self._expiry_timer:
            self._expiry_timer()
            self._expiry_timer = None
        if command and command.curve:
            self._expiry_timer = async_call_later(
                self._hass, LIGHT_COMMAND_WAIT_TIMEOUT, self._async_expire_curve
            )

    @callback
    def _async_expire_curve(self, _now: datetime) -> None:
        """Drop the curve point that waited too long for a call to finish."""
        self.drop_curve()

    @callback
    def attach(
        self,
        entry_id: str,
        run: Callable[[LightCommand], Coroutine[Any, Any, bool]],
        discard_curve: Callable[[], None],
        stop_curve: Callable[[], None],
    ) -> None:
        """Send the commands of a bridge through its new accessory from now on."""
        if self.unloaded_entry_id is not None and not self._kept_for_replacement:
            # Nothing replaced the accessory in time, what waited is stale.
            self._set_waiting(None)
        self._away.discard(entry_id)
        self._senders[entry_id] = _Sender(run, discard_curve, stop_curve)
        self.unloaded_entry_id = None
        if self._cancel_forget:
            self._cancel_forget()
            self._cancel_forget = None
        if self._waiting is not None:
            # Let the replacement finish building its characteristics first.
            self._hass.loop.call_soon(self._drain)

    def is_attached(self, entry_id: str) -> bool:
        """Whether the bridge exposes the light."""
        return entry_id in self._senders

    @callback
    def detach(self, entry_id: str) -> bool:
        """Forget a bridge and return whether another one still has the light.

        That one sends what waits. Without one it is kept for a replacement.
        """
        self.drop_curve(entry_id)
        if sender := self._senders.pop(entry_id, None):
            self._away.add(entry_id)
            if (waiting := self._waiting) and waiting.entry_id == entry_id:
                self._waiting = replace(waiting, run=sender.run)
        if self._senders:
            return True
        self.unloaded_entry_id = entry_id
        self._kept_for_replacement.set()
        return False

    @callback
    def forget_bridge(self, entry_id: str) -> None:
        """Let another bridge send what was written on a removed one."""
        self._away.discard(entry_id)
        self._missed_colour.discard(entry_id)
        if (waiting := self._waiting) and waiting.entry_id == entry_id:
            self._waiting = replace(waiting, run=None)

    @callback
    def forget_later(self, forget: Callable[[], None]) -> None:
        """Give a replacement some time to take over."""
        if self._cancel_forget:
            return

        @callback
        def async_forget(_now: datetime) -> None:
            self.close()
            if self._active_calls:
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
        self._set_waiting(None)
        if self._cancel_forget:
            self._cancel_forget()
            self._cancel_forget = None

    def _run(self, command: LightCommand) -> Coroutine[Any, Any, bool]:
        """Send the command with the settings of the bridge it was written on."""
        if sender := self._senders.get(command.entry_id):
            return sender.run(command)
        other = next(iter(self._senders.values())).run
        return (command.run or other)(command)

    def _discard_curve(self) -> None:
        """Let the curves send again a point that did not reach the light."""
        for sender in self._senders.values():
            sender.discard_curve()

    @callback
    def stop_curves(self) -> None:
        """End adaptive lighting on every bridge, a person chose a colour."""
        self._missed_colour.update(self._away)
        for sender in self._senders.values():
            sender.stop_curve()

    @callback
    def take_missed_colour(self, entry_id: str) -> bool:
        """Whether a colour was chosen while the bridge was away, once."""
        missed = entry_id in self._missed_colour
        self._missed_colour.discard(entry_id)
        return missed

    @callback
    def submit(self, command: LightCommand) -> None:
        """Send the command now, or keep it until the call in flight is done."""
        if not self._active_calls and not self._waiting and self._senders:
            self._start(command)
            return
        self._set_waiting(self._merge(self._waiting, command), new_point=command.curve)
        self._wait_for_calls()

    @callback
    def track(self, call: asyncio.Task[bool], service: str) -> None:
        """Register a device call, whether queued or sent directly."""
        if not call.done():
            self._active_calls[call] = service
            call.add_done_callback(self._async_done)

    def _wait_for_calls(self) -> None:
        """Start one timeout for all calls blocking the queue."""
        if self._active_calls and not self._abandon_timer:
            self._abandon_timer = async_call_later(
                self._hass, LIGHT_CALL_ABANDON_TIMEOUT, self._async_abandon_call
            )

    @callback
    def _async_done(self, task: asyncio.Task[bool]) -> None:
        if self._late_calls.pop(task, None) is not None:
            return
        del self._active_calls[task]
        if not self._active_calls:
            if self._abandon_timer:
                self._abandon_timer()
                self._abandon_timer = None
            self._drain()

    @callback
    def _async_abandon_call(self, _now: datetime) -> None:
        """Stop waiting for a call that has not returned, without cancelling it."""
        self._abandon_timer = None
        self._late_calls.update(self._active_calls)
        self._active_calls.clear()
        self._drain()

    @callback
    def _drain(self) -> None:
        """Send the waiting command once the slot is free and a bridge is loaded."""
        if self._active_calls or not self._senders or not (command := self._waiting):
            return
        self._set_waiting(None)
        self._start(command)

    def _without_curve(self, command: LightCommand) -> LightCommand | None:
        """Keep any manual part of a discarded schedule update."""
        self._discard_curve()
        if command.curve_only:
            return None
        values = command.char_values.copy()
        del values[CHAR_COLOR_TEMPERATURE]
        return replace(command, char_values=values, curve=False, sets_colour=False)

    @callback
    def drop_curve(self, entry_id: str | None = None) -> None:
        """Remove a queued point from one bridge or all bridges."""
        if (
            (waiting := self._waiting)
            and waiting.curve
            and entry_id in (None, waiting.entry_id)
        ):
            self._set_waiting(self._without_curve(waiting))

    def _start(self, command: LightCommand) -> None:
        """Send the command and hold the slot until the call ends or times out."""
        if command.curve and self._late_calls:
            if (manual := self._without_curve(command)) is None:
                return
            command = manual
        task = self._hass.async_create_task(self._run(command), eager_start=True)
        self.track(task, command.service)
        self._wait_for_calls()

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

        if (
            command.curve
            and not waiting.curve
            and waiting.char_values.keys() & COLOR_ONLY_CHARS
        ):
            # A scheduled point cannot replace a manual colour.
            if (manual := self._without_curve(command)) is None:
                return waiting
            command = manual
        if (
            waiting.curve
            and not command.curve
            and command.char_values.keys() & (COLOR_ONLY_CHARS | {CHAR_BRIGHTNESS})
        ):
            if (manual := self._without_curve(waiting)) is None:
                return command
            waiting = manual

        char_values = waiting.char_values.copy()
        curve = waiting.curve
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
            turn_on_token=(
                command.turn_on_token
                if command.turn_on_token is not None
                else waiting.turn_on_token
            ),
            run=waiting.run if keeps_colour else command.run,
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
        if not keep_in_use:
            slot.forget_bridge(entry_id)
        if slot.is_attached(entry_id):
            others = slot.detach(entry_id)
            if not keep_in_use:
                slot.forget_bridge(entry_id)
            if others:
                continue
        elif slot.unloaded_entry_id != entry_id:
            continue
        if keep_in_use and slot.in_use:
            slot.forget_later(partial(async_forget, entity_id))
        else:
            async_forget(entity_id)
