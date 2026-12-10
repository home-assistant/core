"""Xbox Remote support."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from functools import wraps
import logging
from typing import Any, Concatenate, override

from httpx2 import HTTPStatusError, RequestError, TimeoutException
from pythonxbox.api.provider.smartglass import SmartglassProvider
from pythonxbox.api.provider.smartglass.models import (
    CommandResponse,
    InputKeyType,
    PowerState,
)

from homeassistant.components.remote import (
    DEFAULT_DELAY_SECS,
    RemoteEntity,
    RemoteServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import XboxConfigEntry
from .entity import XboxConsoleBaseEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

MAP_COMMAND: dict[
    str,
    Callable[
        [SmartglassProvider], Callable[[str], Coroutine[Any, Any, CommandResponse]]
    ],
] = {
    "WakeUp": lambda x: x.wake_up,
    "TurnOff": lambda x: x.turn_off,
    "Reboot": lambda x: x.reboot,
    "Mute": lambda x: x.mute,
    "Unmute": lambda x: x.unmute,
    "Play": lambda x: x.play,
    "Pause": lambda x: x.pause,
    "Previous": lambda x: x.previous,
    "Next": lambda x: x.next,
    "GoHome": lambda x: x.go_home,
    "GoBack": lambda x: x.go_back,
    "ShowGuideTab": lambda x: x.show_guide_tab,
    "ShowGuide": lambda x: x.show_tv_guide,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Xbox media_player from a config entry."""
    devices_added: set[str] = set()

    coordinator = entry.runtime_data.status
    consoles = entry.runtime_data.consoles

    @callback
    def add_entities() -> None:
        nonlocal devices_added

        new_devices = set(consoles.data) - devices_added

        if new_devices:
            async_add_entities(
                [
                    XboxRemote(consoles.data[console_id], coordinator)
                    for console_id in new_devices
                ]
            )

            devices_added |= new_devices
        devices_added &= set(consoles.data)

    entry.async_on_unload(consoles.async_add_listener(add_entities))
    add_entities()


def exception_handler[**_P, _R](
    func: Callable[Concatenate[XboxRemote, _P], Awaitable[_R]],
) -> Callable[Concatenate[XboxRemote, _P], Coroutine[Any, Any, _R]]:
    """Catch Xbox errors."""

    @wraps(func)
    async def wrapper(
        self: XboxRemote,
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Catch Xbox errors and raise HomeAssistantError."""
        try:
            return await func(self, *args, **kwargs)
        except TimeoutException as e:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="timeout_exception",
            ) from e
        except (RequestError, HTTPStatusError) as e:
            _LOGGER.debug("Xbox exception:", exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="request_exception",
            ) from e

    return wrapper


class XboxRemote(XboxConsoleBaseEntity, RemoteEntity):
    """Representation of an Xbox remote."""

    @property
    @override
    def is_on(self) -> bool:
        """Return True if device is on."""
        return self.data.status.power_state == PowerState.On

    @exception_handler
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the Xbox on."""
        if (
            err := await self.client.smartglass.wake_up(self._console.id)
        ).status.error_code != "OK":
            _LOGGER.debug(
                "Xbox error: %s (%s)", err.status.error_message, err.status.error_code
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="turn_on_failed",
            )

    @exception_handler
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the Xbox off."""
        await self.client.smartglass.turn_off(self._console.id)

    @exception_handler
    @override
    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send controller or text input to the Xbox."""
        num_repeats = kwargs[RemoteServiceArgument.NUM_REPEATS]
        delay = kwargs.get(RemoteServiceArgument.DELAY_SECS, DEFAULT_DELAY_SECS)

        for _ in range(num_repeats):
            for single_command in command:
                if single_command in InputKeyType:
                    button = InputKeyType(single_command)
                    await self.client.smartglass.press_button(self._console.id, button)
                elif single_command in MAP_COMMAND:
                    if (
                        err := await MAP_COMMAND[single_command](
                            self.client.smartglass
                        )(self._console.id)
                    ).status.error_code != "OK":
                        _LOGGER.debug(
                            "Xbox error: %s (%s)",
                            err.status.error_message,
                            err.status.error_code,
                        )
                        raise HomeAssistantError(
                            translation_domain=DOMAIN,
                            translation_key="command_failed",
                        )
                else:
                    await self.client.smartglass.insert_text(
                        self._console.id, single_command.removeprefix("text:")
                    )
                await asyncio.sleep(delay)
