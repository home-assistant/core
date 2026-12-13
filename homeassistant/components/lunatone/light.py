"""Platform for Lunatone light integration."""

from collections.abc import Callable
import contextlib
from functools import partial
from typing import TYPE_CHECKING, Any, override

import aiohttp
from lunatone_rest_api_client import DALIBroadcast

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightServiceArgument,
    brightness_supported,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .const import DOMAIN
from .coordinator import (
    LunatoneConfigEntry,
    LunatoneDevicesDataUpdateCoordinator,
    LunatoneInfoDataUpdateCoordinator,
)
from .entity import LunatoneEntity
from .helpers import add_entities_from_builder, format_device_identifier

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: LunatoneConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Lunatone Light platform."""
    coordinator_info = config_entry.runtime_data.coordinator_info
    coordinator_devices = config_entry.runtime_data.coordinator_devices

    config_entry_unique_id = config_entry.unique_id
    assert config_entry_unique_id is not None

    known_broadcast_entities: set[str] = set()

    @callback
    def _check_broadcast_entities() -> None:
        entity_builder: dict[str, Callable[[], LightEntity]] = {}
        for line_id in map(int, coordinator_info.data.lines):
            unique_id = format_device_identifier(config_entry_unique_id, line_id)
            entity_builder[unique_id] = partial(
                LunatoneLineBroadcastLight,
                coordinator_devices,
                coordinator_info,
                DALIBroadcast(coordinator_info.info_api.auth, line_id),
                config_entry_unique_id,
            )

        add_entities_from_builder(
            entity_builder, known_broadcast_entities, async_add_entities
        )

    _check_broadcast_entities()
    config_entry.async_on_unload(
        coordinator_info.async_add_listener(_check_broadcast_entities)
    )

    known_light_entities: set[str] = set()

    @callback
    def _check_light_entities() -> None:
        entity_builder: dict[str, Callable[[], LightEntity]] = {}
        for line_id, devices in coordinator_devices.data.items():
            for device_id in devices:
                unique_id = LunatoneLight.construct_unique_id(
                    config_entry_unique_id, device_id
                )
                entity_builder[unique_id] = partial(
                    LunatoneLight,
                    coordinator_devices,
                    coordinator_info,
                    line_id,
                    device_id,
                    config_entry_unique_id,
                )

        add_entities_from_builder(
            entity_builder, known_light_entities, async_add_entities
        )

    _check_light_entities()
    config_entry.async_on_unload(
        coordinator_devices.async_add_listener(_check_light_entities)
    )


class LunatoneLight(LunatoneEntity[LunatoneDevicesDataUpdateCoordinator], LightEntity):
    """Representation of a Lunatone light."""

    BRIGHTNESS_SCALE = (1, 100)

    _last_brightness = 255

    _attr_name = None
    _attr_min_color_temp_kelvin = 1000
    _attr_max_color_temp_kelvin = 10000

    def __init__(
        self,
        coordinator_devices: LunatoneDevicesDataUpdateCoordinator,
        coordinator_info: LunatoneInfoDataUpdateCoordinator,
        line_id: int,
        device_id: int,
        config_entry_unique_id: str,
    ) -> None:
        """Initialize a Lunatone light."""
        super().__init__(coordinator_devices, coordinator_info, line_id)
        self._device_id = device_id
        if TYPE_CHECKING:
            assert self.line_id is not None
        self._device = self.coordinator.data[self.line_id][device_id]

        unique_id = self.construct_unique_id(config_entry_unique_id, device_id)

        device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            name=self._device.data.name,
        )
        with contextlib.suppress(ValueError):
            device_info.via_device_id = dr.async_get_device_id_by_identifier(
                self.coordinator.hass,
                (
                    DOMAIN,
                    format_device_identifier(config_entry_unique_id, self.line_id),
                ),
                config_entry_id=self.coordinator.config_entry.entry_id,
            )

        self._attr_device_info = device_info
        self._attr_unique_id = unique_id

    @staticmethod
    def construct_unique_id(config_entry_unique_id: str, device_id: int) -> str:
        """Returns the unique_id for a device ID."""
        return f"{config_entry_unique_id}-device{device_id}"

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        if TYPE_CHECKING:
            assert self.line_id is not None
        return super().available and self._device_id in self.coordinator.data.get(
            self.line_id, {}
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return True if light is on."""
        return self._device.is_on

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness of this light between 0..255."""
        return (
            value_to_brightness(self.BRIGHTNESS_SCALE, self._device.brightness)
            if self._device.brightness is not None
            else None
        )

    @property
    @override
    def color_mode(self) -> ColorMode:
        """Return the color mode of the light."""
        if self._device.rgbw_color is not None:
            return ColorMode.RGBW
        if self._device.rgb_color is not None:
            return ColorMode.RGB
        if self._device.color_temperature is not None:
            return ColorMode.COLOR_TEMP
        if self._device.brightness is not None:
            return ColorMode.BRIGHTNESS
        return ColorMode.ONOFF

    @property
    @override
    def supported_color_modes(self) -> set[ColorMode]:
        """Return the supported color modes."""
        return {self.color_mode}

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temp of this light in kelvin."""
        return self._device.color_temperature

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the RGB color of this light."""
        rgb_color = self._device.rgb_color
        return rgb_color and (
            round(rgb_color[0] * 255),
            round(rgb_color[1] * 255),
            round(rgb_color[2] * 255),
        )

    @property
    @override
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return the RGBW color of this light."""
        rgbw_color = self._device.rgbw_color
        return rgbw_color and (
            round(rgbw_color[0] * 255),
            round(rgbw_color[1] * 255),
            round(rgbw_color[2] * 255),
            round(rgbw_color[3] * 255),
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if TYPE_CHECKING:
            assert self.line_id is not None
        with contextlib.suppress(KeyError):
            self._device = self.coordinator.data[self.line_id][self._device_id]
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        try:
            if brightness_supported(self.supported_color_modes):
                if LightServiceArgument.COLOR_TEMP_KELVIN in kwargs:
                    await self._device.fade_to_color_temperature(
                        kwargs[LightServiceArgument.COLOR_TEMP_KELVIN]
                    )
                if LightServiceArgument.RGB_COLOR in kwargs:
                    await self._device.fade_to_rgbw_color(
                        tuple(
                            color / 255
                            for color in kwargs[LightServiceArgument.RGB_COLOR]
                        )
                    )
                if LightServiceArgument.RGBW_COLOR in kwargs:
                    rgbw_color = tuple(
                        color / 255 for color in kwargs[LightServiceArgument.RGBW_COLOR]
                    )
                    await self._device.fade_to_rgbw_color(
                        rgbw_color[:-1], rgbw_color[-1]
                    )
                if LightServiceArgument.BRIGHTNESS in kwargs or not self.is_on:
                    await self._device.fade_to_brightness(
                        brightness_to_value(
                            self.BRIGHTNESS_SCALE,
                            kwargs.get(
                                LightServiceArgument.BRIGHTNESS, self._last_brightness
                            ),
                        )
                    )
            else:
                await self._device.switch_on()
        except aiohttp.ClientConnectionError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_turn_on_light",
                translation_placeholders={"entity": self.entity_id},
            ) from ex
        await self.coordinator.async_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        try:
            if brightness_supported(self.supported_color_modes):
                if self.brightness:
                    self._last_brightness = self.brightness
                await self._device.fade_to_brightness(0)
            else:
                await self._device.switch_off()
        except aiohttp.ClientConnectionError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_turn_off_light",
                translation_placeholders={"entity": self.entity_id},
            ) from ex
        await self.coordinator.async_refresh()


