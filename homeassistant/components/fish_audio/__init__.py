"""The Fish Audio integration."""

from functools import partial
import logging

from fishaudio import AsyncFishAudio
from fishaudio.exceptions import AuthenticationError, FishAudioError

from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import CONF_BACKEND, CONF_VOICE_ID
from .types import FishAudioConfigEntry, FishAudioData

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.TTS]

# Replaced by s3-pro-free; voices saved with it are migrated.
RETIRED_FREE_BACKEND = "s2.1-pro-free"
FREE_BACKEND = "s3-pro-free"


async def async_create_client(hass: HomeAssistant, api_key: str) -> AsyncFishAudio:
    """Create a Fish Audio client."""
    # The SDK's httpx client loads the CA bundle on creation, which blocks.
    return await hass.async_add_executor_job(partial(AsyncFishAudio, api_key=api_key))


async def async_setup_entry(hass: HomeAssistant, entry: FishAudioConfigEntry) -> None:
    """Set up Fish Audio from a config entry."""
    client = await async_create_client(hass, entry.data[CONF_API_KEY])

    try:
        # Validate API key by getting account credits.
        await client.account.get_credits()
    except AuthenticationError as exc:
        raise ConfigEntryAuthFailed(f"Invalid API key: {exc}") from exc
    except FishAudioError as exc:
        raise ConfigEntryNotReady(f"Error connecting to Fish Audio: {exc}") from exc

    entry.runtime_data = FishAudioData(client)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))


async def _async_update_listener(
    hass: HomeAssistant, entry: FishAudioConfigEntry
) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: FishAudioConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: FishAudioConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.minor_version < 2:
        # Fish Audio replaced s2.1-pro-free with s3-pro-free.
        unique_ids = {subentry.unique_id for subentry in entry.subentries.values()}
        for subentry in list(entry.subentries.values()):
            if subentry.data.get(CONF_BACKEND) != RETIRED_FREE_BACKEND:
                continue
            unique_id = f"{subentry.data.get(CONF_VOICE_ID)}-{FREE_BACKEND}"
            hass.config_entries.async_update_subentry(
                entry,
                subentry,
                data={**subentry.data, CONF_BACKEND: FREE_BACKEND},
                unique_id=unique_id
                if unique_id not in unique_ids
                else subentry.unique_id,
            )
            unique_ids.add(unique_id)
        hass.config_entries.async_update_entry(entry, minor_version=2)
