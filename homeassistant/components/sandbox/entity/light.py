"""Sandbox proxy for ``light`` entities."""

from typing import Any, override

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityCapabilityAttribute,
    LightEntityFeature,
    LightEntityStateAttribute,
)
from homeassistant.const import STATE_ON

from . import SandboxProxyEntity


# pylint: disable-next=home-assistant-enforce-class-module
class SandboxLightEntity(SandboxProxyEntity, LightEntity):
    """Proxy for a ``light`` entity in a sandbox."""

    _features_flag = LightEntityFeature

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the cached state is ``on``."""
        state = self._state_cache.get("state")
        if state is None:
            return None
        return state == STATE_ON

    @property
    @override
    def brightness(self) -> int | None:
        """Return the cached brightness."""
        value = self._state_cache.get(LightEntityStateAttribute.BRIGHTNESS)
        return None if value is None else int(value)

    @property
    @override
    def color_mode(self) -> ColorMode | None:
        """Return the cached color mode."""
        value = self._state_cache.get(LightEntityStateAttribute.COLOR_MODE)
        if value is None:
            return None
        return ColorMode(value)

    @property
    @override
    def hs_color(self) -> tuple[float, float] | None:
        """Return the cached hs color."""
        val = self._state_cache.get(LightEntityStateAttribute.HS_COLOR)
        return tuple(val) if val else None

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the cached rgb color."""
        val = self._state_cache.get(LightEntityStateAttribute.RGB_COLOR)
        return tuple(val) if val else None

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return the cached rgbw color."""
        val = self._state_cache.get(LightEntityStateAttribute.RGBW_COLOR)
        return tuple(val) if val else None

    @property
    @override
    def rgbww_color(self) -> tuple[int, int, int, int, int] | None:
        """Return the cached rgbww color."""
        val = self._state_cache.get(LightEntityStateAttribute.RGBWW_COLOR)
        return tuple(val) if val else None

    @property
    @override
    def xy_color(self) -> tuple[float, float] | None:
        """Return the cached xy color."""
        val = self._state_cache.get(LightEntityStateAttribute.XY_COLOR)
        return tuple(val) if val else None

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the cached color temperature in kelvin."""
        value = self._state_cache.get(LightEntityStateAttribute.COLOR_TEMP_KELVIN)
        return None if value is None else int(value)

    @property
    @override
    def min_color_temp_kelvin(self) -> int:
        """Return the cached or default min color temperature."""
        return int(
            self.description.capabilities.get(
                LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN, 2000
            )
        )

    @property
    @override
    def max_color_temp_kelvin(self) -> int:
        """Return the cached or default max color temperature."""
        return int(
            self.description.capabilities.get(
                LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN, 6500
            )
        )

    @property
    @override
    def effect(self) -> str | None:
        """Return the active effect."""
        return self._state_cache.get(LightEntityStateAttribute.EFFECT)

    @property
    @override
    def effect_list(self) -> list[str] | None:
        """Return the list of supported effects."""
        effects = self.description.capabilities.get(
            LightEntityCapabilityAttribute.EFFECT_LIST
        )
        return list(effects) if effects else None

    @property
    @override
    def supported_color_modes(self) -> set[ColorMode] | None:
        """Return the cached supported color modes set."""
        modes = self.description.capabilities.get(
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
        )
        if not modes:
            return None
        return {ColorMode(m) for m in modes}

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Forward turn_on as a ``light.turn_on`` service call."""
        await self._call_service("turn_on", **kwargs)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Forward turn_off as a ``light.turn_off`` service call."""
        await self._call_service("turn_off", **kwargs)
