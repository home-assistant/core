"""Platform for light integration."""

from typing import TYPE_CHECKING, Any, override

from boschshcpy import SHCLight, SHCMicromoduleDimmer, SHCMotionDetector2

from homeassistant.components.light import ColorMode, LightEntity, LightServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import (
    brightness_to_value,
    color_hs_to_RGB,
    color_temperature_kelvin_to_mired,
    color_temperature_mired_to_kelvin,
    value_to_brightness,
)

from . import BoschConfigEntry
from .entity import SHCEntity

PARALLEL_UPDATES = 1

BRIGHTNESS_SCALE = (1, 100)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BoschConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SHC light platform."""
    session = config_entry.runtime_data

    shc_info = session.information
    if TYPE_CHECKING:
        assert shc_info is not None and shc_info.unique_id is not None

    entities: list[LightEntity] = [
        SHCDimmerLight(
            hass=hass,
            device=device,
            parent_id=shc_info.unique_id,
            entry_id=config_entry.entry_id,
        )
        for device in session.device_helper.micromodule_dimmers
    ]
    entities.extend(
        SHCMotionDetectorLight(
            hass=hass,
            device=device,
            parent_id=shc_info.unique_id,
            entry_id=config_entry.entry_id,
        )
        for device in session.device_helper.motion_detectors2
    )
    entities.extend(
        SHCColorLight(
            hass=hass,
            device=device,
            parent_id=shc_info.unique_id,
            entry_id=config_entry.entry_id,
        )
        for device in (
            *session.device_helper.hue_lights,
            *session.device_helper.ledvance_lights,
        )
    )
    async_add_entities(entities)


class SHCDimmerLight(SHCEntity, LightEntity):
    """Representation of a Light Control micromodule dimmer."""

    _attr_name = None
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _device: SHCMicromoduleDimmer

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the dimmer is on."""
        return self._device.binarystate

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness between 1 and 255."""
        return value_to_brightness(BRIGHTNESS_SCALE, self._device.brightness)

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the dimmer on, optionally setting the brightness."""
        if (brightness := kwargs.get(LightServiceArgument.BRIGHTNESS)) is not None:
            self._device.brightness = round(
                brightness_to_value(BRIGHTNESS_SCALE, brightness)
            )
        if not self.is_on:
            self._device.binarystate = True

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the dimmer off."""
        self._device.binarystate = False


class SHCMotionDetectorLight(SHCEntity, LightEntity):
    """Representation of the orientation light of a Motion Detector II."""

    _attr_translation_key = "motion_light"
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _device: SHCMotionDetector2

    def __init__(
        self,
        hass: HomeAssistant,
        device: SHCMotionDetector2,
        parent_id: str,
        entry_id: str,
    ) -> None:
        """Initialize the orientation light."""
        super().__init__(
            hass=hass, device=device, parent_id=parent_id, entry_id=entry_id
        )
        self._attr_unique_id = f"{device.serial}_motion"

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the light is on."""
        return self._device.binaryswitch

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness between 1 and 255."""
        return value_to_brightness(BRIGHTNESS_SCALE, self._device.multi_level_switch)

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, optionally setting the brightness."""
        if (brightness := kwargs.get(LightServiceArgument.BRIGHTNESS)) is not None:
            self._device.multi_level_switch = max(
                round(brightness_to_value(BRIGHTNESS_SCALE, brightness)),
                BRIGHTNESS_SCALE[0],
            )
        if not self.is_on:
            self._device.binaryswitch = True

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        self._device.binaryswitch = False


class SHCColorLight(SHCEntity, LightEntity):
    """Representation of a Hue or LEDVANCE light."""

    _attr_name = None
    _device: SHCLight

    def __init__(
        self,
        hass: HomeAssistant,
        device: SHCLight,
        parent_id: str,
        entry_id: str,
    ) -> None:
        """Initialize the light with the color modes the device supports."""
        super().__init__(
            hass=hass, device=device, parent_id=parent_id, entry_id=entry_id
        )
        color_modes: set[ColorMode] = set()
        if device.supports_color_hsb:
            color_modes.add(ColorMode.HS)
        if device.supports_color_temp:
            color_modes.add(ColorMode.COLOR_TEMP)
            # Bosch reports the range in mireds, so min and max swap in kelvin
            min_mired = device.min_color_temperature
            max_mired = device.max_color_temperature
            if min_mired and max_mired and min_mired != max_mired:
                self._attr_min_color_temp_kelvin = color_temperature_mired_to_kelvin(
                    max_mired
                )
                self._attr_max_color_temp_kelvin = color_temperature_mired_to_kelvin(
                    min_mired
                )
        if not color_modes:
            color_modes.add(
                ColorMode.BRIGHTNESS if device.supports_brightness else ColorMode.ONOFF
            )
        self._attr_supported_color_modes = color_modes
        self._attr_color_mode = (
            ColorMode.HS if ColorMode.HS in color_modes else next(iter(color_modes))
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the light is on."""
        return self._device.binarystate

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness between 1 and 255."""
        if not self._device.supports_brightness:
            return None
        return value_to_brightness(BRIGHTNESS_SCALE, self._device.brightness)

    @property
    @override
    def hs_color(self) -> tuple[float, float] | None:
        """Return the hue and saturation."""
        return self._device.hs_color

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature in kelvin."""
        if not (mired := self._device.color):
            return None
        return color_temperature_mired_to_kelvin(mired)

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, optionally setting brightness and color."""
        if (brightness := kwargs.get(LightServiceArgument.BRIGHTNESS)) is not None:
            self._device.brightness = max(
                round(brightness_to_value(BRIGHTNESS_SCALE, brightness)),
                BRIGHTNESS_SCALE[0],
            )
        if (kelvin := kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)) is not None:
            self._device.color = color_temperature_kelvin_to_mired(kelvin)
            self._attr_color_mode = ColorMode.COLOR_TEMP
        if (hs_color := kwargs.get(LightServiceArgument.HS_COLOR)) is not None:
            red, green, blue = color_hs_to_RGB(*hs_color)
            self._device.rgb = (red << 16) | (green << 8) | blue
            self._attr_color_mode = ColorMode.HS
        if not self.is_on:
            self._device.binarystate = True

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        self._device.binarystate = False
