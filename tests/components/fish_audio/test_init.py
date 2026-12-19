"""Tests for the Fish Audio integration setup."""

from unittest.mock import AsyncMock

from fishaudio import FishAudioError, ServerError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.fish_audio.const import (
    CONF_BACKEND,
    CONF_LATENCY,
    CONF_VOICE_ID,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant


async def test_setup(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test entry setup and unload."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Unload
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "exception",
    [
        FishAudioError("Connection error"),
        ServerError(500, "Connection error"),
    ],
)
async def test_setup_retry_on_error(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test entry setup with API errors that should trigger retry."""
    mock_fishaudio_client.account.get_credits.side_effect = exception
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


def _voice(voice_id: str, backend: str, title: str) -> ConfigSubentryData:
    """Return the data of a saved voice."""
    return ConfigSubentryData(
        data={CONF_VOICE_ID: voice_id, CONF_BACKEND: backend, CONF_LATENCY: "balanced"},
        subentry_type="tts",
        title=title,
        subentry_id=f"{voice_id}-{backend}",
        unique_id=f"{voice_id}-{backend}",
    )


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_migrate_retired_free_model(hass: HomeAssistant) -> None:
    """Test voices saved with s2.1-pro-free move to its replacement, s3-pro-free."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "test-key"},
        unique_id="test_user",
        version=1,
        minor_version=1,
        subentries_data=[
            _voice("voice-a", "s2.1-pro-free", "Free Voice"),
            _voice("voice-b", "s2.1-pro", "Paid Voice"),
            # The free voice of voice-c already exists on the new model.
            _voice("voice-c", "s2.1-pro-free", "Old Free C"),
            _voice("voice-c", "s3-pro-free", "New Free C"),
        ],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    voices = {
        s.title: (s.data[CONF_BACKEND], s.unique_id) for s in entry.subentries.values()
    }
    assert voices == {
        "Free Voice": ("s3-pro-free", "voice-a-s3-pro-free"),
        "Paid Voice": ("s2.1-pro", "voice-b-s2.1-pro"),
        "Old Free C": ("s3-pro-free", "voice-c-s2.1-pro-free"),
        "New Free C": ("s3-pro-free", "voice-c-s3-pro-free"),
    }
