"""Class to hold all light accessories."""

from datetime import datetime
import logging
from typing import Any, override

from pyhap.characteristic import Characteristic
from pyhap.const import CATEGORY_LIGHTBULB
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
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN, TargetKey
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HassJobType,
    State,
    callback,
)
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util.color import (
    color_temperature_kelvin_to_mired,
    color_temperature_mired_to_kelvin,
    color_temperature_to_hs,
    color_temperature_to_rgbww,
)

from .accessories import TYPES, HomeAccessory
from .const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_CONFIGURED_NAME,
    CHAR_HUE,
    CHAR_NAME,
    CHAR_ON,
    CHAR_SATURATION,
    PROP_MAX_VALUE,
    PROP_MIN_VALUE,
    SERV_LIGHTBULB,
)
from .util import cleanup_member_name_for_homekit, get_min_max, group_member_ids

_LOGGER = logging.getLogger(__name__)


CHANGE_COALESCE_TIME_WINDOW = 0.01

DEFAULT_MIN_COLOR_TEMP = 2000  # 500 mireds
DEFAULT_MAX_COLOR_TEMP = 6500  # 153 mireds

COLOR_MODES_WITH_WHITES = {ColorMode.RGBW, ColorMode.RGBWW, ColorMode.WHITE}


RELOAD_ON_CHANGE_ATTRS = (
    LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES,
    LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN,
    LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN,
)


@TYPES.register("Light")
class Light(HomeAccessory):
    """Generate a Light accessory for a light entity.

    Currently supports: state, brightness, color temperature, rgb_color.
    """

    def __init__(self, *args: Any) -> None:
        """Initialize a new Light accessory object."""
        super().__init__(*args, category=CATEGORY_LIGHTBULB)
        self._reload_on_change_attrs.extend(RELOAD_ON_CHANGE_ATTRS)
        state = self.hass.states.get(self.entity_id)
        assert state
        self.lightbulb = Lightbulb(self, state)

    @property
    def chars(self) -> list[str]:
        """Return the optional characteristics of the lightbulb."""
        return self.lightbulb.chars

    @property
    def min_mireds(self) -> float:
        """Return the minimum color temperature of the lightbulb."""
        return self.lightbulb.min_mireds

    @property
    def max_mireds(self) -> float:
        """Return the maximum color temperature of the lightbulb."""
        return self.lightbulb.max_mireds

    @property
    def char_on(self) -> Characteristic:
        """Return the on characteristic of the lightbulb."""
        return self.lightbulb.char_on

    @property
    def char_brightness(self) -> Characteristic:
        """Return the brightness characteristic of the lightbulb."""
        return self.lightbulb.char_brightness

    @property
    def char_color_temp(self) -> Characteristic:
        """Return the color temperature characteristic of the lightbulb."""
        return self.lightbulb.char_color_temp

    @property
    def char_hue(self) -> Characteristic:
        """Return the hue characteristic of the lightbulb."""
        return self.lightbulb.char_hue

    @property
    def char_saturation(self) -> Characteristic:
        """Return the saturation characteristic of the lightbulb."""
        return self.lightbulb.char_saturation

    @callback
    @override
    def async_update_state(self, new_state: State) -> None:
        """Update light after state change."""
        self.lightbulb.async_update_state(new_state)


