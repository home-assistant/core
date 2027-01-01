"""Class to hold all light accessories."""

from asyncio import Task, current_task
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any, override

from pyhap.adaptive_lighting import (
    ADAPTIVE_LIGHTING_CHARS,
    STATE_KEY,
    AdaptiveLightingController,
)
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
from homeassistant.const import ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES, STATE_ON, TargetKey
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
    match_max_scale,
)

from .accessories import TYPES, HomeAccessory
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
    PROP_MAX_VALUE,
    PROP_MIN_VALUE,
    SERV_LIGHTBULB,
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


_GROUP_ATTRIBUTES = (ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES)
_HUE_GROUP_ATTRIBUTE = "is_hue_group"
_COLOR_ATTRIBUTES = (
    LightEntityStateAttribute.COLOR_MODE,
    LightEntityStateAttribute.COLOR_TEMP_KELVIN,
    LightEntityStateAttribute.HS_COLOR,
    LightEntityStateAttribute.RGB_COLOR,
    LightEntityStateAttribute.RGBW_COLOR,
    LightEntityStateAttribute.RGBWW_COLOR,
    LightEntityStateAttribute.XY_COLOR,
)


class _LightServiceDelegate(ServiceDelegate):  # type: ignore[misc]
    """Forward grouped writes after HAP-python checks the service write."""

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
        if self.config.get(CONF_ADAPTIVE_LIGHTING):
            self._reload_on_change_attrs.extend(
                (*_GROUP_ATTRIBUTES, _HUE_GROUP_ATTRIBUTE)
            )
        self.chars = []
        self._event_timer: CALLBACK_TYPE | None = None
        self._pending_events: dict[str, Any] = {}
        self._write_task: Task[None] | None = None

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

        is_group = attributes.get(_HUE_GROUP_ATTRIBUTE) or any(
            attributes.get(attr) is not None for attr in _GROUP_ATTRIBUTES
        )
        adaptive_requested = bool(self.config.get(CONF_ADAPTIVE_LIGHTING))
        if adaptive_requested and is_group:
            _LOGGER.warning(
                "%s: ignoring adaptive_lighting because it is not supported on groups",
                self.entity_id,
            )
        adaptive = (
            adaptive_requested
            and self.brightness_supported
            and (self.color_temp_supported or self.rgbww_supported)
            and not is_group
        )
        if adaptive:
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
            self.min_mireds, self.max_mireds = self._color_temperature_range(
                attributes, adaptive=adaptive
            )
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
        if adaptive:
            self.adaptive_lighting = AdaptiveLightingController(
                serv_light,
                loop=self.driver.loop,
                on_apply_temperature=self._apply_adaptive_temperature,
            )
        self.async_update_state(state)
        serv_light.delegate = _LightServiceDelegate(
            self._set_chars, serv_light.delegate
        )

    def _color_temperature_range(
        self, attributes: Mapping[str, Any], *, adaptive: bool
    ) -> tuple[float, float]:
        """Get the HomeKit range while retaining the bulb's white channel limits."""
        warmest, coldest = self._entity_kelvin_range(attributes, adaptive=adaptive)
        # In mireds, the coldest temperature is the lower bound.
        self._entity_min_mireds, self._entity_max_mireds = get_min_max(
            color_temperature_kelvin_to_mired(coldest),
            color_temperature_kelvin_to_mired(warmest),
        )
        warm = self.config.get(CONF_MIN_COLOR_TEMP_KELVIN)
        cold = self.config.get(CONF_MAX_COLOR_TEMP_KELVIN)
        low = self._entity_min_mireds if cold is None else max_kelvin_to_mireds(cold)
        high = (
            self._entity_max_mireds
            if warm is None
            else color_temperature_kelvin_to_mired(warm)
        )
        if low > high:
            _LOGGER.warning(
                "%s: ignoring HomeKit overrides that invert the colour temperature range",
                self.entity_id,
            )
            low, high = self._entity_min_mireds, self._entity_max_mireds
        return low, high if self.color_temp_supported or self.rgbww_supported else low

    def _entity_kelvin_range(
        self, attributes: Mapping[str, Any], *, adaptive: bool
    ) -> tuple[int, int]:
        """Return the warmest and the coldest temperature of the light."""
        if (
            self.rgbww_supported
            and not self.color_temp_supported
            and (
                adaptive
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

    def _warm_rgb_color(self, mireds: int) -> tuple[int, ...] | None:
        """Blend from the calibrated white floor toward the warm RGB colour."""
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

    @override
    @callback
    @pyhap_callback  # type: ignore[untyped-decorator]
    def run(self) -> None:
        """Start the accessory and restore its schedule."""
        super().run()
        self._async_drain_writes()
        if self.adaptive_lighting:
            self.adaptive_lighting.restore()
        else:
            self._clear_saved_schedule()

    @override
    @callback
    def async_stop(self, *, keep_pending_writes: bool = False) -> None:
        """Stop updates and retain pending writes only for accessory replacement."""
        super().async_stop()
        if self.adaptive_lighting:
            self.adaptive_lighting.stop()
        if self._event_timer is not None:
            self._event_timer()
            self._event_timer = None
        if not keep_pending_writes or not (self.adaptive_lighting or self._write_task):
            self._pending_events.clear()

    @callback
    def async_take_over_writes(self, previous: Light) -> None:
        """Inherit the prior accessory's pending batch and any in-flight call."""
        self._pending_events = {
            char: value
            for char, value in previous._pending_events.items()
            if char == CHAR_ON
            or char in self.chars
            or (char == CHAR_BRIGHTNESS and value == 0)
        }
        previous._pending_events.clear()
        if CHAR_COLOR_TEMPERATURE in self._pending_events:
            self._pending_events[CHAR_COLOR_TEMPERATURE] = (
                self.char_color_temp.to_valid_value(
                    self._pending_events[CHAR_COLOR_TEMPERATURE]
                )
            )
        if (task := previous._write_task) is not None and not task.done():
            self._write_task = task
            task.add_done_callback(self._async_previous_write_finished)

    @callback
    def _async_previous_write_finished(self, _task: Task[None]) -> None:
        self._write_task = None
        self._async_drain_writes()

    def _async_drain_writes(self) -> None:
        if (
            self._subscriptions
            and self._pending_events
            and self._write_task is None
            and self._event_timer is None
        ):
            self._async_send_events(dt_util.utcnow())

    @override
    @callback
    def async_reload(self) -> None:
        """Pause the schedule while this accessory is being replaced."""
        if self.adaptive_lighting:
            self.adaptive_lighting.stop()
        super().async_reload()

    @override
    @callback
    def reset_accessory_state(self) -> None:
        """Forget the schedule when the bridge is unpaired."""
        super().reset_accessory_state()
        if self.adaptive_lighting:
            self.adaptive_lighting.disable("unpaired")
        self._clear_saved_schedule()

    def _clear_saved_schedule(self) -> None:
        if (
            self.aid is not None
            and self.driver.accessory_state(self.aid).pop(STATE_KEY, None) is not None
        ):
            self.driver.async_persist()

    @override
    @callback
    def async_update_event_state_callback(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Re-evaluate the schedule after updating the brightness characteristic."""
        super().async_update_event_state_callback(event)
        self._update_schedule(event.data["old_state"], event.data["new_state"])

    def _update_schedule(self, old: State | None, new: State | None) -> None:
        if not (controller := self.adaptive_lighting):
            return
        if new is None or new.state != STATE_ON:
            controller.discard_applied()
        elif (
            old is None
            or old.state != STATE_ON
            or old.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
            != new.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
        ):
            controller.update_now()
        elif any(
            old.attributes.get(key) != new.attributes.get(key)
            for key in _COLOR_ATTRIBUTES
        ):
            # An unchanged curve point may no longer match the light.
            controller.discard_applied()

    @callback
    def _apply_adaptive_temperature(self, mireds: int) -> None:
        """Send a schedule point only when the light is on and ready."""
        if TYPE_CHECKING:
            assert self.adaptive_lighting is not None
        if (
            self._write_task is not None
            or self._pending_events
            or not self.char_on.value
        ):
            self.adaptive_lighting.discard_applied()
            return

        self._send_write(
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: self.entity_id},
            temperature=mireds,
        )

    @callback
    def _set_chars(self, char_values: dict[str, Any]) -> None:
        char_values = {
            char: value
            for char, value in char_values.items()
            if char not in ADAPTIVE_LIGHTING_CHARS
        }
        if not char_values:
            return
        if self.adaptive_lighting and char_values.keys() & {CHAR_HUE, CHAR_SATURATION}:
            self.adaptive_lighting.disable("manual colour change")
        if self.adaptive_lighting or self._write_task is not None:
            # Clear an Off from an earlier write while retaining same-write precedence.
            if (
                char_values.get(CHAR_ON)
                and CHAR_BRIGHTNESS not in char_values
                and self._pending_events.get(CHAR_BRIGHTNESS) == 0
            ):
                self._pending_events.pop(CHAR_BRIGHTNESS)
            if (
                char_values.get(CHAR_BRIGHTNESS)
                and CHAR_ON not in char_values
                and self._pending_events.get(CHAR_ON) == 0
            ):
                self._pending_events.pop(CHAR_ON)
        _LOGGER.debug("Light _set_chars: %s", char_values)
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
        self._event_timer = None
        if self._write_task is not None:
            return
        char_values = self._pending_events
        self._pending_events = {}
        events = []
        service = LightService.TURN_ON
        params: dict[str, Any] = {TargetKey.ENTITY_ID: self.entity_id}
        has_on = CHAR_ON in char_values

        if has_on:
            if not char_values[CHAR_ON]:
                service = LightService.TURN_OFF
            events.append(f"Set state to {char_values[CHAR_ON]}")

        brightness_pct = None
        if CHAR_BRIGHTNESS in char_values:
            if char_values[CHAR_BRIGHTNESS] == 0:
                if has_on:
                    events[-1] = "Set state to 0"
                else:
                    events.append("Set state to 0")
                service = LightService.TURN_OFF
            else:
                brightness_pct = char_values[CHAR_BRIGHTNESS]
            events.append(f"brightness at {char_values[CHAR_BRIGHTNESS]}%")

        if service == LightService.TURN_OFF:
            if self.adaptive_lighting:
                self.char_on.set_value(0)
            self._send_write(service, params, ", ".join(events))
            return

        if CHAR_COLOR_TEMPERATURE in char_values:
            temp = char_values[CHAR_COLOR_TEMPERATURE]
            events.append(f"color temperature at {temp}")
            params.update(self._temperature_params(temp, brightness_pct))

        elif CHAR_HUE in char_values or CHAR_SATURATION in char_values:
            hue_sat = (
                char_values.get(CHAR_HUE, self.char_hue.value),
                char_values.get(CHAR_SATURATION, self.char_saturation.value),
            )
            _LOGGER.debug("%s: Set hs_color to %s", self.entity_id, hue_sat)
            events.append(f"set color at {hue_sat}")
            params[LightServiceArgument.HS_COLOR] = hue_sat

        if brightness_pct and CHAR_COLOR_TEMPERATURE not in char_values:
            params[LightServiceArgument.BRIGHTNESS_PCT] = brightness_pct

        self._send_write(service, params, ", ".join(events))

    def _temperature_params(
        self, mireds: int, brightness_pct: int | None
    ) -> dict[str, Any]:
        """Translate both scheduled and manual temperatures into a light action."""
        kelvin = color_temperature_mired_to_kelvin(mireds)
        level = brightness_pct or self.char_brightness.value
        brightness = round(level * 255 / 100)

        params: dict[str, Any]
        if (rgb := self._warm_rgb_color(mireds)) is not None:
            params = {LightServiceArgument.RGB_COLOR: rgb}
            if ColorMode.RGB not in self.color_modes:
                if self.rgbww_supported:
                    params = {LightServiceArgument.RGBWW_COLOR: (*rgb, 0, 0)}
                elif self.rgbw_supported:
                    params = {LightServiceArgument.RGBW_COLOR: (*rgb, 0)}
            brightness_pct = level
        elif self.color_temp_supported:
            params = {LightServiceArgument.COLOR_TEMP_KELVIN: kelvin}
        elif self.rgbww_supported:
            if self.adaptive_lighting:
                brightness_pct, brightness = level, 255
            else:
                brightness_pct = None
            params = {
                LightServiceArgument.RGBWW_COLOR: color_temperature_to_rgbww(
                    kelvin,
                    brightness,
                    color_temperature_mired_to_kelvin(self._entity_max_mireds),
                    color_temperature_mired_to_kelvin(self._entity_min_mireds),
                )
            }
        elif self.rgbw_supported:
            return {LightServiceArgument.RGBW_COLOR: (0, 0, 0, brightness)}
        else:
            params = {LightServiceArgument.WHITE: True}
            if not brightness_pct:
                params[LightServiceArgument.BRIGHTNESS] = brightness

        if self.adaptive_lighting and (
            rgbww := params.get(LightServiceArgument.RGBWW_COLOR)
        ):
            # RGBWW integrations that derive brightness from the highest channel
            # apply brightness separately from the ratio of the white channels.
            params[LightServiceArgument.RGBWW_COLOR] = match_max_scale((255,), rgbww)
        if brightness_pct:
            params[LightServiceArgument.BRIGHTNESS_PCT] = brightness_pct
        return params

    def _send_write(
        self,
        service: LightService,
        params: dict[str, Any],
        description: str | None = None,
        *,
        temperature: int | None = None,
    ) -> None:
        if self.adaptive_lighting is None:
            self.async_call_service(LIGHT_DOMAIN, service, params, description)
            return
        self.hass.async_create_task(
            self._async_write(service, params, description, temperature),
            eager_start=True,
        )

    def _adaptive_temperature_params(
        self, temperature: int, state: State
    ) -> dict[str, Any]:
        params = self._temperature_params(temperature, None)
        if LightServiceArgument.BRIGHTNESS_PCT in params and (
            brightness := state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
        ):
            params.pop(LightServiceArgument.BRIGHTNESS_PCT)
            params[LightServiceArgument.BRIGHTNESS] = brightness
        return params

    async def _async_write(
        self,
        service: LightService,
        params: dict[str, Any],
        description: str | None,
        temperature: int | None,
    ) -> None:
        """Serialize writes for an adaptive accessory and drain its manual batch."""
        if TYPE_CHECKING:
            assert self.adaptive_lighting is not None
        if not self._subscriptions:
            return
        old_state = self.hass.states.get(self.entity_id)
        if temperature is not None:
            if (
                old_state is None
                or old_state.state != STATE_ON
                or not self.adaptive_lighting.transition
            ):
                self.adaptive_lighting.discard_applied()
                return
            params.update(self._adaptive_temperature_params(temperature, old_state))

        self._write_task = current_task()
        try:
            succeeded = await self.async_call_service_and_wait(
                LIGHT_DOMAIN,
                service,
                params,
                description,
                fire_event=temperature is None,
            )
        finally:
            self._write_task = None
        if not self._subscriptions:
            return
        if temperature is not None and not succeeded:
            self.adaptive_lighting.discard_applied()
        if self._pending_events:
            self._async_drain_writes()
            return

        new_state = self.hass.states.get(self.entity_id)
        if temperature is not None:
            if (
                succeeded
                and self.adaptive_lighting.transition
                and new_state
                and new_state.state == STATE_ON
            ):
                self.char_color_temp.set_value(temperature)
        elif succeeded and service == LightService.TURN_ON:
            # A synchronous light may report brightness before its service returns.
            self._update_schedule(old_state, new_state)

    @callback
    @override
    def async_update_state(self, new_state: State) -> None:
        """Update light after state change."""
        # Handle State
        state = new_state.state
        attributes = new_state.attributes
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
