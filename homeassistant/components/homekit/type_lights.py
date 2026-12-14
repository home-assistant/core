"""Class to hold all light accessories."""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any, override

from pyhap.const import CATEGORY_LIGHTBULB
from pyhap.delegates import ServiceDelegate
from pyhap.util import callback as pyhap_callback

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
    brightness_supported,
    color_supported,
    color_temp_supported,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HassJob,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.color import (
    color_temperature_kelvin_to_mired,
    color_temperature_mired_to_kelvin,
    color_temperature_to_hs,
    color_temperature_to_rgb,
    color_temperature_to_rgbww,
)

from .accessories import TYPES, HomeAccessory
from .adaptive_lighting import (
    ADAPTIVE_LIGHTING_CHARS,
    STATE_KEY,
    AdaptiveLightingController,
)
from .const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
    CHAR_ON,
    CHAR_SATURATION,
    CONF_ADAPTIVE_LIGHTING,
    CONF_FLOOR_RGB_COLOR,
    CONF_MAX_COLOR_TEMP_KELVIN,
    CONF_MIN_COLOR_TEMP_KELVIN,
    CONF_RGB_BELOW_KELVIN,
    CONF_WARM_RGB_COLOR,
    DATA_LIGHT_COMMANDS,
    PROP_MAX_VALUE,
    PROP_MIN_VALUE,
    SERV_LIGHTBULB,
)
from .util import get_min_max

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Coroutine, Mapping

    from pyhap.characteristic import Characteristic
    from pyhap.context import ServiceWriteContext

_LOGGER = logging.getLogger(__name__)


CHANGE_COALESCE_TIME_WINDOW = 0.01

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

DEFAULT_MIN_COLOR_TEMP = 2000  # 500 mireds
DEFAULT_MAX_COLOR_TEMP = 6500  # 153 mireds

COLOR_MODES_WITH_WHITES = {ColorMode.RGBW, ColorMode.RGBWW, ColorMode.WHITE}


@dataclass
class _LightCommand:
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

    def without_curve(self) -> _LightCommand | None:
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