@TYPES.register("MultiLight")
class MultiLight(HomeAccessory):
    """Generate a Light accessory with one lightbulb per light group member."""

    def __init__(self, *args: Any) -> None:
        """Initialize a MultiLight accessory object."""
        super().__init__(*args, category=CATEGORY_LIGHTBULB)
        state = self.hass.states.get(self.entity_id)
        assert state

        # A lightbulb needs the color modes of its light, so we leave out members
        # without a state until they have one and the accessory reloads
        self.member_ids = group_member_ids(state)
        self.lightbulbs: dict[str, Lightbulb] = {}
        for member_id in self.member_ids:
            if (member_state := self.hass.states.get(member_id)) is None:
                _LOGGER.warning(
                    "%s: Light state missing: %s", self.entity_id, member_id
                )
                continue
            self.lightbulbs[member_id] = Lightbulb(
                self,
                member_state,
                cleanup_member_name_for_homekit(member_state.name, member_id),
            )

    @callback
    @pyhap_callback  # type: ignore[untyped-decorator]
    @override
    def run(self) -> None:
        """Handle accessory driver started event.

        Run inside the Home Assistant event loop.
        """
        # The reload replaces this accessory before it returns, so we skip subscribing
        state = self.hass.states.get(self.entity_id)
        member_states = [
            self.hass.states.get(member_id) for member_id in self.member_ids
        ]
        if self._members_changed(state) or self._lightbulbs_outdated(member_states):
            self.async_reload()
            return
        self._subscriptions.append(
            async_track_state_change_event(
                self.hass,
                self.member_ids,
                self._async_update_member_event,
                job_type=HassJobType.Callback,
            )
        )
        super().run()

    @callback
    def _async_update_member_event(self, event: Event[EventStateChangedData]) -> None:
        """Handle state change event listener callback."""
        self._async_update_members([event.data["new_state"]])

    @callback
    @override
    def async_update_state_callback(self, new_state: State | None) -> None:
        """Reload when the group members change, before unknown states are skipped."""
        if self._members_changed(new_state):
            self.async_reload()
            return
        if new_state is not None and new_state.state == STATE_UNKNOWN:
            # The base callback skips unknown states, but members have states of their own
            self.async_update_state(new_state)
            return
        super().async_update_state_callback(new_state)

    def _members_changed(self, state: State | None) -> bool:
        """Return if the group lists other members than the accessory was built with."""
        # Editing a group helper makes it unavailable, which the base reload check skips,
        # and a group in all mode comes back unknown while a member is unavailable.
        # Without members, it was built while unavailable or is not a group at all.
        return (
            state is not None
            and state.state != STATE_UNAVAILABLE
            and (not self.member_ids or group_member_ids(state) != self.member_ids)
        )

    @callback
    @override
    def async_update_state(self, new_state: State) -> None:
        """Sync every lightbulb, since the group state does not describe them."""
        # A member can change between building the accessory and subscribing to it
        self._async_update_members(
            [self.hass.states.get(member_id) for member_id in self.member_ids]
        )

    @callback
    def _async_update_members(self, member_states: list[State | None]) -> None:
        """Sync known members, or reload when a lightbulb is missing or outdated."""
        if self._lightbulbs_outdated(member_states):
            self.async_reload()
            return
        for state in known_states(member_states):
            self.lightbulbs[state.entity_id].async_update_state(state)

    def _lightbulbs_outdated(self, member_states: list[State | None]) -> bool:
        """Return if a known member has no lightbulb, or one built for other color modes."""
        # We compare with the state each lightbulb was built from, because a light that
        # was unavailable at startup gets its color modes once it comes back
        return any(
            (lightbulb := self.lightbulbs.get(state.entity_id)) is None
            or lightbulb.capabilities != light_capabilities(state)
            for state in known_states(member_states)
        )


def known_states(states: list[State | None]) -> list[State]:
    """Return the states that are neither missing, unavailable nor unknown."""
    return [
        state
        for state in states
        if state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    ]


def light_capabilities(state: State) -> tuple[Any, ...]:
    """Return the light attributes that decide which characteristics a lightbulb has."""
    return tuple(state.attributes.get(attr) for attr in RELOAD_ON_CHANGE_ATTRS)


