"""Light platform for zcc integration."""

import logging
from typing import Any, override

from zcc import ControlPoint
from zcc.device import ControlPointDevice

from homeassistant.components.light import ColorMode, LightEntity, LightServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZimiConfigEntry
from .entity import ZimiEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZimiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Zimi Light platform."""

    api = config_entry.runtime_data

    lights: list[ZimiLight | ZimiDimmer] = [
        ZimiLight(hass, device, api, config_entry.entry_id)
        for device in api.lights
        if device.type != "dimmer"
    ]

    lights.extend(
        ZimiDimmer(hass, device, api, config_entry.entry_id)
        for device in api.lights
        if device.type == "dimmer"
    )

    async_add_entities(lights)


class ZimiLight(ZimiEntity, LightEntity):
    """Representation of a Zimi Light."""

    def __init__(
        self,
        hass: HomeAssistant,
        device: ControlPointDevice,
        api: ControlPoint,
        config_entry_id: str,
    ) -> None:
        """Initialize a ZimiLight."""

        super().__init__(hass, device, api, config_entry_id)

        self._attr_color_mode = ColorMode.ONOFF
        self._attr_supported_color_modes = {ColorMode.ONOFF}

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self._device.is_on

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on (with optional brightness)."""

        _LOGGER.debug(
            "Sending turn_on() for %s in %s", self._device.name, self._device.room
        )

        await self._device.turn_on()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""

        _LOGGER.debug(
            "Sending turn_off() for %s in %s", self._device.name, self._device.room
        )

        await self._device.turn_off()


class ZimiDimmer(ZimiLight):
    """Zimi Light supporting dimming."""

    def __init__(
        self,
        hass: HomeAssistant,
        device: ControlPointDevice,
        api: ControlPoint,
        config_entry_id: str,
    ) -> None:
        """Initialize a ZimiDimmer."""
        super().__init__(hass, device, api, config_entry_id)
        self._attr_color_mode = ColorMode.BRIGHTNESS
        self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on (with optional brightness)."""

        brightness = kwargs.get(LightServiceArgument.BRIGHTNESS, 255) * 100 / 255
        _LOGGER.debug(
            "Sending turn_on(brightness=%d) for %s in %s",
            brightness,
            self._device.name,
            self._device.room,
        )

        await self._device.set_brightness(brightness)

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness of the light."""
        return round(self._device.brightness * 255 / 100)
