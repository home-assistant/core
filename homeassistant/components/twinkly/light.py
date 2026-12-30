"""The Twinkly light component."""

import logging
from typing import Any, override

from ttls.client import TWINKLY_MODES

from homeassistant.components.light import (
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value

from .const import BRIGHTNESS_SCALE, DEV_LED_PROFILE, DEV_PROFILE_RGB, DEV_PROFILE_RGBW
from .coordinator import TwinklyConfigEntry, TwinklyCoordinator
from .entity import TwinklyEntity

_LOGGER = logging.getLogger(__name__)

# "off" is the standard no-effect value. "None" is the old name some scenes still use.
NO_EFFECT_OPTIONS = {EFFECT_OFF, "None", "none"}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: TwinklyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Setups an entity from a config entry (UI config flow)."""
    entity = TwinklyLight(config_entry.runtime_data)

    async_add_entities([entity], update_before_add=True)


class TwinklyLight(TwinklyEntity, LightEntity):
    """Implementation of the light for the Twinkly service."""

    _attr_name = None
    _attr_translation_key = "light"

    def __init__(self, coordinator: TwinklyCoordinator) -> None:
        """Initialize a TwinklyLight entity."""
        super().__init__(coordinator)
        device_info = coordinator.data.device_info
        self._attr_unique_id = device_info["mac"]

        if device_info.get(DEV_LED_PROFILE) == DEV_PROFILE_RGBW:
            self._attr_supported_color_modes = {ColorMode.RGBW}
            self._attr_color_mode = ColorMode.RGBW
            self._attr_rgbw_color = (255, 255, 255, 0)
        elif device_info.get(DEV_LED_PROFILE) == DEV_PROFILE_RGB:
            self._attr_supported_color_modes = {ColorMode.RGB}
            self._attr_color_mode = ColorMode.RGB
            self._attr_rgb_color = (255, 255, 255)
        else:
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_color_mode = ColorMode.BRIGHTNESS
        self.client = coordinator.client
        if coordinator.supports_effects:
            self._attr_supported_features = LightEntityFeature.EFFECT
        self._update_attr()

    @property
    @override
    def effect(self) -> str | None:
        """Return the current effect."""
        # The device keeps reporting the last movie id while showing a solid color.
        if self.coordinator.data.current_mode != "movie":
            return EFFECT_OFF
        if (current_movie_id := self.coordinator.data.current_movie) is not None:
            movie_name = self.coordinator.data.movies.get(current_movie_id)
            if movie_name is not None:
                return f"{current_movie_id} {movie_name}"
        return None

    @property
    @override
    def effect_list(self) -> list[str]:
        """Return the list of saved effects."""
        return [EFFECT_OFF] + [
            f"{identifier} {name}"
            for identifier, name in self.coordinator.data.movies.items()
        ]

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn device on."""
        current_mode = self.coordinator.data.current_mode

        if LightServiceArgument.BRIGHTNESS in kwargs:
            await self.client.set_brightness(
                max(
                    1,
                    round(
                        brightness_to_value(
                            BRIGHTNESS_SCALE, kwargs[LightServiceArgument.BRIGHTNESS]
                        )
                    ),
                )
            )

        if (
            LightServiceArgument.RGBW_COLOR in kwargs
            and kwargs[LightServiceArgument.RGBW_COLOR] != self._attr_rgbw_color
        ):
            await self.client.interview()
            if LightEntityFeature.EFFECT & self.supported_features:
                await self.client.set_static_colour(
                    (
                        kwargs[LightServiceArgument.RGBW_COLOR][3],
                        kwargs[LightServiceArgument.RGBW_COLOR][0],
                        kwargs[LightServiceArgument.RGBW_COLOR][1],
                        kwargs[LightServiceArgument.RGBW_COLOR][2],
                    )
                )
                await self.client.set_mode("color")
                self.client.default_mode = "color"
                current_mode = "color"
            else:
                await self.client.set_cycle_colours(
                    (
                        kwargs[LightServiceArgument.RGBW_COLOR][3],
                        kwargs[LightServiceArgument.RGBW_COLOR][0],
                        kwargs[LightServiceArgument.RGBW_COLOR][1],
                        kwargs[LightServiceArgument.RGBW_COLOR][2],
                    )
                )
                await self.client.set_mode("movie")
                self.client.default_mode = "movie"
            self._attr_rgbw_color = kwargs[LightServiceArgument.RGBW_COLOR]

        if (
            LightServiceArgument.RGB_COLOR in kwargs
            and kwargs[LightServiceArgument.RGB_COLOR] != self._attr_rgb_color
        ):
            await self.client.interview()
            if LightEntityFeature.EFFECT & self.supported_features:
                await self.client.set_static_colour(
                    kwargs[LightServiceArgument.RGB_COLOR]
                )
                await self.client.set_mode("color")
                self.client.default_mode = "color"
                current_mode = "color"
            else:
                await self.client.set_cycle_colours(
                    kwargs[LightServiceArgument.RGB_COLOR]
                )
                await self.client.set_mode("movie")
                self.client.default_mode = "movie"

            self._attr_rgb_color = kwargs[LightServiceArgument.RGB_COLOR]

        if (
            LightServiceArgument.EFFECT in kwargs
            and LightEntityFeature.EFFECT & self.supported_features
        ):
            effect = kwargs[LightServiceArgument.EFFECT]
            if effect in NO_EFFECT_OPTIONS:
                await self.client.interview()
                await self.client.set_mode("color")
                self.client.default_mode = "color"
            else:
                # Skip only when this movie is already playing. A solid color
                # keeps the last movie id, so the same effect is sent again.
                movie_id = int(effect.split(" ")[0])
                if (
                    current_mode != "movie"
                    or self.coordinator.data.current_movie is None
                    or movie_id != self.coordinator.data.current_movie
                ):
                    await self.client.interview()
                    await self.client.set_current_movie(movie_id)
                    await self.client.set_mode("movie")
                    self.client.default_mode = "movie"
        if not self._attr_is_on:
            await self.client.turn_on()
        await self.coordinator.async_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn device off."""
        current_mode = self.coordinator.data.current_mode
        if current_mode and current_mode != "off" and current_mode in TWINKLY_MODES:
            self.client.default_mode = current_mode
        await self.client.turn_off()
        await self.coordinator.async_refresh()

    def _update_attr(self) -> None:
        """Update the entity attributes."""
        self._attr_is_on = self.coordinator.data.is_on
        self._attr_brightness = self.coordinator.data.brightness

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._update_attr()
        super()._handle_coordinator_update()
