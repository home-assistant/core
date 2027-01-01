"""Class to hold all light accessories."""

import asyncio
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any, override

from pyhap.const import CATEGORY_LIGHTBULB
from pyhap.delegates import ServiceDelegate
from pyhap.util import callback as pyhap_callback

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntity,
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
    ATTR_GROUP_ENTITIES,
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
    State,
    callback,
)
from homeassistant.helpers.entity_component import DATA_INSTANCES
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
    COLOR_ONLY_CHARS,
    CONF_ADAPTIVE_LIGHTING,
    CONF_FLOOR_RGB_COLOR,
    CONF_MAX_COLOR_TEMP_KELVIN,
    CONF_MIN_COLOR_TEMP_KELVIN,
    CONF_RGB_BELOW_KELVIN,
    CONF_WARM_RGB_COLOR,
    PROP_MAX_VALUE,
    PROP_MIN_VALUE,
    SERV_LIGHTBULB,
)
from .light_commands import (
    DATA_LIGHT_COMMANDS,
    LIGHT_CALL_ABANDON_TIMEOUT,
    LightCommand,
    LightCommandSlot,
    async_get_light_command_slot,
)
from .util import get_min_max, max_kelvin_to_mireds

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pyhap.characteristic import Characteristic
    from pyhap.context import ServiceWriteContext

_LOGGER = logging.getLogger(__name__)


CHANGE_COALESCE_TIME_WINDOW = 0.01

DEFAULT_MIN_COLOR_TEMP = 2000  # 500 mireds
DEFAULT_MAX_COLOR_TEMP = 6500  # 153 mireds

COLOR_MODES_WITH_WHITES = {ColorMode.RGBW, ColorMode.RGBWW, ColorMode.WHITE}


def _is_group(attributes: Mapping[str, Any]) -> bool:
    """Return whether a light is made of others.

    Its curve would switch on a member that is off, and be undone, or undo,
    what is sent to a member. Light groups list their members in one attribute,
    the groups of an integration, such as ZHA or MQTT, in another.
    """
    return any(
        attributes.get(name) is not None
        for name in (ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES)
    )


