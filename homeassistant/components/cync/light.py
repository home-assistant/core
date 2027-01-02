"""Support for Cync light entities."""

from typing import Any, override

from pycync import CyncLight
from pycync.devices.capabilities import CyncCapability

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightServiceArgument,
    filter_supported_color_modes,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import value_to_brightness
from homeassistant.util.scaling import scale_ranged_value_to_int_range

from .coordinator import CyncConfigEntry, CyncCoordinator
from .entity import CyncBaseEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Cync lights from a config entry."""

    coordinator = entry.runtime_data
    cync = coordinator.cync

    entities_to_add = []

    for home in cync.get_homes():
        global_lights = [
            CyncLightEntity(device, coordinator)
            for device in home.global_devices
            if isinstance(device, CyncLight)
        ]
        entities_to_add.extend(global_lights)

        for room in home.rooms:
            room_lights = [
                CyncLightEntity(device, coordinator, room.name)
                for device in room.devices
                if isinstance(device, CyncLight)
            ]
            entities_to_add.extend(room_lights)

            group_lights = [
                CyncLightEntity(device, coordinator, room.name)
                for group in room.groups
                for device in group.devices
                if isinstance(device, CyncLight)
            ]
            entities_to_add.extend(group_lights)

    async_add_entities(entities_to_add)


class CyncLightEntity(CyncBaseEntity, LightEntity):
    """Representation of a Cync light."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes: set[ColorMode]
    _attr_min_color_temp_kelvin = 2000
    _attr_max_color_temp_kelvin = 7000
    _attr_translation_key = "light"
    _attr_name = None

    BRIGHTNESS_SCALE = (0, 100)

    def __init__(
        self,
        device: CyncLight,
        coordinator: CyncCoordinator,
        room_name: str | None = None,
    ) -> None:
        """Set up base attributes."""
        # Preserve existing light registry identifiers across pycync versions.
        super().__init__(
            device,
            coordinator,
            room_name,
            unique_id=f"{device.parent_home_id}-{device.device_id}",
        )

        supported_color_modes = {ColorMode.ONOFF}
        if device.supports_capability(CyncCapability.CCT_COLOR):
            supported_color_modes.add(ColorMode.COLOR_TEMP)
        if device.supports_capability(CyncCapability.DIMMING):
            supported_color_modes.add(ColorMode.BRIGHTNESS)
        if device.supports_capability(CyncCapability.RGB_COLOR):
            supported_color_modes.add(ColorMode.RGB)
        self._attr_supported_color_modes = filter_supported_color_modes(
            supported_color_modes
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return True if the light is on."""
        return self._device.is_on

    @property
    @override
    def brightness(self) -> int:
        """Provide the light's current brightness."""
        return value_to_brightness(self.BRIGHTNESS_SCALE, self._device.brightness)

    @property
    @override
    def color_temp_kelvin(self) -> int:
        """Return color temperature in kelvin."""
        return scale_ranged_value_to_int_range(
            (1, 100),
            (self.min_color_temp_kelvin, self.max_color_temp_kelvin),
            self._device.color_temp,
        )

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int]:
        """Provide the light's current color in RGB format."""
        return self._device.rgb

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the active color mode."""

        if (
            self._device.supports_capability(CyncCapability.CCT_COLOR)
            and 0 < self._device.color_mode <= 100
        ):
            return ColorMode.COLOR_TEMP
        if (
            self._device.supports_capability(CyncCapability.RGB_COLOR)
            and self._device.color_mode == 254
        ):
            return ColorMode.RGB
        if ColorMode.BRIGHTNESS in self._attr_supported_color_modes:
            return ColorMode.BRIGHTNESS
        if ColorMode.ONOFF in self._attr_supported_color_modes:
            return ColorMode.ONOFF

        return ColorMode.UNKNOWN

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Process an action on the light."""
        if not kwargs:
            await self._device.turn_on()
            return

        converted_brightness: int | None = None
        converted_color_temp: int | None = None
        rgb: tuple[int, int, int] | None = None

        if kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN) is not None:
            color_temp = kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)
            converted_color_temp = self._normalize_color_temp(color_temp)
        elif kwargs.get(LightServiceArgument.RGB_COLOR) is not None:
            rgb = kwargs.get(LightServiceArgument.RGB_COLOR)
        elif self.color_mode == ColorMode.RGB:
            rgb = self._device.rgb
        elif self.color_mode == ColorMode.COLOR_TEMP:
            converted_color_temp = self._device.color_temp

        if kwargs.get(LightServiceArgument.BRIGHTNESS) is not None:
            brightness = kwargs.get(LightServiceArgument.BRIGHTNESS)
            converted_brightness = self._normalize_brightness(brightness)
        elif self.color_mode != ColorMode.ONOFF:
            converted_brightness = self._device.brightness

        await self._device.set_combo(
            True, converted_brightness, converted_color_temp, rgb
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the light."""
        await self._device.turn_off()

    def _normalize_brightness(self, brightness: float | None) -> int | None:
        """Return calculated brightness value scaled between 0-100."""
        if brightness is not None:
            return int((brightness / 255) * 100)

        return None

    def _normalize_color_temp(self, color_temp_kelvin: float | None) -> int | None:
        """Return calculated color temp value scaled between 1-100."""
        if color_temp_kelvin is not None:
            kelvin_range = self.max_color_temp_kelvin - self.min_color_temp_kelvin
            scaled_kelvin = int(
                ((color_temp_kelvin - self.min_color_temp_kelvin) / kelvin_range) * 100
            )
            if scaled_kelvin == 0:
                scaled_kelvin += 1

            return scaled_kelvin
        return None

    @property
    def _device(self) -> CyncLight:
        """Fetch the reference to the backing Cync light for this device."""

        return self.coordinator.data[self._cync_unique_id]
