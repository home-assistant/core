"""Zerproc light platform."""

from datetime import timedelta
import logging
from typing import Any, override

import pyzerproc

from homeassistant.components.light import ColorMode, LightEntity, LightServiceArgument
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import color as color_util

from . import ZerprocConfigEntry
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DISCOVERY_INTERVAL = timedelta(seconds=60)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZerprocConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zerproc light devices."""
    warned = False
    unloaded = False

    def _mark_unloaded() -> None:
        nonlocal unloaded
        unloaded = True

    config_entry.async_on_unload(_mark_unloaded)

    async def discover(*args):
        """Wrap discovery to include params."""
        nonlocal warned
        try:
            lights = await pyzerproc.discover()
        except pyzerproc.ZerprocException:
            if warned is False:
                _LOGGER.warning("Error discovering Zerproc lights", exc_info=True)
                warned = True
            return

        warned = False
        if unloaded or config_entry.state not in (
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.LOADED,
        ):
            return

        discovered_addresses = config_entry.runtime_data
        entities = []
        for light in lights:
            if light.address not in discovered_addresses:
                discovered_addresses.add(light.address)
                entities.append(ZerprocLight(light))

        if entities:
            async_add_entities(entities, update_before_add=True)

    # Initial discovery
    hass.async_create_task(discover())

    # Perform recurring discovery of new devices
    config_entry.async_on_unload(
        async_track_time_interval(hass, discover, DISCOVERY_INTERVAL)
    )


class ZerprocLight(LightEntity):
    """Representation of a Zerproc Light."""

    _attr_color_mode = ColorMode.HS
    _attr_supported_color_modes = {ColorMode.HS}
    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "light"

    def __init__(self, light) -> None:
        """Initialize a Zerproc light."""
        self._light = light
        self._attr_unique_id = light.address
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, light.address)},
            manufacturer="Zerproc",
            name=light.name,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        self.async_on_remove(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._hass_stop)
        )

    async def _hass_stop(self, event: Event) -> None:
        """Run on EVENT_HOMEASSISTANT_STOP."""
        await self.async_will_remove_from_hass()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        try:
            await self._light.disconnect()
        except pyzerproc.ZerprocException:
            _LOGGER.debug(
                "Exception disconnecting from %s", self._light.address, exc_info=True
            )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        if (
            LightServiceArgument.BRIGHTNESS in kwargs
            or LightServiceArgument.HS_COLOR in kwargs
        ):
            default_hs = (0, 0) if self.hs_color is None else self.hs_color
            hue_sat = kwargs.get(LightServiceArgument.HS_COLOR, default_hs)

            default_brightness = 255 if self.brightness is None else self.brightness
            brightness = kwargs.get(LightServiceArgument.BRIGHTNESS, default_brightness)

            rgb = color_util.color_hsv_to_RGB(
                hue_sat[0], hue_sat[1], brightness / 255 * 100
            )
            await self._light.set_color(*rgb)
        else:
            await self._light.turn_on()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        await self._light.turn_off()

    async def async_update(self) -> None:
        """Fetch new state data for this light."""
        try:
            if not self.available:
                await self._light.connect()
            state = await self._light.get_state()
        except pyzerproc.ZerprocException:
            if self.available:
                _LOGGER.warning("Unable to connect to %s", self._light.address)
            self._attr_available = False
            return
        if not self.available:
            _LOGGER.warning("Reconnected to %s", self._light.address)
            self._attr_available = True
        self._attr_is_on = state.is_on
        hsv = color_util.color_RGB_to_hsv(*state.color)
        self._attr_hs_color = hsv[:2]
        self._attr_brightness = round((hsv[2] / 100) * 255)