class _LightServiceDelegate(ServiceDelegate):  # type: ignore[misc]
    """Forward grouped writes to the light, after the delegate it wraps.

    The wrapped one stops adaptive lighting on a manual colour write.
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
        # HomeKit scenes may send colour and power in different batches.
        self._deferred_colour: dict[str, Any] = {}
        self._curve_temperature_pending = False
        # Whether the light changed and this accessory waits to be replaced.
        self.outdated = False

        state = self.hass.states.get(self.entity_id)
        assert state
        attributes = state.attributes
        self._built_with = self._reload_values(attributes)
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
        self._adaptive_lighting_enabled = self._supports_adaptive_lighting(attributes)
        if self.config.get(CONF_ADAPTIVE_LIGHTING) and _is_group(attributes):
            _LOGGER.warning(
                "%s: ignoring adaptive_lighting, it is not supported on groups; "
                "set it on each of the lights instead",
                self.entity_id,
            )
        self._light_commands = async_get_light_command_slot(
            self.hass,
            self.driver.entry_id,
            self.entity_id,
            self._async_run_light_command,
            self._async_discard_curve,
            self._async_stop_curve,
            adaptive=self._adaptive_lighting_enabled,
        )
        if (
            state.state == STATE_OFF
            and not self._light_commands.busy
            and not self._light_commands.off_in_flight
        ):
            self._light_commands.awaiting_off = False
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
            warmest_kelvin, coldest_kelvin = self._entity_kelvin_range(attributes)
            entity_min_mireds: float = color_temperature_kelvin_to_mired(coldest_kelvin)
            entity_max_mireds: float = color_temperature_kelvin_to_mired(warmest_kelvin)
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
            cold_override = max_kelvin_to_mireds(max_kelvin) if max_kelvin else None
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

    def _supports_adaptive_lighting(self, attributes: Mapping[str, Any]) -> bool:
        """Return whether the option is on and the light can follow a curve."""
        color_modes = (
            attributes.get(LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES) or []
        )
        return bool(
            self.config.get(CONF_ADAPTIVE_LIGHTING)
            and not _is_group(attributes)
            and brightness_supported(color_modes)
            and (color_temp_supported(color_modes) or ColorMode.RGBWW in color_modes)
        )

    def _entity_kelvin_range(self, attributes: Mapping[str, Any]) -> tuple[int, int]:
        """Return the warmest and the coldest temperature of the light."""
        if (
            self.rgbww_supported
            and not self.color_temp_supported
            and (
                self._adaptive_lighting_enabled
                or CONF_MIN_COLOR_TEMP_KELVIN in self.config
                or CONF_MAX_COLOR_TEMP_KELVIN in self.config
                or CONF_RGB_BELOW_KELVIN in self.config
            )
            and (component := self.hass.data.get(DATA_INSTANCES, {}).get(LIGHT_DOMAIN))
            and isinstance(light := component.get_entity(self.entity_id), LightEntity)
        ):
            # An RGBWW light without the colour temperature mode publishes no
            # limits. These are the ones the light integration mixes with.
            return light.min_color_temp_kelvin, light.max_color_temp_kelvin
        return (
            attributes.get(
                LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN,
                DEFAULT_MIN_COLOR_TEMP,
            ),
            attributes.get(
                LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN,
                DEFAULT_MAX_COLOR_TEMP,
            ),
        )

    def _reload_values(self, attributes: Mapping[str, Any]) -> list[Any]:
        """Return the values whose change calls for a new accessory."""
        return [attributes.get(name) for name in self._reload_on_change_attrs]

    @override
    @callback
    def async_update_event_state_callback(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Rebuild the accessory when an opted-in light reports its colour modes."""
        new_state = event.data["new_state"]
        # Only a change confirms a power request. The state a replacement
        # accessory loads, or an attribute update, may be older than it.
        old_state = event.data["old_state"]
        if (
            new_state
            and new_state.state in (STATE_ON, STATE_OFF)
            and (old_state is None or old_state.state != new_state.state)
        ):
            if new_state.state == STATE_OFF:
                self._light_commands.pending_turn_off.clear()
                self._light_commands.awaiting_off = False
            else:
                self._deferred_colour.clear()
                self._light_commands.forget_turn_on()
        if (
            new_state
            and old_state
            and (
                new_state.state != old_state.state
                or any(
                    new_state.attributes.get(key) != old_state.attributes.get(key)
                    for key in LightEntityStateAttribute
                )
            )
        ):
            self._light_commands.observe_change(
                new_state.context,
                turned_off=new_state.state == STATE_OFF,
                colour_changed=old_state.state == new_state.state == STATE_ON
                and any(
                    new_state.attributes.get(key) is not None
                    and old_state.attributes.get(key) != new_state.attributes[key]
                    for key in (
                        LightEntityStateAttribute.COLOR_MODE,
                        LightEntityStateAttribute.COLOR_TEMP_KELVIN,
                        LightEntityStateAttribute.HS_COLOR,
                        LightEntityStateAttribute.XY_COLOR,
                        LightEntityStateAttribute.RGB_COLOR,
                        LightEntityStateAttribute.RGBW_COLOR,
                        LightEntityStateAttribute.RGBWW_COLOR,
                    )
                ),
            )
        if new_state and new_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            # The base class does not compare across an unavailable spell. A light
            # unavailable at startup had no colour modes, and one that comes back
            # with another range would still be written to in the old one.
            supported = self._supports_adaptive_lighting(new_state.attributes)
            self.outdated = supported != self._adaptive_lighting_enabled or (
                supported
                and self._reload_values(new_state.attributes) != self._built_with
            )
            if self.outdated:
                # The reload may have to wait for another accessory.
                self.async_forget_curve()
                self._async_discard_curve()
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
        self._light_commands.drop_curve(self.driver.entry_id)

    @override
    @callback
    def reset_accessory_state(self) -> None:
        """Forget the previous home's adaptive lighting schedule once unpaired."""
        super().reset_accessory_state()
        self._deferred_colour.clear()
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

    @callback
    def _async_stop_curve(self) -> None:
        """End the schedule, as a person chose a colour for the light."""
        if self.adaptive_lighting:
            self.adaptive_lighting.notify_manual_change()

    @property
    def turn_off_pending(self) -> bool:
        """Whether the curve still has to wait after a requested turn-off."""
        return self._light_commands.turn_off_blocks_curve

    @callback
    def async_set_adaptive_color_temperature(self, mireds: int) -> None:
        """Apply a colour temperature computed from the transition curve."""
        self._set_chars({CHAR_COLOR_TEMPERATURE: mireds})
        self._curve_temperature_pending = True

    def _set_chars(self, char_values: dict[str, Any]) -> None:
        _LOGGER.debug("Light _set_chars: %s", char_values)
        # A schedule shares the light service, so it arrives here too. Left in,
        # it would switch the light on.
        char_values = {
            char: value
            for char, value in char_values.items()
            if char not in ADAPTIVE_LIGHTING_CHARS
        }
        if not char_values:
            return
        if char_values.keys() & {CHAR_COLOR_TEMPERATURE, CHAR_HUE, CHAR_SATURATION}:
            # A colour from the Home app replaces the curve's one in the batch.
            self._curve_temperature_pending = False
            if not (self.adaptive_lighting and self.adaptive_lighting.applying):
                # HomeKit expects adaptive lighting to stop on a manual colour
                # change, whichever bridge it was written on.
                self._light_commands.stop_curves()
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
        curve = (
            self._curve_temperature_pending and CHAR_COLOR_TEMPERATURE in char_values
        )
        self._curve_temperature_pending = False
        events = []
        service = LightService.TURN_ON
        has_on = CHAR_ON in char_values
        state = self.hass.states.get(self.entity_id)
        entity_on = state is not None and state.state == STATE_ON

        # The Home app writes the colour of adaptive lighting to lights that are
        # off too. On its own it is not a request to turn one on.
        if self.adaptive_lighting and self._colour_write_would_switch_on_the_light(
            char_values, curve=curve
        ):
            _LOGGER.debug(
                "%s: ignoring colour only write %s, the light is off",
                self.entity_id,
                char_values,
            )
            if not curve:
                self._deferred_colour = char_values
            self.adaptive_lighting.discard_applied()
            return

        if self._deferred_colour and not curve:
            if (
                char_values.get(CHAR_ON) or char_values.get(CHAR_BRIGHTNESS)
            ) and not char_values.keys() & COLOR_ONLY_CHARS:
                char_values = self._deferred_colour | char_values
            self._deferred_colour = {}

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
        # Read before an On in this batch arms the flag again.
        turn_on_was_pending = self._light_commands.turn_on_unconfirmed
        if wants_turn_on:
            turn_on_token = self._light_commands.request_turn_on(entity_on=entity_on)

        if CHAR_BRIGHTNESS in char_values:
            if char_values[CHAR_BRIGHTNESS] == 0:
                if has_on:
                    events[-1] = "Set state to 0"
                else:
                    events.append("Set state to 0")
                service = LightService.TURN_OFF
            events.append(f"brightness at {char_values[CHAR_BRIGHTNESS]}%")

        if service == LightService.TURN_OFF:
            # A slow entity still reports on after the Off, and one that reads
            # off may still be on its way on.
            turn_off_token = self._light_commands.request_turn_off(
                confirmable=state is None
                or state.state != STATE_OFF
                or turn_on_was_pending
            )
            self._async_dispatch(
                LightCommand(
                    service,
                    self.driver.entry_id,
                    description=", ".join(events),
                    sets_colour=CHAR_COLOR_TEMPERATURE in char_values,
                    turn_off_token=turn_off_token,
                )
            )
            return

        self._async_dispatch(
            LightCommand(
                service,
                self.driver.entry_id,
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
        state = self.hass.states.get(self.entity_id)
        entity_on = state is not None and state.state == STATE_ON
        turn_off_blocks = (
            self._light_commands.turn_off_blocks_curve
            if curve
            else self._light_commands.turn_off_blocks_colour
        )
        return turn_off_blocks or (
            not entity_on and not self._light_commands.turn_on_unconfirmed
        )

    @callback
    def _async_dispatch(self, command: LightCommand) -> None:
        """Send the command through the queue of an adaptive light, or at once."""
        # A plain accessory only queues behind what an adaptive one left.
        if (
            self._adaptive_lighting_enabled
            or self._light_commands.busy
            or self._light_commands.has_abandoned_calls
        ):
            self._light_commands.submit(command)
            return
        self._light_commands.record(command)
        self._light_commands.track(
            self.hass.async_create_task(
                self._async_run_light_command(command), eager_start=True
            ),
            command.service,
        )

    async def _async_run_light_command(self, command: LightCommand) -> bool:
        """Send a command to the light, built from the newest state."""
        previous_temperature = curve_temperature = None
        if command.service == LightService.TURN_OFF:
            params: dict[str, Any] = {TargetKey.ENTITY_ID: self.entity_id}
            description = command.description
        else:
            # What the old accessory queued may hold colours this one lacks.
            char_values = {
                char: value
                for char, value in command.char_values.items()
                if char not in COLOR_ONLY_CHARS or char in self.chars
            }
            if not char_values:
                return True
            if self._colour_write_would_switch_on_the_light(
                char_values, curve=command.curve
            ):
                # The light went off while the colour waited for its turn.
                _LOGGER.debug(
                    "%s: dropping colour only write %s, the light is off",
                    self.entity_id,
                    char_values,
                )
                if self.adaptive_lighting:
                    self.adaptive_lighting.discard_applied()
                return True
            if command.curve:
                # Bulbs on the RGBWW/RGB paths do not report color_temp_kelvin,
                # so the state update would leave the characteristic stale.
                previous_temperature = self.char_color_temp.value
                self.char_color_temp.set_value(char_values[CHAR_COLOR_TEMPERATURE])
                curve_temperature = self.char_color_temp.value
            params, events = self._async_light_params(char_values)
            description = ", ".join(events)
            _LOGGER.debug(
                "Calling light service with params: %s -> %s",
                char_values,
                params,
            )
        succeeded = await self._async_call_light_service(
            command,
            params,
            description,
        )
        if (
            not succeeded
            and curve_temperature is not None
            # A newer write or a report of the light has the last word.
            and self.char_color_temp.value == curve_temperature
            and not self._reports_colour_temperature()
        ):
            self.char_color_temp.set_value(previous_temperature)
        return succeeded

    def _reports_colour_temperature(self) -> bool:
        """Whether the tile shows the temperature in the state of the light."""
        state = self.hass.states.get(self.entity_id)
        return (
            self.color_temp_supported
            and state is not None
            and state.attributes.get(LightEntityStateAttribute.COLOR_TEMP_KELVIN)
            is not None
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
        # Whether the channels carry the brightness, or none at all.
        brightness_in_colour = False
        full_scale_colour = False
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
                full_scale_colour = True
                # The light helper converts rgb_color to RGBW/RGBWW by moving
                # the common part into the white channels, which would light
                # the white LEDs. Send the calibrated colour on the colour
                # channels only, when the light has no RGB mode of its own.
                if ColorMode.RGB in self.color_modes:
                    params[LightServiceArgument.RGB_COLOR] = rgb
                elif self.rgbww_supported:
                    params[LightServiceArgument.RGBWW_COLOR] = (*rgb, 0, 0)
                elif self.rgbw_supported:
                    params[LightServiceArgument.RGBW_COLOR] = (*rgb, 0)
                else:
                    params[LightServiceArgument.RGB_COLOR] = rgb
            elif self.color_temp_supported:
                params[LightServiceArgument.COLOR_TEMP_KELVIN] = (
                    color_temperature_mired_to_kelvin(temp)
                )
            elif self.rgbww_supported:
                # A light may dim apart from its channels, and would keep its old
                # brightness while the curve writes.
                full_scale_colour = self._adaptive_lighting_enabled
                brightness_in_colour = not full_scale_colour
                params[LightServiceArgument.RGBWW_COLOR] = color_temperature_to_rgbww(
                    color_temperature_mired_to_kelvin(temp),
                    255 if full_scale_colour else bright_val,
                    color_temperature_mired_to_kelvin(self._entity_max_mireds),
                    color_temperature_mired_to_kelvin(self._entity_min_mireds),
                )
            elif self.rgbw_supported:
                params[LightServiceArgument.RGBW_COLOR] = (*(0,) * 3, bright_val)
                brightness_in_colour = True
            elif self.white_supported:
                params[LightServiceArgument.WHITE] = True
                if not brightness_pct:
                    params[LightServiceArgument.BRIGHTNESS] = bright_val

        elif CHAR_HUE in char_values or CHAR_SATURATION in char_values:
            hue_sat = (
                char_values.get(CHAR_HUE, self.char_hue.value),
                char_values.get(CHAR_SATURATION, self.char_saturation.value),
            )
            _LOGGER.debug("%s: Set hs_color to %s", self.entity_id, hue_sat)
            events.append(f"set color at {hue_sat}")
            params[LightServiceArgument.HS_COLOR] = hue_sat

        if full_scale_colour and not brightness_pct:
            # The colour is full scale. Without a brightness some integrations
            # apply it as is and raise a dimmed bulb to full output.
            brightness_pct = self.char_brightness.value
        if brightness_pct and not brightness_in_colour:
            params[LightServiceArgument.BRIGHTNESS_PCT] = brightness_pct

        return params, events

    def _group_members(self) -> dict[LightCommandSlot, bool]:
        """Return exposed members, including lights in nested groups."""
        slots = self.hass.data[DATA_LIGHT_COMMANDS]
        members: dict[LightCommandSlot, bool] = {}
        todo = [self.entity_id]
        seen = set(todo)
        while todo:
            state = self.hass.states.get(todo.pop())
            if not state:
                continue
            for key in (ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES):
                ids = state.attributes.get(key)
                if not isinstance(ids, (tuple, list, set, frozenset)):
                    continue
                for entity_id in ids:
                    if not isinstance(entity_id, str) or entity_id in seen:
                        continue
                    seen.add(entity_id)
                    todo.append(entity_id)
                    if slot := slots.get(entity_id):
                        members[slot] = not self.hass.states.is_state(
                            entity_id, STATE_OFF
                        )
        return members

    async def _async_call_light_service(
        self,
        command: LightCommand,
        params: dict[str, Any],
        value: str,
    ) -> bool:
        """Wait only for calls that preceded this group request."""
        context = self._light_commands.begin_call()
        members: dict[LightCommandSlot, LightCommand] = {}
        earlier: set[asyncio.Task[bool]] = set()
        if group := self._group_members():
            task = asyncio.current_task()
            assert task is not None
            for slot, entity_on in group.items():
                calls, members[slot] = slot.reserve_group_call(
                    command, task, entity_on=entity_on
                )
                earlier.update(calls)
        succeeded = False
        try:
            pending: set[asyncio.Task[bool]] = set()
            if earlier:
                _, pending = await asyncio.wait(
                    earlier, timeout=LIGHT_CALL_ABANDON_TIMEOUT
                )
            for slot, member in members.items():
                slot.group_call_started(member, context, pending)
            succeeded = await self.async_call_service_and_wait(
                LIGHT_DOMAIN,
                command.service,
                params,
                value,
                fire_event=not (command.curve_only or command.repeat),
                context=context,
            )
        finally:
            for slot, member in ((self._light_commands, command), *members.items()):
                slot.end_call(context)
                slot.power_call_finished(
                    member.turn_on_token, member.turn_off_token, succeeded=succeeded
                )
        if not succeeded and command.sets_colour and self.adaptive_lighting:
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
