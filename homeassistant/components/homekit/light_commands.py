"""The queue that sends the commands of a light one at a time."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.light import LightService
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
    CHAR_SATURATION,
    DATA_LIGHT_COMMANDS,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

# How long a point of the curve waits behind the call in flight before it
# expires.
LIGHT_COMMAND_WAIT_TIMEOUT = 10

# How long the queue waits for a call that has not returned before it lets the
# next command go. The call itself is never cancelled.
LIGHT_CALL_ABANDON_TIMEOUT = 30

# How long a requested power state counts while the light has not confirmed
# it. A light that is polled can confirm late or never.
POWER_CONFIRM_TIMEOUT = 15

# How long the curve waits after a turn-off the light has not confirmed. Twice
# the polling interval of lights, since a point written too early switches the
# light back on.
CURVE_HOLD_AFTER_OFF = 60

# Characteristics that only describe colour, never on/off intent.
COLOR_ONLY_CHARS = {CHAR_COLOR_TEMPERATURE, CHAR_HUE, CHAR_SATURATION}


@dataclass
class LightCommand:
    """What a coalesced batch of characteristic writes asks of the light."""

    service: str
    # The characteristics the person (or the curve) wrote, kept as intent so
    # the service data is built when the command is sent, from the newest state.
    char_values: dict[str, Any] = field(default_factory=dict)
    # Whether the colour temperature in char_values is the curve's.
    curve: bool = False
    # What a turn-off reports in the event, which has no characteristics left.
    description: str = ""
    sets_colour: bool = False
    turn_on_token: int | None = None
    turn_off_token: int | None = None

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


class LightCommandSlot:
    """Send the commands for one light one at a time.

    The call in flight is never cancelled: an integration may already have
    sent it to the device, and cancelling only hides the outcome. A newer
    command waits for it instead, and a single waiting place keeps the
    newest intent, so a slow light never builds up a backlog. A point of the
    curve that waits longer than LIGHT_COMMAND_WAIT_TIMEOUT expires, since it
    is stale by then; what a person asked for keeps waiting for the call.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        run: Callable[[LightCommand], Coroutine[Any, Any, bool]],
        discard_curve: Callable[[], None],
    ) -> None:
        """Create the slot of a light."""
        self._hass = hass
        self._run = run
        self._discard_curve = discard_curve
        self._active: asyncio.Task[bool] | None = None
        # What was asked of the power of the light and the entity has not
        # confirmed yet. It lives here, not on the accessory, so a reload does
        # not forget an Off that is still in flight. The tokens tell a request
        # from a newer one when its call ends.
        self.pending_turn_on = _ExpiringFlag(hass, POWER_CONFIRM_TIMEOUT)
        self.turn_on_token = 0
        self.pending_turn_off = _ExpiringFlag(hass, POWER_CONFIRM_TIMEOUT)
        self.curve_hold = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        # The call of the newest turn-off has not returned. Bounded as well,
        # for a call that never does.
        self.off_in_flight = _ExpiringFlag(hass, CURVE_HOLD_AFTER_OFF)
        self.turn_off_token = 0
        self._active_service: str | None = None
        self._waiting_value: LightCommand | None = None
        self._expiry_timer: CALLBACK_TYPE | None = None
        self._abandon_timer: CALLBACK_TYPE | None = None
        # The calls the queue stopped waiting for, which may still reach the
        # light after what was sent since, and what a person asked for since.
        self._abandoned: set[asyncio.Task[bool]] = set()
        self._sent_since_abandon: LightCommand | None = None

    @property
    def in_use(self) -> bool:
        """Whether a replacement accessory would miss something without this slot."""
        return bool(
            self.busy
            or self._abandoned
            or self.pending_turn_on
            or self.turn_off_blocks_colour
            or self.turn_off_blocks_curve
        )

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
            and self._active_service != LightService.TURN_OFF
        )

    @callback
    def request_turn_off(self, *, confirmable: bool) -> int:
        """Start the guards of a turn-off and return its token.

        A light that is off already sends no state to confirm it, so colours of
        a person are not held back then.
        """
        self.pending_turn_on.clear()
        self.pending_turn_off.clear()
        if confirmable:
            self.pending_turn_off.set()
        self.curve_hold.set()
        self.off_in_flight.set()
        self.turn_off_token += 1
        return self.turn_off_token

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
        return self._active is not None or self._waiting is not None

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
        run: Callable[[LightCommand], Coroutine[Any, Any, bool]],
        discard_curve: Callable[[], None],
    ) -> None:
        """Hand the slot to the accessory that replaced the previous one.

        What still waits is sent by the new accessory, built from its own
        capabilities.
        """
        self._run = run
        self._discard_curve = discard_curve

    @callback
    def submit(self, command: LightCommand) -> None:
        """Send the command now, or keep it until the call in flight is done."""
        if self._active is None:
            self._start(command)
            return
        self._waiting = self._merge(self._waiting, command)

    @callback
    def drop_curve(self) -> None:
        """Forget the curve's temperature that still waits for its turn."""
        waiting = self._waiting
        if waiting is None or not waiting.curve:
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
        if self._abandoned and (intent := command.without_curve()) is not None:
            self._sent_since_abandon = self._merge(self._sent_since_abandon, intent)

    def _start(self, command: LightCommand) -> None:
        if self._abandoned and command.curve:
            # A light that has not answered would gather one more call for
            # each point of the curve, so only what a person asked for is sent.
            self._discard_curve()
            if (person := command.without_curve()) is None:
                return
            command = person
        self.record(command)
        task = self._hass.async_create_task(self._run(command), eager_start=True)
        if task.done():
            return
        self._active = task
        self._active_service = command.service
        self._abandon_timer = async_call_later(
            self._hass, LIGHT_CALL_ABANDON_TIMEOUT, self._async_abandon_call
        )
        task.add_done_callback(self._async_done)

    @callback
    def _async_done(self, task: asyncio.Task[bool]) -> None:
        if task in self._abandoned:
            # Whatever came after it owns the slot now.
            self._abandoned.discard(task)
            self._send_again()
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
            self._abandoned.add(self._active)
        self._release()

    def _send_again(self) -> None:
        """Repeat what was asked since a call that has only now landed."""
        intent = self._sent_since_abandon
        if not self._abandoned:
            self._sent_since_abandon = None
        # The late call may have overwritten the colour of the curve too.
        self._discard_curve()
        if intent is None:
            return
        intent = replace(intent, char_values=dict(intent.char_values))
        if self._active is None:
            self._start(intent)
            return
        # What waits is newer than what is repeated.
        waiting = self._waiting
        self._waiting = intent if waiting is None else self._merge(intent, waiting)

    def _release(self) -> None:
        """Free the slot for the next command, the one waiting first."""
        self._active = None
        self._active_service = None
        waiting, self._waiting = self._waiting, None
        if waiting is None:
            return
        self._start(waiting)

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
                # Something else switched the light on while the turn-off was
                # waiting, and a point of the curve must not undo it.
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
                command.service, person, turn_on_token=command.turn_on_token
            )
        elif waiting.curve and person.keys() & (COLOR_ONLY_CHARS | {CHAR_BRIGHTNESS}):
            # The point was computed for a colour and brightness that the
            # person has since replaced.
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
        char_values.update(command.char_values)
        return LightCommand(
            command.service,
            char_values,
            curve=curve and CHAR_COLOR_TEMPERATURE in char_values,
            sets_colour=CHAR_COLOR_TEMPERATURE in char_values,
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
    *,
    adaptive: bool,
) -> LightCommandSlot:
    """Return the queue of a light for a new accessory."""
    # The commands of an adaptive light outlive the accessory: a reload
    # creates a replacement while a call of the old one may still be in
    # flight. The other lights send each command on its own, unless they
    # replace an adaptive one, whose queue has to drain first.
    slots: dict[tuple[str, str], LightCommandSlot] = hass.data.setdefault(
        DATA_LIGHT_COMMANDS, {}
    )
    slot_key = (entry_id, entity_id)
    if (slot := slots.get(slot_key)) is None:
        slot = LightCommandSlot(hass, run, discard_curve)
        if adaptive:
            slots[slot_key] = slot
        return slot
    if not adaptive:
        # No curve runs here, so its point left behind is not sent.
        slot.drop_curve()
    slot.attach(run, discard_curve)
    return slot


@callback
def async_drop_light_commands(
    hass: HomeAssistant, entry_id: str, *, keep_in_use: bool
) -> None:
    """Forget the light command queues of a config entry."""
    slots = hass.data.get(DATA_LIGHT_COMMANDS, {})
    for key, slot in list(slots.items()):
        if key[0] == entry_id and not (keep_in_use and slot.in_use):
            del slots[key]
