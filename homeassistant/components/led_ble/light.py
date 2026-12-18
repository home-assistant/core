"""LED BLE integration light platform."""

from typing import Any, cast, override

from led_ble import LEDBLE

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_EFFECT_SPEED
from .coordinator import LEDBLEConfigEntry, LEDBLECoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LEDBLEConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the light platform for LEDBLE."""
    data = entry.runtime_data
    async_add_entities([LEDBLEEntity(data.coordinator, data.device, entry.title)])


class LEDBLEEntity(CoordinatorEntity[LEDBLECoordinator], LightEntity):
    """Representation of LEDBLE device."""

    _attr_supported_color_modes = {ColorMode.RGB, ColorMode.WHITE}
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(
        self, coordinator: LEDBLECoordinator, device: LEDBLE, name: str
    ) -> None:
        """Initialize an ledble light."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = device.address
        self._attr_device_info = DeviceInfo(
            name=name,
            model=f"{device.model_data.description} {hex(device.model_num)}",
            sw_version=hex(device.version_num),
            connections={(dr.CONNECTION_BLUETOOTH, device.address)},
        )
        self._async_update_attrs()

    @callback
    def _async_update_attrs(self) -> None:
        """Handle updating _attr values."""
        device = self._device
        self._attr_color_mode = ColorMode.WHITE if device.w else ColorMode.RGB
        self._attr_brightness = device.brightness
        self._attr_rgb_color = device.rgb_unscaled
        self._attr_is_on = device.on
        self._attr_effect = device.effect
        self._attr_effect_list = device.effect_list

    async def _async_set_effect(self, effect: str, brightness: int) -> None:
        """Set an effect."""
        await self._device.async_set_effect(
            effect,
            self._device.speed or DEFAULT_EFFECT_SPEED,
            round(brightness / 255 * 100),
        )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        brightness = cast(
            int, kwargs.get(LightServiceArgument.BRIGHTNESS, self.brightness)
        )
        if not self._device.on and any(
            attr in kwargs
            for attr in (
                LightServiceArgument.EFFECT,
                LightServiceArgument.RGB_COLOR,
                LightServiceArgument.BRIGHTNESS,
                LightServiceArgument.WHITE,
            )
        ):
            # The device ignores colour, brightness and effect writes while it
            # is off, so power it on first.
            await self._device.turn_on()
        if effect := kwargs.get(LightServiceArgument.EFFECT):
            await self._async_set_effect(effect, brightness)
            return
        if LightServiceArgument.RGB_COLOR in kwargs:
            rgb = kwargs[LightServiceArgument.RGB_COLOR]
            await self._device.set_rgb(rgb, brightness)
            return
        if LightServiceArgument.BRIGHTNESS in kwargs:
            await self._device.set_brightness(brightness)
            return
        if LightServiceArgument.WHITE in kwargs:
            await self._device.set_white(kwargs[LightServiceArgument.WHITE])
            return
        await self._device.turn_on()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        await self._device.turn_off()

    @callback
    @override
    def _handle_coordinator_update(self, *args: Any) -> None:
        """Handle data update."""
        self._async_update_attrs()
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        self.async_on_remove(
            self._device.register_callback(self._handle_coordinator_update)
        )
        return await super().async_added_to_hass()