class LunatoneLineBroadcastLight(
    LunatoneEntity[LunatoneDevicesDataUpdateCoordinator], LightEntity
):
    """Representation of a Lunatone line broadcast light."""

    BRIGHTNESS_SCALE = (1, 100)

    _last_brightness = 255

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_name = None
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    def __init__(
        self,
        coordinator_devices: LunatoneDevicesDataUpdateCoordinator,
        coordinator_info: LunatoneInfoDataUpdateCoordinator,
        broadcast: DALIBroadcast,
        config_entry_unique_id: str,
    ) -> None:
        """Initialize a Lunatone line broadcast light."""
        super().__init__(coordinator_devices, coordinator_info, broadcast.line)
        self._broadcast = broadcast

        unique_id = format_device_identifier(config_entry_unique_id, self.line_id)
        self._attr_device_info = dr.DeviceInfo(identifiers={(DOMAIN, unique_id)})
        self._attr_unique_id = unique_id

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        info_data = self.coordinator_info.data
        return (
            super().available
            and self.coordinator_info.last_update_success
            and self.line_id is not None
            and info_data.is_line_status_ok(self.line_id)
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return True if light is on."""
        devices = (
            self.coordinator.data.get(self.line_id, {}).values()
            if self.line_id is not None
            else (
                device
                for devices in self.coordinator.data.values()
                for device in devices.values()
            )
        )
        return any(device.is_on for device in devices)

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness of this light between 0..255."""
        devices = (
            self.coordinator.data.get(self.line_id, {}).values()
            if self.line_id is not None
            else (
                device
                for devices in self.coordinator.data.values()
                for device in devices.values()
            )
        )
        brightness_values = {
            device.brightness
            for device in devices
            if device.is_on and device.brightness is not None
        }
        return (
            value_to_brightness(self.BRIGHTNESS_SCALE, next(iter(brightness_values)))
            if len(brightness_values) == 1
            else None
        )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the line to turn on."""
        try:
            await self._broadcast.fade_to_brightness(
                brightness_to_value(
                    self.BRIGHTNESS_SCALE,
                    kwargs.get(LightServiceArgument.BRIGHTNESS, self._last_brightness),
                )
            )
        except aiohttp.ClientConnectionError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_turn_on_light",
                translation_placeholders={"entity": self.entity_id},
            ) from ex
        await self.coordinator.async_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the line to turn off."""
        try:
            if self.is_on and self.brightness:
                self._last_brightness = self.brightness
            await self._broadcast.fade_to_brightness(0)
        except aiohttp.ClientConnectionError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_turn_off_light",
                translation_placeholders={"entity": self.entity_id},
            ) from ex
        await self.coordinator.async_refresh()
