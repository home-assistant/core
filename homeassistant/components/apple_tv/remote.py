"""Remote control support for Apple TV."""

import asyncio
from collections.abc import Iterable
import logging
from typing import Any, override

from pyatv.const import InputAction

from homeassistant.components.remote import (
    DEFAULT_DELAY_SECS,
    DEFAULT_HOLD_SECS,
    RemoteEntity,
    RemoteServiceArgument,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AppleTvConfigEntry
from .const import DOMAIN
from .entity import AppleTVEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0
COMMAND_TO_ATTRIBUTE = {
    "wakeup": ("power", "turn_on"),
    "suspend": ("power", "turn_off"),
    "turn_on": ("power", "turn_on"),
    "turn_off": ("power", "turn_off"),
    "volume_up": ("audio", "volume_up"),
    "volume_down": ("audio", "volume_down"),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AppleTvConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Load Apple TV remote based on a config entry."""
    name: str = config_entry.data[CONF_NAME]
    # apple_tv config entries always have a unique id
    assert config_entry.unique_id is not None
    manager = config_entry.runtime_data
    async_add_entities([AppleTVRemote(name, config_entry.unique_id, manager)])


class AppleTVRemote(AppleTVEntity, RemoteEntity):
    """Device that sends commands to an Apple TV."""

    _attr_name = None

    @property
    @override
    def is_on(self) -> bool:
        """Return true if device is on."""
        return self.atv is not None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the device on."""
        await self.manager.connect()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the device off."""
        await self.manager.disconnect()

    @override
    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send a command to one device."""
        num_repeats = kwargs[RemoteServiceArgument.NUM_REPEATS]
        delay = kwargs.get(RemoteServiceArgument.DELAY_SECS, DEFAULT_DELAY_SECS)
        hold_secs = kwargs.get(RemoteServiceArgument.HOLD_SECS, DEFAULT_HOLD_SECS)

        atv = self.atv
        if not atv:
            if self.manager.is_connecting:
                # The transport was cleared for a reconnect, so the sequence
                # would be dropped without reaching the device. Report it as a
                # failed command instead of reporting success.
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="not_connected",
                )
            _LOGGER.error("Unable to send commands, not connected to %s", self.name)
            return

        for _ in range(num_repeats):
            for single_command in command:
                if atv is not self.atv:
                    # The connection was re-established while the sequence was
                    # running, so the remaining commands cannot be sent on it
                    _LOGGER.debug(
                        "Connection to %s changed, aborting command sequence",
                        self.name,
                    )
                    return
                attr_value: Any = None
                if attributes := COMMAND_TO_ATTRIBUTE.get(single_command):
                    attr_value = atv
                    for attr_name in attributes:
                        attr_value = getattr(attr_value, attr_name, None)
                if not attr_value:
                    attr_value = getattr(atv.remote_control, single_command, None)
                if not attr_value:
                    raise ValueError("Command not found. Exiting sequence")

                _LOGGER.debug("Sending command %s", single_command)

                if hold_secs >= 1:
                    await attr_value(action=InputAction.Hold)
                else:
                    await attr_value()

                await asyncio.sleep(delay)
