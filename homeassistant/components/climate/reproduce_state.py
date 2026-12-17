"""Module that groups code required to handle state restore for component."""

import asyncio
from collections.abc import Iterable
from typing import Any

from homeassistant.const import TargetKey
from homeassistant.core import Context, HomeAssistant, State

from .const import (
    DATA_COMPONENT,
    DOMAIN,
    HVAC_MODES,
    PRESET_NONE,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
)

# Maps a state attribute to the service call argument used to restore it.
_STATE_ATTRIBUTE_TO_SERVICE_ARG: dict[ClimateEntityStateAttribute, str] = {
    ClimateEntityStateAttribute.TARGET_TEMPERATURE: ClimateServiceArgument.TEMPERATURE,
    ClimateEntityStateAttribute.TARGET_TEMP_HIGH: ClimateServiceArgument.TARGET_TEMP_HIGH,
    ClimateEntityStateAttribute.TARGET_TEMP_LOW: ClimateServiceArgument.TARGET_TEMP_LOW,
    ClimateEntityStateAttribute.PRESET_MODE: ClimateServiceArgument.PRESET_MODE,
    ClimateEntityStateAttribute.SWING_MODE: ClimateServiceArgument.SWING_MODE,
    ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE: ClimateServiceArgument.SWING_HORIZONTAL_MODE,
    ClimateEntityStateAttribute.FAN_MODE: ClimateServiceArgument.FAN_MODE,
    ClimateEntityStateAttribute.TARGET_HUMIDITY: ClimateServiceArgument.HUMIDITY,
}


async def _async_reproduce_states(
    hass: HomeAssistant,
    state: State,
    *,
    context: Context | None = None,
    reproduce_options: dict[str, Any] | None = None,
) -> None:
    """Reproduce component states."""

    async def call_service(
        service: str,
        attributes: Iterable[ClimateEntityStateAttribute],
        data: dict[str, Any] | None = None,
    ) -> None:
        """Call service with the given state attributes."""
        data = data or {}
        data[TargetKey.ENTITY_ID] = state.entity_id
        for attribute in attributes:
            if (value := state.attributes.get(attribute)) is not None:
                data[_STATE_ATTRIBUTE_TO_SERVICE_ARG[attribute]] = value

        await hass.services.async_call(
            DOMAIN, service, data, blocking=True, context=context
        )

    set_hvac_mode = state.state in HVAC_MODES
    if set_hvac_mode:
        await call_service(
            ClimateService.SET_HVAC_MODE,
            [],
            {ClimateServiceArgument.HVAC_MODE: state.state},
        )

    if (
        state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) is not None
        or state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMP_HIGH)
        is not None
        or state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMP_LOW) is not None
    ):
        await call_service(
            ClimateService.SET_TEMPERATURE,
            [
                ClimateEntityStateAttribute.TARGET_TEMPERATURE,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW,
            ],
        )

    preset = state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE)
    if preset is not None and not (
        set_hvac_mode
        and preset == PRESET_NONE
        and (entity := hass.data[DATA_COMPONENT].get_entity(state.entity_id))
        and entity.hvac_mode_clears_preset
    ):
        await call_service(
            ClimateService.SET_PRESET_MODE, [ClimateEntityStateAttribute.PRESET_MODE]
        )

    if (
        ClimateEntityStateAttribute.SWING_MODE in state.attributes
        and state.attributes[ClimateEntityStateAttribute.SWING_MODE] is not None
    ):
        await call_service(
            ClimateService.SET_SWING_MODE, [ClimateEntityStateAttribute.SWING_MODE]
        )

    if (
        ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE in state.attributes
        and state.attributes[ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE]
        is not None
    ):
        await call_service(
            ClimateService.SET_SWING_HORIZONTAL_MODE,
            [ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE],
        )

    if (
        ClimateEntityStateAttribute.FAN_MODE in state.attributes
        and state.attributes[ClimateEntityStateAttribute.FAN_MODE] is not None
    ):
        await call_service(
            ClimateService.SET_FAN_MODE, [ClimateEntityStateAttribute.FAN_MODE]
        )

    if ClimateEntityStateAttribute.TARGET_HUMIDITY in state.attributes:
        await call_service(
            ClimateService.SET_HUMIDITY, [ClimateEntityStateAttribute.TARGET_HUMIDITY]
        )


async def async_reproduce_states(
    hass: HomeAssistant,
    states: Iterable[State],
    *,
    context: Context | None = None,
    reproduce_options: dict[str, Any] | None = None,
) -> None:
    """Reproduce component states."""
    await asyncio.gather(
        *(
            _async_reproduce_states(
                hass, state, context=context, reproduce_options=reproduce_options
            )
            for state in states
        )
    )
