"""Test TTS platform of OpenAI Conversation integration."""

from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx2
from openai import RateLimitError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import tts
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.tts import (
    TextToSpeechCommonOption,
    TextToSpeechServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import entity_registry as er

from tests.components.tts.common import retrieve_media


@pytest.fixture(autouse=True)
def tts_mutagen_mock_fixture_autouse(tts_mutagen_mock: MagicMock) -> None:
    """Mock writing tags."""


@pytest.fixture(autouse=True)
def mock_tts_cache_dir_autouse(mock_tts_cache_dir: Path) -> None:
    """Mock the TTS cache dir with empty dir."""


@pytest.fixture
async def calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Mock media player calls."""
    return async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)


@pytest.fixture(autouse=True)
async def setup_internal_url(hass: HomeAssistant) -> None:
    """Set up internal url."""
    await async_process_ha_core_config(
        hass, {"internal_url": "http://example.local:8123"}
    )


@pytest.mark.parametrize(
    "service_data",
    [
        {
            TargetKey.ENTITY_ID: "tts.openai_tts",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
            TextToSpeechServiceArgument.OPTIONS: {},
        },
        {
            TargetKey.ENTITY_ID: "tts.openai_tts",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
            TextToSpeechServiceArgument.OPTIONS: {
                TextToSpeechCommonOption.VOICE: "voice2"
            },
        },
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_tts(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_create_speech: MagicMock,
    entity_registry: er.EntityRegistry,
    calls: list[ServiceCall],
    service_data: dict[str, Any],
) -> None:
    """Test text to speech generation."""
    entity_id = "tts.openai_tts"

    # Ensure entity is linked to the subentry
    entity_entry = entity_registry.async_get(entity_id)
    tts_entry = next(
        iter(
            entry
            for entry in mock_config_entry.subentries.values()
            if entry.subentry_type == "tts"
        )
    )
    assert entity_entry is not None
    assert entity_entry.config_entry_id == mock_config_entry.entry_id
    assert entity_entry.config_subentry_id == tts_entry.subentry_id

    # Mock the OpenAI response stream
    mock_create_speech.return_value = [b"mock aud", b"io data"]

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        service_data,
        blocking=True,
    )

    assert len(calls) == 1
    assert (
        await retrieve_media(
            hass,
            hass_client,
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID],
        )
        == HTTPStatus.OK
    )
    voice_id = service_data[TextToSpeechServiceArgument.OPTIONS].get(
        TextToSpeechCommonOption.VOICE, "marin"
    )
    mock_create_speech.assert_called_once_with(
        model="gpt-4o-mini-tts",
        voice=voice_id,
        input="There is a person at the front door.",
        instructions="",
        speed=1.0,
        response_format="mp3",
    )


@pytest.mark.parametrize(
    ("preferred_format", "expected_response_format"),
    [
        ("ogg", "opus"),
        ("oga", "opus"),
        ("mp3", "mp3"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_tts_preferred_format(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_create_speech: MagicMock,
    calls: list[ServiceCall],
    preferred_format: str,
    expected_response_format: str,
) -> None:
    """Test text to speech preferred format handling."""
    mock_create_speech.return_value = [b"mock audio data"]

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.openai_tts",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
            TextToSpeechServiceArgument.OPTIONS: {
                TextToSpeechCommonOption.PREFERRED_FORMAT: preferred_format
            },
        },
        blocking=True,
    )

    assert len(calls) == 1
    assert (
        await retrieve_media(
            hass,
            hass_client,
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID],
        )
        == HTTPStatus.OK
    )
    mock_create_speech.assert_called_once_with(
        model="gpt-4o-mini-tts",
        voice="marin",
        input="There is a person at the front door.",
        instructions="",
        speed=1.0,
        response_format=expected_response_format,
    )


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_raw_preferred_format_returns_pcm(
    hass: HomeAssistant,
    mock_create_speech: MagicMock,
) -> None:
    """Test raw preferred format is returned as pcm."""
    tts_entity = hass.data[tts.DOMAIN].get_entity("tts.openai_tts")
    mock_create_speech.return_value = [b"mock audio data"]

    result = await tts_entity.async_get_tts_audio(
        "There is a person at the front door.",
        "en-US",
        {
            TextToSpeechCommonOption.PREFERRED_FORMAT: "raw",
            TextToSpeechCommonOption.VOICE: "marin",
        },
    )

    assert result == ("pcm", b"mock audio data")
    mock_create_speech.assert_called_once_with(
        model="gpt-4o-mini-tts",
        voice="marin",
        input="There is a person at the front door.",
        instructions="",
        speed=1.0,
        response_format="pcm",
    )


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_create_speech: MagicMock,
    entity_registry: er.EntityRegistry,
    calls: list[ServiceCall],
) -> None:
    """Test exception handling during text to speech generation."""
    # Mock the OpenAI response stream
    mock_create_speech.side_effect = RateLimitError(
        response=httpx2.Response(
            429,
            request=httpx2.Request("POST", "https://api.openai.com/v1/audio/speech"),
        ),
        body=None,
        message="Rate limit exceeded",
    )

    service_data = {
        TargetKey.ENTITY_ID: "tts.openai_tts",
        TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
        TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
        TextToSpeechServiceArgument.OPTIONS: {TextToSpeechCommonOption.VOICE: "voice1"},
    }

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        service_data,
        blocking=True,
    )

    assert len(calls) == 1
    assert (
        await retrieve_media(
            hass,
            hass_client,
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID],
        )
        == HTTPStatus.INTERNAL_SERVER_ERROR
    )
    mock_create_speech.assert_called_once_with(
        model="gpt-4o-mini-tts",
        voice="voice1",
        input="There is a person at the front door.",
        instructions="",
        speed=1.0,
        response_format="mp3",
    )
