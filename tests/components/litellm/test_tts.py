"""Test TTS platform of LiteLLM integration."""

from collections.abc import AsyncGenerator
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
from openai import APIConnectionError, AuthenticationError, OpenAIError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import tts
from homeassistant.components.litellm.const import (
    CONF_TTS_PREFERRED_FORMAT,
    CONF_TTS_VOICE,
    DOMAIN,
)
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.tts import (
    TextToSpeechCommonOption,
    TextToSpeechServiceArgument,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigSubentryData
from homeassistant.const import (
    CONF_API_KEY,
    CONF_MODEL,
    CONF_URL,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.core_config import async_process_ha_core_config

from . import setup_integration
from .conftest import TEST_URL

from tests.components.tts.common import retrieve_media

ENTITY_ID = "tts.tts_1"
MESSAGE = "There is a person at the front door."


@pytest.fixture(autouse=True)
def tts_mutagen_mock_fixture_autouse(tts_mutagen_mock: MagicMock) -> None:
    """Mock writing tags."""


@pytest.fixture(autouse=True)
def mock_tts_cache_dir_autouse(mock_tts_cache_dir: Path) -> None:
    """Mock the TTS cache dir with empty dir."""


@pytest.fixture(autouse=True)
async def setup_internal_url(hass: HomeAssistant) -> None:
    """Set up internal url."""
    await async_process_ha_core_config(
        hass, {"internal_url": "http://example.local:8123"}
    )


@pytest.fixture
async def calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Mock media player calls."""
    return async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)


async def _setup_tts_entry(
    hass: HomeAssistant, format_data: dict[str, str]
) -> MockConfigEntry:
    """Set up a LiteLLM entry with a TTS subentry."""
    entry = MockConfigEntry(
        title="localhost:4000",
        domain=DOMAIN,
        data={CONF_URL: TEST_URL, CONF_API_KEY: "bla"},
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_MODEL: "tts-1",
                    CONF_TTS_VOICE: "alloy",
                    **format_data,
                },
                subentry_id="TTS",
                subentry_type="tts",
                title="tts-1",
                unique_id=None,
            )
        ],
    )
    await setup_integration(hass, entry)
    return entry


@pytest.fixture
async def tts_config_entry(
    hass: HomeAssistant, mock_openai_client: AsyncMock
) -> MockConfigEntry:
    """Set up a LiteLLM entry with a TTS subentry."""
    return await _setup_tts_entry(hass, {})


async def _speak(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    calls: list[ServiceCall],
    options: dict[str, Any],
) -> HTTPStatus:
    """Speak a message and return the status of fetching its audio."""
    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: MESSAGE,
            TextToSpeechServiceArgument.OPTIONS: options,
        },
        blocking=True,
    )
    return await retrieve_media(
        hass, hass_client, calls[-1].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
    )


@pytest.mark.usefixtures("tts_config_entry")
@pytest.mark.parametrize(
    ("options", "voice"),
    [
        pytest.param({}, "alloy", id="configured-voice"),
        pytest.param(
            {TextToSpeechCommonOption.VOICE: "af_bella"}, "af_bella", id="voice-option"
        ),
    ],
)
async def test_tts(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
    options: dict[str, Any],
    voice: str,
) -> None:
    """Test speech is generated with the configured model and voice."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )

    assert await _speak(hass, hass_client, calls, options) == HTTPStatus.OK
    mock_openai_client.audio.speech.create.assert_awaited_once_with(
        model="tts-1", voice=voice, input=MESSAGE, response_format="mp3"
    )


@pytest.mark.parametrize(
    ("format_data", "expected_codec", "expected_extension"),
    [
        pytest.param({}, "mp3", "mp3", id="default"),
        pytest.param({CONF_TTS_PREFERRED_FORMAT: "mp3"}, "mp3", "mp3", id="mp3"),
        pytest.param({CONF_TTS_PREFERRED_FORMAT: "opus"}, "opus", "ogg", id="opus"),
        pytest.param({CONF_TTS_PREFERRED_FORMAT: "aac"}, "aac", "aac", id="aac"),
        pytest.param({CONF_TTS_PREFERRED_FORMAT: "flac"}, "flac", "flac", id="flac"),
        pytest.param({CONF_TTS_PREFERRED_FORMAT: "wav"}, "wav", "wav", id="wav"),
        pytest.param(
            {CONF_TTS_PREFERRED_FORMAT: "wma"},
            "mp3",
            "mp3",
            id="unsupported-fallback",
        ),
    ],
)
async def test_tts_preferred_format(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
    format_data: dict[str, str],
    expected_codec: str,
    expected_extension: str,
) -> None:
    """Test the preferred format is resolved, sent, and returned."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    await _setup_tts_entry(hass, format_data)
    entity = hass.data[tts.DOMAIN].get_entity(ENTITY_ID)
    assert entity is not None

    assert await entity.async_get_tts_audio(
        MESSAGE, "en-US", dict(entity.default_options)
    ) == (expected_extension, b"mock audio")
    mock_openai_client.audio.speech.create.assert_awaited_once_with(
        model="tts-1",
        voice="alloy",
        input=MESSAGE,
        response_format=expected_codec,
    )


async def test_tts_opus_service(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
) -> None:
    """Test Opus format works with the TTS manager."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    await _setup_tts_entry(hass, {CONF_TTS_PREFERRED_FORMAT: "opus"})

    assert (
        await _speak(
            hass,
            hass_client,
            calls,
            {TextToSpeechCommonOption.PREFERRED_FORMAT: "ogg"},
        )
        == HTTPStatus.OK
    )
    mock_openai_client.audio.speech.create.assert_awaited_once_with(
        model="tts-1",
        voice="alloy",
        input=MESSAGE,
        response_format="opus",
    )


async def test_tts_opus_conversion(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
) -> None:
    """Test the TTS manager receives the Ogg extension for Opus conversions."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    await _setup_tts_entry(hass, {CONF_TTS_PREFERRED_FORMAT: "opus"})

    async def converted_audio() -> AsyncGenerator[bytes]:
        yield b"converted audio"

    with patch(
        "homeassistant.components.tts.ffmpeg.async_convert_audio",
        return_value=converted_audio(),
    ) as mock_convert_audio:
        assert (
            await _speak(
                hass,
                hass_client,
                calls,
                {TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
            )
            == HTTPStatus.OK
        )

    assert mock_convert_audio.call_args.args[1] == "ogg"
    assert mock_convert_audio.call_args.kwargs["to_extension"] == "wav"


@pytest.mark.usefixtures("mock_openai_client")
async def test_tts_default_options(hass: HomeAssistant) -> None:
    """Test the synthesis format is not a default stream option."""
    await _setup_tts_entry(hass, {CONF_TTS_PREFERRED_FORMAT: "wav"})
    entity = hass.data[tts.DOMAIN].get_entity(ENTITY_ID)
    assert entity is not None

    assert TextToSpeechCommonOption.PREFERRED_FORMAT not in entity.default_options


@pytest.mark.usefixtures("mock_openai_client")
async def test_tts_override_media_passthrough(
    hass: HomeAssistant,
    tmp_path: Path,
) -> None:
    """Test Assist override media keeps the passthrough path."""
    await _setup_tts_entry(hass, {CONF_TTS_PREFERRED_FORMAT: "wav"})
    stream = tts.async_create_stream(hass, ENTITY_ID)
    override_path = tmp_path / "acknowledge.mp3"
    stream.async_override_result(override_path)

    assert stream.async_get_media_path() == override_path


async def test_tts_profile_format_used_for_backend(
    hass: HomeAssistant,
    mock_openai_client: AsyncMock,
) -> None:
    """Test the profile format is used even when a runtime format is requested."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    await _setup_tts_entry(hass, {CONF_TTS_PREFERRED_FORMAT: "wav"})
    entity = hass.data[tts.DOMAIN].get_entity(ENTITY_ID)
    assert entity is not None
    options = {
        **entity.default_options,
        TextToSpeechCommonOption.PREFERRED_FORMAT: "mp3",
    }

    assert await entity.async_get_tts_audio(MESSAGE, "en-US", options) == (
        "wav",
        b"mock audio",
    )
    mock_openai_client.audio.speech.create.assert_awaited_once_with(
        model="tts-1",
        voice="alloy",
        input=MESSAGE,
        response_format="wav",
    )


async def test_tts_subentry_preferred_format(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
    tts_config_entry: MockConfigEntry,
) -> None:
    """Test the preferred format configured on the subentry is used."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    subentry = tts_config_entry.subentries["TTS"]
    hass.config_entries.async_update_subentry(
        tts_config_entry,
        subentry,
        data={**subentry.data, CONF_TTS_PREFERRED_FORMAT: "wav"},
    )
    await hass.async_block_till_done()

    assert (
        await _speak(
            hass,
            hass_client,
            calls,
            {TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
        )
        == HTTPStatus.OK
    )
    mock_openai_client.audio.speech.create.assert_awaited_once_with(
        model="tts-1", voice="alloy", input=MESSAGE, response_format="wav"
    )


async def test_tts_new_model_skips_cache(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
    tts_config_entry: MockConfigEntry,
) -> None:
    """Test a message is spoken again by the new model after a model change."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    assert await _speak(hass, hass_client, calls, {}) == HTTPStatus.OK

    subentry = tts_config_entry.subentries["TTS"]
    hass.config_entries.async_update_subentry(
        tts_config_entry,
        subentry,
        data={**subentry.data, CONF_MODEL: "gpt-4o-mini-tts"},
    )
    await hass.async_block_till_done()

    assert await _speak(hass, hass_client, calls, {}) == HTTPStatus.OK
    assert mock_openai_client.audio.speech.create.await_count == 2
    mock_openai_client.audio.speech.create.assert_awaited_with(
        model="gpt-4o-mini-tts", voice="alloy", input=MESSAGE, response_format="mp3"
    )


async def test_tts_new_format_skips_cache(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
    tts_config_entry: MockConfigEntry,
) -> None:
    """Test a message is spoken again by the new format after a format change."""
    mock_openai_client.audio.speech.create = AsyncMock(
        return_value=MagicMock(content=b"mock audio")
    )
    assert await _speak(hass, hass_client, calls, {}) == HTTPStatus.OK

    subentry = tts_config_entry.subentries["TTS"]
    hass.config_entries.async_update_subentry(
        tts_config_entry,
        subentry,
        data={**subentry.data, CONF_TTS_PREFERRED_FORMAT: "flac"},
    )
    await hass.async_block_till_done()

    async def converted_audio() -> AsyncGenerator[bytes]:
        yield b"converted audio"

    with patch(
        "homeassistant.components.tts.ffmpeg.async_convert_audio",
        return_value=converted_audio(),
    ):
        assert await _speak(hass, hass_client, calls, {}) == HTTPStatus.OK
    assert mock_openai_client.audio.speech.create.await_count == 2
    mock_openai_client.audio.speech.create.assert_awaited_with(
        model="tts-1", voice="alloy", input=MESSAGE, response_format="flac"
    )


@pytest.mark.usefixtures("tts_config_entry")
@pytest.mark.parametrize(
    ("side_effect", "available"),
    [
        pytest.param(
            APIConnectionError(request=httpx2.Request("POST", TEST_URL)),
            False,
            id="connection",
        ),
        pytest.param(OpenAIError("unknown voice"), True, id="provider"),
    ],
)
async def test_tts_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    calls: list[ServiceCall],
    side_effect: Exception,
    available: bool,
) -> None:
    """Test only connection errors mark the TTS entity unavailable."""
    mock_openai_client.audio.speech.create = AsyncMock(side_effect=side_effect)

    assert (
        await _speak(hass, hass_client, calls, {}) == HTTPStatus.INTERNAL_SERVER_ERROR
    )
    assert (hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE) is available


async def test_tts_auth_error_starts_reauth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_openai_client: AsyncMock,
    tts_config_entry: MockConfigEntry,
    calls: list[ServiceCall],
) -> None:
    """Test a rejected API key starts reauthentication."""
    auth_error = AuthenticationError(
        message="invalid api key",
        response=httpx2.Response(401, request=httpx2.Request("POST", TEST_URL)),
        body=None,
    )
    mock_openai_client.audio.speech.create = AsyncMock(side_effect=auth_error)
    mock_openai_client.with_options.return_value.models.list.side_effect = auth_error

    assert (
        await _speak(hass, hass_client, calls, {}) == HTTPStatus.INTERNAL_SERVER_ERROR
    )
    await hass.async_block_till_done()

    assert [
        flow["context"]["source"]
        for flow in tts_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    ] == [SOURCE_REAUTH]
