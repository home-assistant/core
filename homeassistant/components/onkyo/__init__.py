"""The onkyo component."""

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    DOMAIN,
    OPTION_INPUT_SOURCES,
    OPTION_LISTENING_MODES,
    InputSource,
    ListeningMode,
)
from .coordinator import ChannelMutingCoordinator
from .receiver import ReceiverManager, async_interview
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.MEDIA_PLAYER, Platform.SWITCH]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class OnkyoData:
    """Config Entry data."""

    manager: ReceiverManager
    sources: dict[InputSource, str]
    sound_modes: dict[ListeningMode, str]
    channel_muting_coordinator: ChannelMutingCoordinator


type OnkyoConfigEntry = ConfigEntry[OnkyoData]


async def async_setup(hass: HomeAssistant, _: ConfigType) -> bool:
    """Set up Onkyo component."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: OnkyoConfigEntry) -> None:
    """Set up the Onkyo config entry."""
    host = entry.data[CONF_HOST]

    try:
        info = await async_interview(host)
    except TimeoutError as exc:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="interview_timeout",
            translation_placeholders={"host": host},
        ) from exc
    except OSError as exc:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="interview_error",
            translation_placeholders={"host": host},
        ) from exc

    manager = ReceiverManager(hass, entry, info)

    sources_store: dict[str, str] = entry.options[OPTION_INPUT_SOURCES]
    sources = {InputSource(k): v for k, v in sources_store.items()}

    sound_modes_store: dict[str, str] = entry.options.get(OPTION_LISTENING_MODES, {})
    sound_modes = {ListeningMode(k): v for k, v in sound_modes_store.items()}

    channel_muting_coordinator = ChannelMutingCoordinator(hass, entry, manager)

    entry.runtime_data = OnkyoData(
        manager, sources, sound_modes, channel_muting_coordinator
    )

    if error := await manager.start():
        try:
            await error
        except OSError as exc:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"host": host},
            ) from exc

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    manager.set_ready()


async def async_unload_entry(hass: HomeAssistant, entry: OnkyoConfigEntry) -> None:
    """Unload Onkyo config entry."""
    entry.runtime_data.manager.start_unloading()

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