class _LightCommandSlot:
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
        run: Callable[[_LightCommand], Coroutine[Any, Any, bool]],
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
        self._waiting_value: _LightCommand | None = None
        self._expiry_timer: CALLBACK_TYPE | None = None
        self._abandon_timer: CALLBACK_TYPE | None = None
        # The calls the queue stopped waiting for, which may still reach the
        # light after what was sent since, and what a person asked for since.
        self._abandoned: set[asyncio.Task[bool]] = set()
        self._sent_since_abandon: _LightCommand | None = None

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
    def _waiting(self) -> _LightCommand | None:
        return self._waiting_value

    @_waiting.setter
    def _waiting(self, command: _LightCommand | None) -> None:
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
        run: Callable[[_LightCommand], Coroutine[Any, Any, bool]],
        discard_curve: Callable[[], None],
    ) -> None:
        """Hand the slot to the accessory that replaced the previous one.

        What still waits is sent by the new accessory, built from its own
        capabilities.
        """
        self._run = run
        self._discard_curve = discard_curve

    @callback
    def submit(self, command: _LightCommand) -> None:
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
    def record(self, command: _LightCommand) -> None:
        """Remember what is sent while an abandoned call may still land."""
        if self._abandoned and (intent := command.without_curve()) is not None:
            self._sent_since_abandon = self._merge(self._sent_since_abandon, intent)

    def _start(self, command: _LightCommand) -> None:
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
        self, waiting: _LightCommand | None, command: _LightCommand
    ) -> _LightCommand:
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
            command = _LightCommand(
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
        return _LightCommand(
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


class _LightServiceDelegate(ServiceDelegate):  # type: ignore[misc]
    """Run the light's grouped writes through the service delegate API.

    Chains the delegate the service already has — the adaptive lighting
    colour-write gate when the controller is wired, the default legacy
    wrapper otherwise — so a manual colour write still disarms adaptive
    lighting, then forwards the values by characteristic name to
    ``_set_chars`` like the legacy setter did.
    """

    def __init__(
        self,
        set_chars: Callable[[dict[str, Any]], None],
        inner: ServiceDelegate,
    ) -> None:
        """Wrap ``inner``, the delegate the light service came with."""
        self._set_chars = set_chars
        self._inner = inner

    async def on_set(
        self, values: Mapping[Characteristic, Any], context: ServiceWriteContext
    ) -> None:
        """Run the wrapped delegate, then the grouped-write handling."""
        await self._inner.on_set(values, context)
        self._set_chars({char.display_name: value for char, value in values.items()})


@TYPES.register("Light")
class Light(HomeAccessory):
    """Generate a Light accessory for a light entity.

    Currently supports: state, brightness, color temperature, rgb_color.
    """

    def __init__(self, *args: Any) -> None:
        """Initialize a new Light accessory object."""
        super().__init__(*args, category=CATEGORY_LIGHTBULB)
        self._reload_on_change_attrs.extend(
            (
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES,
                LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN,
                LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN,
            )
        )
        self.chars = []
        self._event_timer: CALLBACK_TYPE | None = None
        self._pending_events: dict[str, Any] = {}
        # The point of the transition curve that is in the batch waiting for
        # the coalesce timer, which must not outlive the accessory: a reload
        # creates a replacement that writes its own.
        self._curve_temperature_pending = False

        state = self.hass.states.get(self.entity_id)
        assert state
        attributes = state.attributes
        self.color_modes = color_modes = (
            attributes.get(LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES) or []
        )
        self._previous_color_mode = attributes.get(LightEntityStateAttribute.COLOR_MODE)
        self.color_supported = color_supported(color_modes)
        self.color_temp_supported = color_temp_supported(color_modes)
        self.rgbw_supported = ColorMode.RGBW in color_modes
        self.rgbww_supported = ColorMode.RGBWW in color_modes
        self.white_supported = ColorMode.WHITE in color_modes
        self.brightness_supported = brightness_supported(color_modes)

        if self.brightness_supported:
            self.chars.append(CHAR_BRIGHTNESS)

        if self.color_supported:
            self.chars.extend([CHAR_HUE, CHAR_SATURATION])

        if self.color_temp_supported or COLOR_MODES_WITH_WHITES.intersection(
            self.color_modes
        ):
            self.chars.append(CHAR_COLOR_TEMPERATURE)

        # Adaptive lighting transitions both brightness and colour temperature,
        # so it is only offered when the light can really change its colour
        # temperature. WHITE and RGBW lights also get the characteristic, but
        # with a single value, so there is no curve to follow.
        self._adaptive_lighting_enabled = self._supports_adaptive_lighting(color_modes)
        # The commands of an adaptive light outlive the accessory: a reload
        # creates a replacement while a call of the old one may still be in
        # flight. The other lights send each command on its own, unless they
        # replace an adaptive one, whose queue has to drain first.
        slots: dict[tuple[str, str], _LightCommandSlot] = self.hass.data.setdefault(
            DATA_LIGHT_COMMANDS, {}
        )
        slot_key = (self.driver.entry_id, self.entity_id)
        if (slot := slots.get(slot_key)) is None:
            slot = _LightCommandSlot(
                self.hass,
                self._async_run_light_command,
                self._async_discard_curve,
            )
            if self._adaptive_lighting_enabled:
                slots[slot_key] = slot
        else:
            if not self._adaptive_lighting_enabled:
                # No curve runs here, so its point left behind is not sent.
                slot.drop_curve()
            slot.attach(
                self._async_run_light_command,
                self._async_discard_curve,
            )
        self._light_commands = slot
        if self._adaptive_lighting_enabled:
            self.chars.extend(ADAPTIVE_LIGHTING_CHARS)

        serv_light = self.add_preload_service(SERV_LIGHTBULB, self.chars)
        self.char_on = serv_light.configure_char(CHAR_ON, value=0)

        if self.brightness_supported:
            # Initial value is set to 100 because 0 is a special
            # value (off). 100 is an arbitrary non-zero value. It
            # is updated immediately by async_update_state to set
            # to the correct initial value.
            self.char_brightness = serv_light.configure_char(CHAR_BRIGHTNESS, value=100)

        if CHAR_COLOR_TEMPERATURE in self.chars:
            # Some bulbs report a wider range than the hardware accepts and go
            # dark instead of clamping, so the range can be overridden per entity.
            entity_min_mireds: float = color_temperature_kelvin_to_mired(
                attributes.get(
                    LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN,
                    DEFAULT_MAX_COLOR_TEMP,
                )
            )
            entity_max_mireds: float = color_temperature_kelvin_to_mired(
                attributes.get(
                    LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN,
                    DEFAULT_MIN_COLOR_TEMP,
                )
            )
            # The override only changes what HomeKit advertises. Mixing the
            # white channels still has to use the range the entity reports.
            self._entity_min_mireds, self._entity_max_mireds = get_min_max(
                entity_min_mireds, entity_max_mireds
            )
            entity_min_mireds, entity_max_mireds = (
                self._entity_min_mireds,
                self._entity_max_mireds,
            )

            # Mireds run opposite to kelvin: the cold end is the smaller
            # value. Each override is kept only while it leaves a valid
            # interval; an inverted one is ignored so HomeKit never sees
            # a min above the max.
            min_kelvin = self.config.get(CONF_MIN_COLOR_TEMP_KELVIN)
            max_kelvin = self.config.get(CONF_MAX_COLOR_TEMP_KELVIN)
            warm_override = (
                color_temperature_kelvin_to_mired(min_kelvin) if min_kelvin else None
            )
            # The configured maximum is a ceiling: ceil keeps the mired
            # bound from converting back above it.
            cold_override = -(-1_000_000 // max_kelvin) if max_kelvin else None
            max_mireds = entity_max_mireds
            min_mireds = entity_min_mireds
            if (
                warm_override is not None
                and cold_override is not None
                and cold_override <= warm_override
            ):
                # Two overrides that agree with each other are taken together,
                # wherever the entity reports its own range.
                min_mireds, max_mireds = cold_override, warm_override
            else:
                if warm_override is not None:
                    if warm_override >= entity_min_mireds:
                        max_mireds = warm_override
                    else:
                        _LOGGER.warning(
                            "%s: ignoring min_color_temp_kelvin=%s, it would "
                            "invert the colour temperature range",
                            self.entity_id,
                            min_kelvin,
                        )
                if cold_override is not None:
                    if cold_override <= max_mireds:
                        min_mireds = cold_override
                    else:
                        _LOGGER.warning(
                            "%s: ignoring max_color_temp_kelvin=%s, it would "
                            "invert the colour temperature range",
                            self.entity_id,
                            max_kelvin,
                        )
            self.min_mireds, self.max_mireds = min_mireds, max_mireds
            if not self.color_temp_supported and not self.rgbww_supported:
                self.max_mireds = self.min_mireds
            self.char_color_temp = serv_light.configure_char(
                CHAR_COLOR_TEMPERATURE,
                value=self.min_mireds,
                properties={
                    PROP_MIN_VALUE: self.min_mireds,
                    PROP_MAX_VALUE: self.max_mireds,
                },
            )

        if self.color_supported:
            self.char_hue = serv_light.configure_char(CHAR_HUE, value=0)
            self.char_saturation = serv_light.configure_char(CHAR_SATURATION, value=75)

        self.adaptive_lighting: AdaptiveLightingController | None = None
        if self._adaptive_lighting_enabled:
            self.adaptive_lighting = AdaptiveLightingController(
                self, serv_light, self.entity_id
            )
        self.async_update_state(state)
        serv_light.delegate = _LightServiceDelegate(
            self._set_chars, serv_light.delegate
        )

    def _supports_adaptive_lighting(self, color_modes: Collection[str]) -> bool:
        """Return whether the option is on and the colour modes can follow a curve."""
        return bool(
            self.config.get(CONF_ADAPTIVE_LIGHTING)
            and brightness_supported(color_modes)
            and (color_temp_supported(color_modes) or ColorMode.RGBWW in color_modes)
        )

    @override
    @callback
    def async_update_event_state_callback(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Rebuild the accessory when an opted-in light reports its colour modes."""
        # A light that was unavailable at startup has no colour modes, so the
        # controller was never created, and the base class skips reloads when
        # the old state is unavailable. Recreate it once the modes appear.
        new_state = event.data["new_state"]
        # Only a change the entity reports after the request acknowledges it.
        # The snapshot a replacement accessory loads is not one: the request
        # may still be on its way. Neither is an attribute update of a light
        # that was already on.
        if new_state and new_state.state in (STATE_ON, STATE_OFF):
            old_state = event.data["old_state"]
            if new_state.state == STATE_OFF:
                self._light_commands.pending_turn_off.clear()
                self._light_commands.curve_hold.clear()
            elif old_state is None or old_state.state != STATE_ON:
                self._light_commands.pending_turn_on.clear()
        if (
            not self._adaptive_lighting_enabled
            and new_state
            and new_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and self._supports_adaptive_lighting(
                new_state.attributes.get(
                    LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
                )
                or []
            )
        ):
            self.async_reload()
            return
        super().async_update_event_state_callback(event)

    @override
    @callback
    @pyhap_callback  # type: ignore[untyped-decorator]
    def run(self) -> None:
        """Start the accessory and resume a saved adaptive lighting schedule."""
        super().run()
        if self.adaptive_lighting:
            self.adaptive_lighting.start()
            self.adaptive_lighting.schedule_restore()
        elif self.aid is not None and not self.config.get(CONF_ADAPTIVE_LIGHTING):
            # Adaptive lighting is off for this entity: drop the persisted
            # transition so re-enabling cannot resurrect an old schedule.
            # An enabled option that lost its capability check (e.g. the
            # entity reports no colour modes yet) keeps the schedule.
            accessory_state = self.driver.accessory_state(self.aid)
            if STATE_KEY in accessory_state:
                del accessory_state[STATE_KEY]
                self.driver.async_persist()

    @override
    @callback
    def async_stop(self) -> None:
        """Cancel subscriptions and the writes that come from the curve."""
        # The replacement accessory writes its own point, and this one may lie
        # outside its range.
        self.async_forget_curve()
        super().async_stop()
        if self.adaptive_lighting:
            self.adaptive_lighting.stop()
        # A batch still coalescing has to be in the shared queue before an
        # entry reload drops the queues that hold nothing. Sent after the
        # listeners are gone, so the state it causes starts no new curve point.
        if self._event_timer and self._pending_events:
            self._event_timer()
            self._async_send_events(dt_util.utcnow())

    @callback
    def async_forget_curve(self) -> None:
        """Drop the curve's temperature that has not been sent yet.

        What a person asked for in the same batch stays scheduled and still
        reaches the light.
        """
        if self._curve_temperature_pending:
            self._pending_events.pop(CHAR_COLOR_TEMPERATURE, None)
            self._curve_temperature_pending = False
            if not self._pending_events and self._event_timer:
                self._event_timer()
                self._event_timer = None
        self._light_commands.drop_curve()

    @override
    @callback
    def reset_accessory_state(self) -> None:
        """Forget the previous home's adaptive lighting schedule once unpaired."""
        super().reset_accessory_state()
        if self.adaptive_lighting:
            self.adaptive_lighting.disable("unpaired")
        if self.aid is None:
            return
        accessory_state = self.driver.accessory_state(self.aid)
        if STATE_KEY in accessory_state:
            del accessory_state[STATE_KEY]
            self.driver.async_persist()

    @callback
    def _async_discard_curve(self) -> None:
        """Let the controller send again the point that never reached the light."""
        if self.adaptive_lighting:
            self.adaptive_lighting.discard_applied()

    @property
    def turn_off_pending(self) -> bool:
        """Whether the curve still has to wait after a requested turn-off."""
        return self._light_commands.turn_off_blocks_curve

    @property
    def turn_on_pending(self) -> bool:
        """Whether a requested turn-on still waits for the entity to confirm."""
        return bool(self._light_commands.pending_turn_on)

    @callback
    def async_set_adaptive_color_temperature(self, mireds: int) -> None:
        """Apply a colour temperature computed from the transition curve."""
        # Bulbs on the RGBWW/RGB paths do not report color_temp_kelvin, so the
        # state update would leave the advertised characteristic stale.
        self.char_color_temp.set_value(mireds)
        self._set_chars({CHAR_COLOR_TEMPERATURE: mireds})
        self._curve_temperature_pending = True

    def _set_chars(self, char_values: dict[str, Any]) -> None:
        _LOGGER.debug("Light _set_chars: %s", char_values)
        # The adaptive lighting characteristics share the light service, so a
        # schedule written by the Home app arrives here too. The controller has
        # already handled it through its own setter and it says nothing about
        # brightness or colour; left in, it falls through to the SERVICE_TURN_ON
        # default below and switches the light on by itself.
        char_values = {
            char: value
            for char, value in char_values.items()
            if char not in ADAPTIVE_LIGHTING_CHARS
        }
        if not char_values:
            return
        if self.adaptive_lighting and (
            char_values.keys() & {CHAR_COLOR_TEMPERATURE, CHAR_HUE, CHAR_SATURATION}
        ):
            # A colour from the Home app replaces the curve's one in the batch.
            self._curve_temperature_pending = False
            # HomeKit expects adaptive lighting to stop on a manual colour change.
            self.adaptive_lighting.notify_manual_change()
        # Newest change always wins
        if CHAR_COLOR_TEMPERATURE in self._pending_events and (
            CHAR_SATURATION in char_values or CHAR_HUE in char_values
        ):
            del self._pending_events[CHAR_COLOR_TEMPERATURE]
        for char in (CHAR_HUE, CHAR_SATURATION):
            if char in self._pending_events and CHAR_COLOR_TEMPERATURE in char_values:
                del self._pending_events[char]

        self._pending_events.update(char_values)
        if self._event_timer:
            self._event_timer()
        self._event_timer = async_call_later(
            self.hass, CHANGE_COALESCE_TIME_WINDOW, self._async_send_events
        )

    @callback
    def _async_send_events(self, _now: datetime) -> None:
        """Process all changes at once."""
        _LOGGER.debug("Coalesced _set_chars: %s", self._pending_events)
        char_values = self._pending_events
        self._pending_events = {}
        # The temperature in the batch is the curve's unless a person's colour
        # replaced it.
        curve = (
            self._curve_temperature_pending and CHAR_COLOR_TEMPERATURE in char_values
        )
        self._curve_temperature_pending = False
        events = []
        service = LightService.TURN_ON
        has_on = CHAR_ON in char_values
        state = self.hass.states.get(self.entity_id)
        entity_on = state is not None and state.state == STATE_ON

        # Adaptive lighting writes colour to accessories that are off, and a
        # write without CHAR_ON would fall through to the SERVICE_TURN_ON
        # default below and switch the light on by itself. A colour only write
        # is never a request to turn a light on, unless we just asked for On
        # and the state has not caught up yet.
        if self.adaptive_lighting and self._colour_write_would_switch_on_the_light(
            char_values, curve=curve
        ):
            _LOGGER.debug(
                "%s: ignoring colour only write %s, the light is off",
                self.entity_id,
                char_values,
            )
            self.adaptive_lighting.discard_applied()
            return

        turn_on_token = None
        wants_turn_on = False
        if has_on:
            wants_turn_on = bool(char_values[CHAR_ON])
            if not wants_turn_on:
                service = LightService.TURN_OFF
            events.append(f"Set state to {char_values[CHAR_ON]}")
        elif char_values.get(CHAR_BRIGHTNESS):
            # Brightness alone turns a light on too.
            wants_turn_on = True
        slot = self._light_commands
        # Read before an On in this batch arms the flag again.
        turn_on_was_pending = bool(slot.pending_turn_on)
        if wants_turn_on:
            # A light that is already on sends no state event to confirm the
            # request. An Off the entity has not confirmed yet means the state
            # still reads on although the light is about to go off, unless that
            # Off was never sent. A repeated On keeps what is pending.
            if entity_on and slot.holds_unsent_turn_off_only:
                slot.pending_turn_on.clear()
            elif slot.pending_turn_on or not entity_on or slot.turn_off_blocks_curve:
                slot.pending_turn_on.set()
            # A newer turn-on supersedes an off that was still waiting for the
            # entity: an on state never clears it.
            slot.forget_turn_off()
            slot.turn_on_token += 1
            turn_on_token = slot.turn_on_token

        if CHAR_BRIGHTNESS in char_values:
            if char_values[CHAR_BRIGHTNESS] == 0:
                if has_on:
                    events[-1] = "Set state to 0"
                else:
                    events.append("Set state to 0")
                service = LightService.TURN_OFF
            events.append(f"brightness at {char_values[CHAR_BRIGHTNESS]}%")

        if service == LightService.TURN_OFF:
            # Suppress colour writes until the entity confirms the off: a slow
            # entity still reports on and the next write would call
            # light.turn_on and undo the request. An entity that reads off may
            # still be on its way on, after a turn-on it has not reported.
            turn_off_token = slot.request_turn_off(
                confirmable=state is None
                or state.state != STATE_OFF
                or turn_on_was_pending
            )
            self._async_dispatch(
                _LightCommand(
                    service,
                    description=", ".join(events),
                    sets_colour=CHAR_COLOR_TEMPERATURE in char_values,
                    turn_off_token=turn_off_token,
                )
            )
            return

        self._async_dispatch(
            _LightCommand(
                service,
                dict(char_values),
                curve=curve,
                sets_colour=CHAR_COLOR_TEMPERATURE in char_values,
                turn_on_token=turn_on_token,
            )
        )

    def _colour_write_would_switch_on_the_light(
        self, char_values: dict[str, Any], *, curve: bool
    ) -> bool:
        """Whether the colour these values carry is all there is, for a light that is off."""
        if (
            not self.adaptive_lighting
            or not char_values
            or char_values.keys() - COLOR_ONLY_CHARS
        ):
            return False
        if curve and self._has_a_member_off():
            # A group reads on with any member on, and a write reaches them all.
            return True
        state = self.hass.states.get(self.entity_id)
        entity_on = state is not None and state.state == STATE_ON
        turn_off_blocks = (
            self._light_commands.turn_off_blocks_curve
            if curve
            else self._light_commands.turn_off_blocks_colour
        )
        return turn_off_blocks or (
            not entity_on and not self._light_commands.pending_turn_on
        )

    def _has_a_member_off(self) -> bool:
        """Whether the light is a group with a light that is off in it."""
        pending = [self.entity_id]
        checked: set[str] = set()
        while pending:
            entity_id = pending.pop()
            if entity_id in checked:
                continue
            checked.add(entity_id)
            if (state := self.hass.states.get(entity_id)) is None:
                continue
            if state.state == STATE_OFF:
                return True
            pending.extend(state.attributes.get(ATTR_ENTITY_ID, ()))
        return False

    @callback
    def _async_dispatch(self, command: _LightCommand) -> None:
        """Send the command through the queue of an adaptive light, or at once."""
        # A plain accessory only queues behind what an adaptive one left.
        if self._adaptive_lighting_enabled or self._light_commands.busy:
            self._light_commands.submit(command)
            return
        self._light_commands.record(command)
        self.hass.async_create_task(
            self._async_run_light_command(command), eager_start=True
        )

    async def _async_run_light_command(self, command: _LightCommand) -> bool:
        """Send a command to the light, built from the newest state."""
        if command.service == LightService.TURN_OFF:
            params: dict[str, Any] = {TargetKey.ENTITY_ID: self.entity_id}
            description = command.description
        else:
            if self._colour_write_would_switch_on_the_light(
                command.char_values, curve=command.curve
            ):
                # The light went off while the colour waited for its turn, and
                # a colour on its own is never a request to turn it back on.
                _LOGGER.debug(
                    "%s: dropping colour only write %s, the light is off",
                    self.entity_id,
                    command.char_values,
                )
                if self.adaptive_lighting:
                    self.adaptive_lighting.discard_applied()
                return True
            params, events = self._async_light_params(command.char_values)
            description = ", ".join(events)
            _LOGGER.debug(
                "Calling light service with params: %s -> %s",
                command.char_values,
                params,
            )
        return await self._async_call_light_service(
            command.service,
            params,
            description,
            command.sets_colour,
            command.turn_on_token,
            command.turn_off_token,
        )

    def _async_light_params(
        self, char_values: dict[str, Any]
    ) -> tuple[dict[str, Any], list[str]]:
        """Build the light.turn_on data for the characteristics a person wrote."""
        params: dict[str, Any] = {TargetKey.ENTITY_ID: self.entity_id}
        events = []
        if CHAR_ON in char_values:
            events.append(f"Set state to {char_values[CHAR_ON]}")
        brightness_pct = char_values.get(CHAR_BRIGHTNESS)
        if brightness_pct is not None:
            events.append(f"brightness at {brightness_pct}%")
        # The white channel tuples below already carry the brightness.
        brightness_in_colour = False
        warm_colour_tuple = False
        # Handle white channels
        if CHAR_COLOR_TEMPERATURE in char_values:
            temp = char_values[CHAR_COLOR_TEMPERATURE]
            if self.color_temp_supported or self.rgbww_supported:
                # A value kept from before a reload may lie outside the range
                # of the accessory that sends it. The other modes advertise a
                # single value, which is not a range to clamp to.
                temp = min(max(temp, self.min_mireds), self.max_mireds)
            events.append(f"color temperature at {temp}")
            bright_val = round(
                ((brightness_pct or self.char_brightness.value) * 255) / 100
            )
            if (rgb := self._warm_rgb_color(temp)) is not None:
                # The light helper converts rgb_color to RGBW/RGBWW by moving
                # the common part into the white channels, which would light
                # the white LEDs. Send the calibrated colour on the colour
                # channels only, when the light has no RGB mode of its own.
                if ColorMode.RGB in self.color_modes:
                    params[LightServiceArgument.RGB_COLOR] = rgb
                elif self.rgbww_supported:
                    params[LightServiceArgument.RGBWW_COLOR] = (*rgb, 0, 0)
                    warm_colour_tuple = True
                elif self.rgbw_supported:
                    params[LightServiceArgument.RGBW_COLOR] = (*rgb, 0)
                    warm_colour_tuple = True
                else:
                    params[LightServiceArgument.RGB_COLOR] = rgb
            elif self.color_temp_supported:
                params[LightServiceArgument.COLOR_TEMP_KELVIN] = (
                    color_temperature_mired_to_kelvin(temp)
                )
            elif self.rgbww_supported:
                params[LightServiceArgument.RGBWW_COLOR] = color_temperature_to_rgbww(
                    color_temperature_mired_to_kelvin(temp),
                    bright_val,
                    color_temperature_mired_to_kelvin(self._entity_max_mireds),
                    color_temperature_mired_to_kelvin(self._entity_min_mireds),
                )
                brightness_in_colour = True
            elif self.rgbw_supported:
                params[LightServiceArgument.RGBW_COLOR] = (*(0,) * 3, bright_val)
                brightness_in_colour = True
            elif self.white_supported:
                params[LightServiceArgument.WHITE] = bright_val

        elif CHAR_HUE in char_values or CHAR_SATURATION in char_values:
            hue_sat = (
                char_values.get(CHAR_HUE, self.char_hue.value),
                char_values.get(CHAR_SATURATION, self.char_saturation.value),
            )
            _LOGGER.debug("%s: Set hs_color to %s", self.entity_id, hue_sat)
            events.append(f"set color at {hue_sat}")
            params[LightServiceArgument.HS_COLOR] = hue_sat

        if warm_colour_tuple and not brightness_pct:
            # The tuple is full scale. Without a brightness some integrations
            # apply it as is and raise a dimmed bulb to full output.
            brightness_pct = self.char_brightness.value
        if brightness_pct and not brightness_in_colour:
            params[LightServiceArgument.BRIGHTNESS_PCT] = brightness_pct

        return params, events

    async def _async_call_light_service(
        self,
        service: str,
        params: dict[str, Any],
        value: str,
        sets_colour: bool,
        turn_on_token: int | None = None,
        turn_off_token: int | None = None,
    ) -> bool:
        """Call the light service and let adaptive lighting know if it failed."""
        succeeded = await self.async_call_service_and_wait(
            LIGHT_DOMAIN, service, params, value
        )
        if (
            turn_off_token is not None
            and self._light_commands.turn_off_token == turn_off_token
        ):
            self._light_commands.turn_off_returned()
        if not succeeded:
            # Only the request that set the pending turn-on may clear it: a
            # newer On=1 written while this call was in flight bumps the
            # token and must survive the stale failure.
            if (
                turn_on_token is not None
                and self._light_commands.turn_on_token == turn_on_token
            ):
                self._light_commands.pending_turn_on.clear()
            # Same for the pending turn-off: an older Off that fails after a
            # newer one was accepted must not unblock the curve.
            if (
                turn_off_token is not None
                and self._light_commands.turn_off_token == turn_off_token
            ):
                self._light_commands.forget_turn_off()
            if sets_colour and self.adaptive_lighting:
                self.adaptive_lighting.discard_applied()
        return succeeded

    def _warm_rgb_color(self, mireds: int) -> tuple[int, ...] | None:
        """Return the colour for a temperature below the white channel's floor.

        Some bulbs clamp or go dark below a colour temperature they still
        advertise, but can show a warmer tone in colour mode. Below the
        configured floor the temperature is blended towards that colour. The
        blend starts from a colour that matches the white floor on that bulb,
        since a bulb's colour LEDs rarely reproduce its white ones.
        """
        floor = self.config.get(CONF_RGB_BELOW_KELVIN)
        kelvin = color_temperature_mired_to_kelvin(mireds)
        if not floor or not self.color_supported or kelvin >= floor:
            return None
        warmest = color_temperature_mired_to_kelvin(self.max_mireds)
        ratio = min(1, (floor - kelvin) / max(1, floor - warmest))
        white = self.config.get(CONF_FLOOR_RGB_COLOR) or color_temperature_to_rgb(floor)
        return tuple(
            round(start + (end - start) * ratio)
            for start, end in zip(white, self.config[CONF_WARM_RGB_COLOR], strict=True)
        )

    @callback
    @override
    def async_update_state(self, new_state: State) -> None:
        """Update light after state change."""
        # Handle State
        state = new_state.state
        attributes = new_state.attributes
        if state != STATE_ON:
            # The light is off: a point of the curve still waiting would switch
            # it on.
            self._light_commands.drop_curve()
        color_mode = attributes.get(LightEntityStateAttribute.COLOR_MODE)
        self.char_on.set_value(int(state == STATE_ON))
        color_mode_changed = self._previous_color_mode != color_mode
        self._previous_color_mode = color_mode

        # Handle Brightness
        if (
            self.brightness_supported
            and (brightness := attributes.get(LightEntityStateAttribute.BRIGHTNESS))
            is not None
            and isinstance(brightness, (int, float))
        ):
            brightness = round(brightness / 255 * 100, 0)
            # The homeassistant component might report its brightness as 0 but is
            # not off. But 0 is a special value in homekit. When you turn on a
            # homekit accessory it will try to restore the last brightness state
            # which will be the last value saved by char_brightness.set_value.
            # But if it is set to 0, HomeKit will update the brightness to 100 as
            # it thinks 0 is off.
            #
            # Therefore, if the brightness is 0 and the device is still on,
            # the brightness is mapped to 1 otherwise the update is ignored in
            # order to avoid this incorrect behavior.
            if brightness == 0 and state == STATE_ON:
                brightness = 1
            self.char_brightness.set_value(brightness)
            if color_mode_changed:
                self.char_brightness.notify()

        # Handle Color - color must always be set before color temperature
        # or the iOS UI will not display it correctly.
        if self.color_supported:
            if color_temp := attributes.get(
                LightEntityStateAttribute.COLOR_TEMP_KELVIN
            ):
                hue, saturation = color_temperature_to_hs(color_temp)
            elif color_mode == ColorMode.WHITE:
                hue, saturation = 0, 0
            elif (
                (hue_sat := attributes.get(LightEntityStateAttribute.HS_COLOR))
                and isinstance(hue_sat, (list, tuple))
                and len(hue_sat) == 2
            ):
                hue, saturation = hue_sat
            else:
                hue = None
                saturation = None
            if isinstance(hue, (int, float)) and isinstance(saturation, (int, float)):
                self.char_hue.set_value(round(hue, 0))
                self.char_saturation.set_value(round(saturation, 0))
                if color_mode_changed:
                    # If the color temp changed, be sure to force the color to update
                    self.char_hue.notify()
                    self.char_saturation.notify()

        # Handle white channels
        if CHAR_COLOR_TEMPERATURE in self.chars:
            color_temp = None
            if self.color_temp_supported:
                color_temp_kelvin = attributes.get(
                    LightEntityStateAttribute.COLOR_TEMP_KELVIN
                )
                if color_temp_kelvin is not None:
                    color_temp = color_temperature_kelvin_to_mired(color_temp_kelvin)
            elif color_mode == ColorMode.WHITE:
                color_temp = self.min_mireds
            if isinstance(color_temp, (int, float)):
                self.char_color_temp.set_value(round(color_temp, 0))
                if color_mode_changed:
                    self.char_color_temp.notify()