class Lightbulb:
    """Sync a Lightbulb service of an accessory with a light entity."""

    def __init__(
        self, accessory: HomeAccessory, state: State, name: str | None = None
    ) -> None:
        """Add the Lightbulb service for the light entity to the accessory.

        A name is only needed when the accessory has more than one lightbulb.
        """
        self.accessory = accessory
        self.hass = accessory.hass
        self.entity_id = state.entity_id
        self.capabilities = light_capabilities(state)
        self.chars: list[str] = []
        self._event_timer: CALLBACK_TYPE | None = None
        self._pending_events: dict[str, Any] = {}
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

        unique_id = None
        if name is not None:
            self.chars.extend([CHAR_NAME, CHAR_CONFIGURED_NAME])
            unique_id = self.entity_id
        serv_light = accessory.add_preload_service(
            SERV_LIGHTBULB, self.chars, unique_id=unique_id
        )
        if name is not None:
            serv_light.configure_char(CHAR_NAME, value=name)
            serv_light.configure_char(CHAR_CONFIGURED_NAME, value=name)
        self.char_on = serv_light.configure_char(CHAR_ON, value=0)

        if self.brightness_supported:
            # Initial value is set to 100 because 0 is a special
            # value (off). 100 is an arbitrary non-zero value. It
            # is updated immediately by async_update_state to set
            # to the correct initial value.
            self.char_brightness = serv_light.configure_char(CHAR_BRIGHTNESS, value=100)

        if CHAR_COLOR_TEMPERATURE in self.chars:
            min_mireds = color_temperature_kelvin_to_mired(
                attributes.get(
                    LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN,
                    DEFAULT_MAX_COLOR_TEMP,
                )
            )
            max_mireds = color_temperature_kelvin_to_mired(
                attributes.get(
                    LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN,
                    DEFAULT_MIN_COLOR_TEMP,
                )
            )
            # Ensure min is less than max
            self.min_mireds, self.max_mireds = get_min_max(min_mireds, max_mireds)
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

        # Values restored after a rejected write. We leave out the name, so restoring them
        # never undoes a rename in Apple Home
        self.last_values: dict[Characteristic, Any] = {
            char: char.value
            for char in serv_light.characteristics
            if char.display_name not in (CHAR_NAME, CHAR_CONFIGURED_NAME)
        }
        self.async_update_state(state)
        serv_light.setter_callback = self._set_chars

    def _set_chars(self, char_values: dict[str, Any]) -> None:
        _LOGGER.debug("Light _set_chars: %s", char_values)
        # Renaming a lightbulb in Apple Home only writes its name, so there is no
        # service to call, and the turn_on default would turn the light on
        char_values = {
            char: value
            for char, value in char_values.items()
            if char != CHAR_CONFIGURED_NAME
        }
        if not char_values:
            return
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
        state = self.hass.states.get(self.entity_id)
        if state is not None and state.state == STATE_UNAVAILABLE:
            # The light service skips unavailable entities, so we show the last values again
            self._async_restore_last_values()
            return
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
            self._async_call_light_service(
                service, {TargetKey.ENTITY_ID: self.entity_id}, ", ".join(events)
            )
            return

        # Handle white channels
        if CHAR_COLOR_TEMPERATURE in char_values:
            temp = char_values[CHAR_COLOR_TEMPERATURE]
            events.append(f"color temperature at {temp}")
            bright_val = round(
                ((brightness_pct or self.char_brightness.value) * 255) / 100
            )
            if self.color_temp_supported:
                params[LightServiceArgument.COLOR_TEMP_KELVIN] = (
                    color_temperature_mired_to_kelvin(temp)
                )
            elif self.rgbww_supported:
                params[LightServiceArgument.RGBWW_COLOR] = color_temperature_to_rgbww(
                    color_temperature_mired_to_kelvin(temp),
                    bright_val,
                    color_temperature_mired_to_kelvin(self.max_mireds),
                    color_temperature_mired_to_kelvin(self.min_mireds),
                )
            elif self.rgbw_supported:
                params[LightServiceArgument.RGBW_COLOR] = (*(0,) * 3, bright_val)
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

        if (
            brightness_pct
            and LightServiceArgument.RGBWW_COLOR not in params
            and LightServiceArgument.RGBW_COLOR not in params
        ):
            params[LightServiceArgument.BRIGHTNESS_PCT] = brightness_pct

        _LOGGER.debug(
            "Calling light service with params: %s -> %s", char_values, params
        )
        self._async_call_light_service(service, params, ", ".join(events))

    @callback
    def _async_call_light_service(
        self, service: LightService, params: dict[str, Any], value: str
    ) -> None:
        """Call the light service without waiting for it to finish."""
        self.hass.async_create_task(
            self._async_call_light_service_and_wait(service, params, value),
            eager_start=True,
        )

    async def _async_call_light_service_and_wait(
        self, service: LightService, params: dict[str, Any], value: str
    ) -> None:
        """Call the light service, and show the last values again if it fails."""
        if not await self.accessory.async_call_service_and_wait(
            LIGHT_DOMAIN, service, params, value
        ):
            # The resync after a failure skips the brightness and color a light that is
            # off doesn't report, so we restore them from the values it last reported
            self._async_restore_last_values()

    @callback
    def _async_restore_last_values(self) -> None:
        """Show the values last synced from the light state again."""
        for char, value in self.last_values.items():
            char.set_value(value)

    @callback
    def async_update_state(self, new_state: State) -> None:
        """Update the lightbulb after a state change of the light entity."""
        # Handle State
        state = new_state.state
        attributes = new_state.attributes
        color_mode = attributes.get(LightEntityStateAttribute.COLOR_MODE)
        self._async_sync_char(self.char_on, int(state == STATE_ON))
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
            self._async_sync_char(self.char_brightness, brightness)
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
                self._async_sync_char(self.char_hue, round(hue, 0))
                self._async_sync_char(self.char_saturation, round(saturation, 0))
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
                self._async_sync_char(self.char_color_temp, round(color_temp, 0))
                if color_mode_changed:
                    self.char_color_temp.notify()

    @callback
    def _async_sync_char(self, char: Characteristic, value: Any) -> None:
        """Set a value from the light state, and save it for a rejected write."""
        char.set_value(value)
        self.last_values[char] = char.value
