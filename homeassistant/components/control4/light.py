"""Platform for Control4 Lights."""

import asyncio
from collections import Counter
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

from . import Control4ConfigEntry, Control4RuntimeData, get_items_of_category
from .const import CONTROL4_DIMMER_VARS, CONTROL4_ENTITY_TYPE, CONTROL4_NON_DIMMER_VAR
from .coordinator import Control4DataUpdateCoordinator
from .entity import Control4Entity

_LOGGER = logging.getLogger(__name__)

CONTROL4_CATEGORY = "lights"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Control4ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Control4 lights from a config entry."""
    runtime_data = entry.runtime_data

    dimmer_coordinator = runtime_data.dimmer_coordinator
    non_dimmer_coordinator = runtime_data.non_dimmer_coordinator

    items_of_category = await get_items_of_category(hass, entry, CONTROL4_CATEGORY)

    proxy_counts = Counter(
        proxy.get("parentId")
        for proxy in runtime_data.director_all_items
        if proxy.get("type") == CONTROL4_ENTITY_TYPE
    )

    entity_list = []
    for item in items_of_category:
        try:
            if item["type"] == CONTROL4_ENTITY_TYPE:
                item_name = item["name"]
                item_id = item["id"]
                item_parent_id = item["parentId"]

                item_manufacturer = None
                item_device_name = None
                item_model = None

                for parent_item in items_of_category:
                    if parent_item["id"] == item_parent_id:
                        item_manufacturer = parent_item["manufacturer"]
                        item_device_name = parent_item["name"]
                        item_model = parent_item["model"]
            else:
                continue
        except KeyError:
            _LOGGER.exception(
                "Unknown device properties received from Control4: %s",
                item,
            )
            continue

        if item_id in dimmer_coordinator.data:
            item_is_dimmer = True
            item_coordinator = dimmer_coordinator
        elif item_id in non_dimmer_coordinator.data:
            item_is_dimmer = False
            item_coordinator = non_dimmer_coordinator
        else:
            director = runtime_data.director
            item_variables = await director.get_item_variables(item_id)
            _LOGGER.warning(
                (
                    "Couldn't get light state data for %s, skipping setup. Available"
                    " variables from Control4: %s"
                ),
                item_name,
                item_variables,
            )
            continue

        # Some drivers expose the model as the device name and name only the proxy.
        if (
            item_name
            and item_device_name
            and item_device_name == item_model
            and proxy_counts[item_parent_id] == 1
        ):
            item_device_name = item_name
            item_name = None

        entity_list.append(
            Control4Light(
                runtime_data,
                item_coordinator,
                item_name,
                item_id,
                item_device_name,
                item_manufacturer,
                item_model,
                item_parent_id,
                item_is_dimmer,
            )
        )

    async_add_entities(entity_list, True)


class Control4Light(Control4Entity, LightEntity):
    """Control4 light entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        runtime_data: Control4RuntimeData,
        coordinator: Control4DataUpdateCoordinator,
        name: str | None,
        idx: int,
        device_name: str | None,
        device_manufacturer: str | None,
        device_model: str | None,
        device_id: int,
        is_dimmer: bool,
    ) -> None:
        """Initialize Control4 light entity."""
        super().__init__(
            runtime_data,
            coordinator,
            name,
            idx,
            device_name,
            device_manufacturer,
            device_model,
            device_id,
        )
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
