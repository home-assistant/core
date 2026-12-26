"""Support for Imou color bulbs."""

from typing import Any, cast, override

from pyimouapi.bulb_light import (
    MAX_KELVIN,
    MIN_KELVIN,
    MODE_COLOR,
    MODE_SCENE,
    REF_MODE,
    REF_SWITCH,
    percent_to_brightness,
    properties_for_turn_off,
    properties_for_turn_on,
    scene_effect_name,
    scene_effect_names,
)
from pyimouapi.ha_device import ImouHaDevice

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityDescription,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import color_temperature_to_hs

from .const import DOMAIN, imou_device_identifier
from .coordinator import ImouConfigEntry, ImouDataUpdateCoordinator
from .entity import ImouEntity
from .helpers import async_wrap_imou_command

PARALLEL_UPDATES = 0

PARAM_BULB = "bulb"

BULB_DESCRIPTION = LightEntityDescription(
    key=PARAM_BULB,
    translation_key=PARAM_BULB,
)


def _iter_lights(
    coordinator: ImouDataUpdateCoordinator,
) -> list[tuple[LightEntityDescription, ImouHaDevice]]:
    """Return one light for each color bulb the cloud reports."""
    return [
        (BULB_DESCRIPTION, device)
        for device in coordinator.devices
        if device.bulb_light is not None
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ImouConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Imou light entities."""
    coordinator = entry.runtime_data

    def _add_lights(new_devices: list[ImouHaDevice]) -> None:
        device_keys = {imou_device_identifier(device) for device in new_devices}
        async_add_entities(
            ImouBulbLight(coordinator, description, device)
            for description, device in _iter_lights(coordinator)
            if imou_device_identifier(device) in device_keys
        )

    entry.async_on_unload(coordinator.register_new_device_callback(_add_lights))
    _add_lights(coordinator.devices)


class ImouBulbLight(ImouEntity, LightEntity):
    """One color bulb: on/off, brightness, color temperature, color, and scenes."""

    entity_description: LightEntityDescription
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_min_color_temp_kelvin = MIN_KELVIN
    _attr_max_color_temp_kelvin = MAX_KELVIN

    @property
    def _state(self) -> dict[str, Any]:
        """Return the bulb state reported by the library."""
        return cast(dict[str, Any], self.device.bulb_light)

    @property
    @override
    def effect_list(self) -> list[str]:
        """Return the scenes this bulb can show."""
        return scene_effect_names()

    @property
    @override
    def is_on(self) -> bool:
        """Return True when the bulb is on."""
        return bool(self._state["on"])

    def _active_effect(self) -> str | None:
        """Return the scene name when the bulb is on in a known scene."""
        if not self.is_on or self._state["mode"] != MODE_SCENE:
            return None
        return scene_effect_name(int(self._state["scene"]))

    @property
    @override
    def color_mode(self) -> ColorMode | None:
        """White is color temperature. Color is hue and saturation.

        A known scene is an effect, so the color mode stays on/off and the
        card does not show a white color temperature.
        """
        if not self.is_on:
            return None
        if self._active_effect() is not None:
            return ColorMode.ONOFF
        if self._state["mode"] == MODE_COLOR:
            return ColorMode.HS
        return ColorMode.COLOR_TEMP

    @property
    @override
    def brightness(self) -> int | None:
        """White brightness, or color brightness while in color mode."""
        if not self.is_on or self._active_effect() is not None:
            return None
        if self.color_mode == ColorMode.HS:
            level = self._state["value"]
        else:
            level = self._state["brightness"]
        return percent_to_brightness(int(level))

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """White color temperature in kelvin."""
        if self.color_mode != ColorMode.COLOR_TEMP:
            return None
        return int(self._state["color_temp"])

    @property
    @override
    def hs_color(self) -> tuple[float, float] | None:
        """Hue and saturation while the bulb is in color mode."""
        if self.color_mode != ColorMode.HS:
            return None
        return (float(self._state["hue"]), float(self._state["saturation"]))

    @property
    @override
    def effect(self) -> str | None:
        """The active scene, when the bulb is in scene mode."""
        return self._active_effect()

    def _hs_is_white_preview(self, hs: tuple[float, float]) -> bool:
        """True when the color wheel still shows the white color temperature.

        In white mode Home Assistant draws the wheel from the color temperature.
        The first touch repeats that color. Applying it would replace the saved
        color hue and saturation.
        """
        if int(self._state["mode"]) == MODE_COLOR:
            return False
        derived = color_temperature_to_hs(int(self._state["color_temp"]))
        hue_delta = abs(hs[0] - derived[0]) % 360
        hue_delta = min(hue_delta, 360 - hue_delta)
        return hue_delta <= 1.5 and abs(hs[1] - derived[1]) <= 1.5

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the bulb on and apply color, temperature, brightness, or a scene."""
        raw_hs = kwargs.get(LightServiceArgument.HS_COLOR)
        hs = (float(raw_hs[0]), float(raw_hs[1])) if raw_hs is not None else None
        color_temp_kelvin = kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)
        effect = kwargs.get(LightServiceArgument.EFFECT)
        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)
        preview = (
            hs is not None
            and color_temp_kelvin is None
            and effect is None
            and self._hs_is_white_preview(hs)
        )
        try:
            if preview:
                payload: dict[str, int | str] = {REF_SWITCH: 1, REF_MODE: MODE_COLOR}
            else:
                payload = properties_for_turn_on(
                    self._state,
                    brightness=brightness,
                    color_temp_kelvin=color_temp_kelvin,
                    hs_color=hs,
                    effect=effect,
                )
        except ValueError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unknown_bulb_effect",
            ) from err
        await self._async_write(payload)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the bulb off. Color is left as it was."""
        await self._async_write(dict(properties_for_turn_off()))

    @async_wrap_imou_command("set_bulb_light_failed")
    async def _async_write(self, payload: dict[str, int | str]) -> None:
        """Send one property map and refresh the light card."""
        await self.coordinator.device_manager.async_set_bulb_light(self.device, payload)
        self.async_write_ha_state()
