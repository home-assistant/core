"""Platform for Control4 Lights."""

import asyncio
import logging
from typing import Any, override

from pyControl4.light import C4Light

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import Control4ConfigEntry, Control4RuntimeData
from .const import (
    CONTROL4_CATEGORY_LIGHTS,
    CONTROL4_DIMMER_VARS,
    CONTROL4_NON_DIMMER_VAR,
)
from .coordinator import Control4DataUpdateCoordinator
from .entity import Control4Entity, Control4EntityInfo, iter_proxies

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Control4ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Control4 lights from a config entry."""
    runtime_data = entry.runtime_data

    dimmer_coordinator = runtime_data.dimmer_coordinator
    non_dimmer_coordinator = runtime_data.non_dimmer_coordinator

    entity_list = []
    for proxy in iter_proxies(hass, runtime_data, CONTROL4_CATEGORY_LIGHTS):
        if proxy.idx in dimmer_coordinator.data:
            item_is_dimmer = True
            item_coordinator = dimmer_coordinator
        elif proxy.idx in non_dimmer_coordinator.data:
            item_is_dimmer = False
            item_coordinator = non_dimmer_coordinator
        else:
            director = runtime_data.director
            item_variables = await director.get_item_variables(proxy.idx)
            _LOGGER.warning(
                (
                    "Couldn't get light state data for %s, skipping setup. Available"
                    " variables from Control4: %s"
                ),
                proxy.name or proxy.device_name,
                item_variables,
            )
            continue

        entity_list.append(
            Control4Light(runtime_data, item_coordinator, proxy, item_is_dimmer)
        )

    async_add_entities(entity_list, True)


class Control4Light(Control4Entity, LightEntity):
    """Control4 light entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        runtime_data: Control4RuntimeData,
        coordinator: Control4DataUpdateCoordinator,
        proxy: Control4EntityInfo,
        is_dimmer: bool,
    ) -> None:
        """Initialize Control4 light entity."""
        super().__init__(runtime_data, coordinator, proxy)
        self._is_dimmer = is_dimmer
        if is_dimmer:
            self._attr_color_mode = ColorMode.BRIGHTNESS
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
        else:
            self._attr_color_mode = ColorMode.ONOFF
            self._attr_supported_color_modes = {ColorMode.ONOFF}

    def _create_api_object(self):
        """Create a pyControl4 device object.

        This exists so the director token used is always the
        latest one, without needing to re-init the entire entity.
        """
        return C4Light(self.runtime_data.director, self._idx)

    @property
    @override
    def is_on(self) -> bool:
        """Return whether this light is on or off."""
        if self._is_dimmer:
            for var in CONTROL4_DIMMER_VARS:
                if var in self.coordinator.data[self._idx]:
                    return self.coordinator.data[self._idx][var] > 0
            raise RuntimeError("Dimmer Variable Not Found")
        return self.coordinator.data[self._idx][CONTROL4_NON_DIMMER_VAR] > 0

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness of this light between 0..255."""
        if self._is_dimmer:
            for var in CONTROL4_DIMMER_VARS:
                if var in self.coordinator.data[self._idx]:
                    return round(self.coordinator.data[self._idx][var] * 2.55)
        return None

    @property
    @override
    def supported_features(self) -> LightEntityFeature:
        """Flag supported features."""
        if self._is_dimmer:
            return LightEntityFeature.TRANSITION
        return LightEntityFeature(0)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        c4_light = self._create_api_object()
        if self._is_dimmer:
            if LightServiceArgument.TRANSITION in kwargs:
                transition_length = kwargs[LightServiceArgument.TRANSITION] * 1000
            else:
                transition_length = 0
            if LightServiceArgument.BRIGHTNESS in kwargs:
                brightness = (kwargs[LightServiceArgument.BRIGHTNESS] / 255) * 100
            else:
                brightness = 100
            await c4_light.ramp_to_level(brightness, transition_length)
        else:
            transition_length = 0
            await c4_light.set_level(100)
        if transition_length == 0:
            transition_length = 1000
        delay_time = (transition_length / 1000) + 0.7
        _LOGGER.debug("Delaying light update by %s seconds", delay_time)
        await asyncio.sleep(delay_time)
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        c4_light = self._create_api_object()
        if self._is_dimmer:
            if LightServiceArgument.TRANSITION in kwargs:
                transition_length = kwargs[LightServiceArgument.TRANSITION] * 1000
            else:
                transition_length = 0
            await c4_light.ramp_to_level(0, transition_length)
        else:
            transition_length = 0
            await c4_light.set_level(0)
        if transition_length == 0:
            transition_length = 1500
        delay_time = (transition_length / 1000) + 0.7
        _LOGGER.debug("Delaying light update by %s seconds", delay_time)
        await asyncio.sleep(delay_time)
        await self.coordinator.async_request_refresh()
