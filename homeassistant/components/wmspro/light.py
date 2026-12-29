"""Support for lights connected with WMS WebControl pro."""

from typing import Any, override

from wmspro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_responseType,
)

from homeassistant.components.light import ColorMode, LightEntity, LightServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from . import WebControlProConfigEntry
from .const import BRIGHTNESS_SCALE
from .entity import WebControlProGenericEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WebControlProConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the WMS based lights from a config entry."""
    coordinator = config_entry.runtime_data

    entities: list[WebControlProGenericEntity] = []
    for dest in coordinator.hub.dests.values():
        if dest.hasAction(ACTION_DESC.LightDimming):
            entities.append(WebControlProDimmer(hass, coordinator, dest))
        elif dest.hasAction(ACTION_DESC.LightSwitch):
            entities.append(WebControlProLight(hass, coordinator, dest))

    async_add_entities(entities)


class WebControlProLight(WebControlProGenericEntity, LightEntity):
    """Representation of a WMS based light."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_name = None
    _attr_supported_color_modes = {ColorMode.ONOFF}

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        action = self._dest.action(ACTION_DESC.LightSwitch)
        return action["onOffState"]

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        action = self._dest.action(ACTION_DESC.LightSwitch)
        await action(
            onOffState=True, responseType=WMS_WebControl_pro_API_responseType.Detailed
        )
        self._schedule_on_off_refresh(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        action = self._dest.action(ACTION_DESC.LightSwitch)
        await action(
            onOffState=False, responseType=WMS_WebControl_pro_API_responseType.Detailed
        )
        self._schedule_on_off_refresh(False)

    def _schedule_on_off_refresh(self, target: bool) -> None:
        """Follow an on/off command until its state is reflected."""
        self.coordinator.async_schedule_destination_refresh(
            self._dest, lambda: self.is_on == target, max_reads=2
        )


class WebControlProDimmer(WebControlProLight):
    """Representation of a WMS-based dimmable light."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness of this light between 1..255."""
        action = self._dest.action(ACTION_DESC.LightDimming)
        return value_to_brightness(BRIGHTNESS_SCALE, action["percentage"])

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the dimmer on."""
        if LightServiceArgument.BRIGHTNESS not in kwargs:
            await super().async_turn_on(**kwargs)
            return

        action = self._dest.action(ACTION_DESC.LightDimming)
        target = kwargs[LightServiceArgument.BRIGHTNESS]
        await action(
            percentage=brightness_to_value(BRIGHTNESS_SCALE, target),
            responseType=WMS_WebControl_pro_API_responseType.Detailed,
        )
        self.coordinator.async_schedule_destination_refresh(
            self._dest, lambda: self.brightness == target, max_reads=2
        )
