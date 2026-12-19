"""Reproduce an Light state."""

import asyncio
from collections.abc import Iterable, Mapping
import logging
from typing import Any, NamedTuple, cast

from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers.state import ReproduceStateOption

from .const import (
    DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)

_LOGGER = logging.getLogger(__name__)

VALID_STATES = {STATE_ON, STATE_OFF}

# Each entry maps a state attribute to the service data parameter used to restore it.
ATTR_GROUP: list[tuple[LightEntityStateAttribute, str]] = [
    (LightEntityStateAttribute.BRIGHTNESS, LightServiceArgument.BRIGHTNESS),
    (LightEntityStateAttribute.EFFECT, LightServiceArgument.EFFECT),
]

COLOR_GROUP: list[tuple[LightEntityStateAttribute, str]] = [
    (LightEntityStateAttribute.HS_COLOR, LightServiceArgument.HS_COLOR),
    (
        LightEntityStateAttribute.COLOR_TEMP_KELVIN,
        LightServiceArgument.COLOR_TEMP_KELVIN,
    ),
    (LightEntityStateAttribute.RGB_COLOR, LightServiceArgument.RGB_COLOR),
    (LightEntityStateAttribute.RGBW_COLOR, LightServiceArgument.RGBW_COLOR),
    (LightEntityStateAttribute.RGBWW_COLOR, LightServiceArgument.RGBWW_COLOR),
    (LightEntityStateAttribute.XY_COLOR, LightServiceArgument.XY_COLOR),
]


class ColorModeAttr(NamedTuple):
    """Map service data parameter to state attribute for a color mode."""

    parameter: str
    state_attr: LightEntityStateAttribute


COLOR_MODE_TO_ATTRIBUTE = {
    ColorMode.COLOR_TEMP: ColorModeAttr(
        LightServiceArgument.COLOR_TEMP_KELVIN,
        LightEntityStateAttribute.COLOR_TEMP_KELVIN,
    ),
    ColorMode.HS: ColorModeAttr(
        LightServiceArgument.HS_COLOR, LightEntityStateAttribute.HS_COLOR
    ),
    ColorMode.RGB: ColorModeAttr(
        LightServiceArgument.RGB_COLOR, LightEntityStateAttribute.RGB_COLOR
    ),
    ColorMode.RGBW: ColorModeAttr(
        LightServiceArgument.RGBW_COLOR, LightEntityStateAttribute.RGBW_COLOR
    ),
    ColorMode.RGBWW: ColorModeAttr(
        LightServiceArgument.RGBWW_COLOR, LightEntityStateAttribute.RGBWW_COLOR
    ),
    ColorMode.WHITE: ColorModeAttr(
        LightServiceArgument.WHITE, LightEntityStateAttribute.BRIGHTNESS
    ),
    ColorMode.XY: ColorModeAttr(
        LightServiceArgument.XY_COLOR, LightEntityStateAttribute.XY_COLOR
    ),
}


def _color_mode_same(cur_state: State, state: State) -> bool:
    """Test if color_mode is same."""
    cur_color_mode = cur_state.attributes.get(
        LightEntityStateAttribute.COLOR_MODE, ColorMode.UNKNOWN
    )
    saved_color_mode = state.attributes.get(
        LightEntityStateAttribute.COLOR_MODE, ColorMode.UNKNOWN
    )

    # Guard for scenes etc. which where created before color modes were introduced
    if saved_color_mode == ColorMode.UNKNOWN:
        return True
    return cast(bool, cur_color_mode == saved_color_mode)


async def _async_reproduce_state(
    hass: HomeAssistant,
    state: State,
    *,
    context: Context | None = None,
    reproduce_options: dict[str, Any] | None = None,
) -> None:
    """Reproduce a single state."""
    if (cur_state := hass.states.get(state.entity_id)) is None:
        _LOGGER.warning("Unable to find entity %s", state.entity_id)
        return

    if state.state not in VALID_STATES:
        _LOGGER.warning(
            "Invalid state specified for %s: %s", state.entity_id, state.state
        )
        return

    # Return if we are already at the right state.
    if (
        cur_state.state == state.state
        and _color_mode_same(cur_state, state)
        and all(
            check_attr_equal(cur_state.attributes, state.attributes, attribute)
            for attribute, _ in ATTR_GROUP + COLOR_GROUP
        )
    ):
        return

    service_data: dict[str, Any] = {TargetKey.ENTITY_ID: state.entity_id}

    if (
        reproduce_options is not None
        and ReproduceStateOption.TRANSITION in reproduce_options
    ):
        service_data[LightServiceArgument.TRANSITION] = reproduce_options[
            ReproduceStateOption.TRANSITION
        ]

    if state.state == STATE_ON:
        service = LightService.TURN_ON
        for attribute, service_arg in ATTR_GROUP:
            # All attributes that are not colors
            if (attr_state := state.attributes.get(attribute)) is not None:
                service_data[service_arg] = attr_state

        if (
            state.attributes.get(
                LightEntityStateAttribute.COLOR_MODE, ColorMode.UNKNOWN
            )
            != ColorMode.UNKNOWN
        ):
            color_mode = state.attributes[LightEntityStateAttribute.COLOR_MODE]
            if cm_attr := COLOR_MODE_TO_ATTRIBUTE.get(color_mode):
                if (cm_attr_state := state.attributes.get(cm_attr.state_attr)) is None:
                    _LOGGER.warning(
                        "Color mode %s specified but attribute %s missing for: %s",
                        color_mode,
                        cm_attr.state_attr,
                        state.entity_id,
                    )
                    return
                # White mode takes its level from the brightness set above.
                service_data[cm_attr.parameter] = (
                    True if color_mode == ColorMode.WHITE else cm_attr_state
                )
        else:
            # Fall back to Choosing the first color that is specified
            for color_attribute, color_service_arg in COLOR_GROUP:
                if (
                    color_attr_state := state.attributes.get(color_attribute)
                ) is not None:
                    service_data[color_service_arg] = color_attr_state
                    break

    elif state.state == STATE_OFF:
        service = LightService.TURN_OFF

    await hass.services.async_call(
        DOMAIN, service, service_data, context=context, blocking=True
    )


async def async_reproduce_states(
    hass: HomeAssistant,
    states: Iterable[State],
    *,
    context: Context | None = None,
    reproduce_options: dict[str, Any] | None = None,
) -> None:
    """Reproduce Light states."""
    await asyncio.gather(
        *(
            _async_reproduce_state(
                hass, state, context=context, reproduce_options=reproduce_options
            )
            for state in states
        )
    )


def check_attr_equal(
    attr1: Mapping, attr2: Mapping, attr_str: LightEntityStateAttribute
) -> bool:
    """Return true if the given attributes are equal."""
    return attr1.get(attr_str) == attr2.get(attr_str)
