"""Remote control support for Apple TV."""

import asyncio
from collections.abc import Iterable
from typing import Any, override

from homeassistant.components.remote import (
    DEFAULT_DELAY_SECS,
    RemoteEntity,
    RemoteServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.trigger import PluggableAction

from . import LOGGER
from .const import TV_STATE_OFF, TV_STATE_ON
from .coordinator import PhilipsTVConfigEntry, PhilipsTVDataUpdateCoordinator
from .entity import PhilipsJsEntity
from .helpers import async_get_turn_on_trigger


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: PhilipsTVConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the configuration entry."""
    coordinator = config_entry.runtime_data
    async_add_entities([PhilipsTVRemote(coordinator)])


class PhilipsTVRemote(PhilipsJsEntity, RemoteEntity):
    """Device that sends commands."""

    _attr_translation_key = "remote"

    def __init__(
        self,
        coordinator: PhilipsTVDataUpdateCoordinator,
    ) -> None:
        """Initialize the Philips TV."""
        super().__init__(coordinator)
        self._tv = coordinator.api
        self._attr_unique_id = coordinator.unique_id
        self._turn_on = PluggableAction(self.async_write_ha_state)

    @override
    async def async_added_to_hass(self) -> None:
        """Handle being added to hass."""
        await super().async_added_to_hass()

        if (entry := self.registry_entry) and entry.device_id:
            self.async_on_remove(
                self._turn_on.async_register(
                    self.hass, async_get_turn_on_trigger(entry.device_id)
                )
            )

    @property
    @override
    def available(self) -> bool:
        """Return if available, a TV that is off needs an automation to turn on."""
        return super().available or (not self._tv.on and bool(self._turn_on))

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if device is on."""
        if not self._tv.on:
            return False
        if self._tv.powerstate is not None:
            return self._tv.powerstate == TV_STATE_ON
        return self._tv.screenstate != TV_STATE_OFF

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the device on."""
        if self._tv.on and self._tv.powerstate:
            await self._tv.setPowerState("On")
        else:
            await self._turn_on.async_run(self.hass, self._context)
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the device off."""
        if not self.is_on:
            LOGGER.debug("Tv was already turned off")
            return
        if self._tv.powerstate:
            await self._tv.setPowerState("Standby")
        else:
            await self._tv.sendKey("Standby")
        self.async_write_ha_state()

    @override
    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send a command to one device."""
        num_repeats = kwargs[RemoteServiceArgument.NUM_REPEATS]
        delay = kwargs.get(RemoteServiceArgument.DELAY_SECS, DEFAULT_DELAY_SECS)

        for _ in range(num_repeats):
            for single_command in command:
                LOGGER.debug("Sending command %s", single_command)
                await self._tv.sendKey(single_command)
                await asyncio.sleep(delay)
