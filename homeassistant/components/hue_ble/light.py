"""Hue BLE light platform."""

import logging
from typing import TYPE_CHECKING, Any, override

from HueBLE import EffectType, HueBleLight

from homeassistant.components.light import (
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
    filter_supported_color_modes,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from .const import EFFECT_SPEED

_LOGGER = logging.getLogger(__name__)


if TYPE_CHECKING:
    from . import HueBLEConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HueBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add light for passed config_entry in HA."""

    light = config_entry.runtime_data
    async_add_entities([HueBLELight(light)])


def get_available_color_modes(api: HueBleLight) -> set[ColorMode]:
    """Return a set of available color modes."""
    color_modes = set()
    if api.supports_colour_xy:
        color_modes.add(ColorMode.XY)
    if api.supports_colour_temp:
        color_modes.add(ColorMode.COLOR_TEMP)
    if api.supports_brightness:
        color_modes.add(ColorMode.BRIGHTNESS)
    if api.supports_on_off:
        color_modes.add(ColorMode.ONOFF)
    return filter_supported_color_modes(color_modes)


def _get_effect_name(effect: EffectType | None) -> str | None:
    """Return the effect name str or None from EffectType enum."""

    if effect is None or effect is EffectType.NONE:
        return EFFECT_OFF

    return effect.name.lower()


def _get_effect_type(effect_name: str | None) -> EffectType | None:
    """Return the effect type from the effect name."""
    try:
        if effect_name is None:
            return None

        if effect_name == EFFECT_OFF:
            return EffectType.NONE

        return EffectType[effect_name.upper()]

    except KeyError as e:
        raise ServiceValidationError("Unknown effect") from e


class HueBLELight(LightEntity):
    """Representation of a light."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "hue_ble_light"

    def __init__(self, light: HueBleLight) -> None:
        """Initialize the light object. Does not connect."""

        self._api = light
        self._attr_unique_id = light.address
        if light.maximum_mireds:
            self._attr_min_color_temp_kelvin = (
                color_util.color_temperature_mired_to_kelvin(light.maximum_mireds)
            )
        if light.minimum_mireds:
            self._attr_max_color_temp_kelvin = (
                color_util.color_temperature_mired_to_kelvin(light.minimum_mireds)
            )
        self._attr_device_info = DeviceInfo(
            name=light.name,
            connections={(CONNECTION_BLUETOOTH, light.address)},
            manufacturer=light.manufacturer,
            model_id=light.model,
            sw_version=light.firmware,
        )
        self._attr_supported_color_modes = get_available_color_modes(self._api)
        if self._api.supports_effects and (
            self._api.supports_colour_temp or self._api.supports_colour_xy
        ):
            self._attr_supported_features = LightEntityFeature.EFFECT
            self._attr_effect_list = [str(_get_effect_name(e)) for e in EffectType]
        self._update_updatable_attributes()

    @override
    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""

        self._api.add_callback_on_state_changed(self._state_change_callback)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from HA."""

        self._api.remove_callback(self._state_change_callback)

    async def _async_set_effect(
        self,
        **kwargs: Any,
    ) -> None:
        """Set a light state using the effect API."""

        brightness = (
            max(1, min(254, kwargs[LightServiceArgument.BRIGHTNESS]))
            if kwargs.get(LightServiceArgument.BRIGHTNESS)
            else self._api.brightness
        )

        colour = None
        if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
            colour = color_util.color_temperature_kelvin_to_mired(
                kwargs[LightServiceArgument.COLOR_TEMP_KELVIN]
            )
        elif LightServiceArgument.XY_COLOR in kwargs:
            colour = kwargs[LightServiceArgument.XY_COLOR]
        else:
            colour = (
                self._api.colour_temp
                if self._api.colour_temp_mode
                else self._api.colour_xy
            )

        effect = None
        if LightServiceArgument.EFFECT in kwargs:
            effect = _get_effect_type(kwargs[LightServiceArgument.EFFECT])
        elif self._api.effect:
            effect = self._api.effect[0]

        await self._api.set_effect(
            power=True,
            brightness=brightness,
            colour=colour,
            effect=effect,
            effect_speed=EFFECT_SPEED if effect else None,
        )

    def _update_updatable_attributes(self) -> None:
        """Update this entities updatable attrs from the lights state."""
        self._attr_available = self._api.available
        self._attr_is_on = self._api.power_state
        self._attr_brightness = self._api.brightness
        self._attr_color_temp_kelvin = (
            color_util.color_temperature_mired_to_kelvin(self._api.colour_temp)
            if self._api.colour_temp is not None and self._api.colour_temp != 0
            else None
        )
        self._attr_xy_color = self._api.colour_xy
        self._attr_effect = (
            _get_effect_name(self._api.effect[0]) if self._api.effect else None
        )

    def _state_change_callback(self) -> None:
        """Run when light informs of state update. Updates local properties."""
        _LOGGER.debug("Received state notification from light %s", self.name)
        self._update_updatable_attributes()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Fetch latest state from light and make available via properties."""
        await self._api.poll_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Set properties then turn the light on."""

        if self._api.supports_effects:
            _LOGGER.debug(
                "Turning light %s on with args %s using effects API", self.name, kwargs
            )
            await self._async_set_effect(**kwargs)
            return

        _LOGGER.debug(
            "Turning light %s on with args %s using legacy API", self.name, kwargs
        )

        if LightServiceArgument.BRIGHTNESS in kwargs:
            brightness = kwargs[LightServiceArgument.BRIGHTNESS]
            _LOGGER.debug("Setting brightness of %s to %s", self.name, brightness)
            await self._api.set_brightness(brightness)

        if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
            color_temp_kelvin = kwargs[LightServiceArgument.COLOR_TEMP_KELVIN]
            mireds = color_util.color_temperature_kelvin_to_mired(color_temp_kelvin)
            _LOGGER.debug("Setting color temp of %s to %s", self.name, mireds)
            await self._api.set_colour_temp(mireds)

        if LightServiceArgument.XY_COLOR in kwargs:
            xy_color = kwargs[LightServiceArgument.XY_COLOR]
            _LOGGER.debug("Setting XY color of %s to %s", self.name, xy_color)
            await self._api.set_colour_xy(xy_color[0], xy_color[1])

        await self._api.set_power(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn light off then set properties."""

        _LOGGER.debug("Turning light %s off with args %s", self.name, kwargs)
        await self._api.set_power(False)

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Color mode of the light."""

        if self._api.supports_colour_xy and not self._api.colour_temp_mode:
            return ColorMode.XY

        if self._api.colour_temp_mode:
            return ColorMode.COLOR_TEMP

        if self._api.supports_brightness:
            return ColorMode.BRIGHTNESS

        return ColorMode.ONOFF
