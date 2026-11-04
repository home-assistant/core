"""Tests for the Fish Audio TTS entity."""

import asyncio
from collections.abc import AsyncGenerator
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fishaudio import AuthenticationError, RateLimitError
from fishaudio.exceptions import ServerError
from httpx_ws import WebSocketUpgradeError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import tts
from homeassistant.components.fish_audio.const import (
    CONF_BACKEND,
    CONF_LATENCY,
    CONF_SPEED,
    CONF_VOICE_ID,
    DEFAULT_SPEED,
    DOMAIN,
)
from homeassistant.components.fish_audio.error import UnexpectedError
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.tts import TextToSpeechServiceArgument, TTSAudioRequest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigSubentryData
from homeassistant.const import CONF_API_KEY, TargetKey
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from tests.components.tts.common import retrieve_media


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


async def _failing_stream(error: Exception) -> AsyncGenerator[bytes]:
    if error is not None:
        raise error
    yield b""  # Keep this an async generator


async def test_tts_service_success(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test TTS service with successful audio generation."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get the TTS entity
    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    # Test the TTS audio generation
    extension, data = await entity.async_get_tts_audio(
        message="Hello world",
        language="en",
        options={},
    )

    # Verify the result
    assert extension == "mp3"
    assert data == b"fake_audio_data"

    # Verify the client was called
    mock_fishaudio_client.tts.convert.assert_called_once()


async def test_tts_stream_success(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test TTS stream with successful audio generation."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get the TTS entity
    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    # Test the TTS stream generation
    async def generate_message() -> AsyncGenerator[str]:
        yield "Hello, "
        yield "World!"

    message_gen = generate_message()

    request = TTSAudioRequest(language="en", options={}, message_gen=message_gen)

    response = await entity.async_stream_tts_audio(request)

    assert response.extension == "mp3"
    assert [chunk async for chunk in response.data_gen] == [
        b"first audio chunk",
        b"second audio chunk",
    ]

    assert mock_fishaudio_client.tts.stream_websocket.call_args.args[0] == message_gen
    mock_fishaudio_client.tts.convert.assert_not_called()


async def test_tts_rate_limited(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test TTS service with rate limit error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get the TTS entity
    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    # Make tts.convert() fail with rate limit error
    mock_fishaudio_client.tts.convert = AsyncMock(
        side_effect=RateLimitError(429, "Rate limited")
    )

    # Test that the error is raised
    with pytest.raises(HomeAssistantError, match="Rate limited"):
        await entity.async_get_tts_audio(
            message="Hello world",
            language="en",
            options={},
        )

    # Verify the client was called
    mock_fishaudio_client.tts.convert.assert_called_once()


async def test_tts_missing_voice_id(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test TTS service raises ServiceValidationError when voice_id is missing."""
    # Create a config entry with no voice_id
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"api_key": "test-key"},
        unique_id="test_user",
        subentries_data=[
            ConfigSubentryData(
                data={CONF_BACKEND: "s1"},  # Missing CONF_VOICE_ID
                subentry_type="tts",
                title="Test Voice",
                subentry_id="test-sub-id",
                unique_id="test-voice",
            )
        ],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Get the TTS entity
    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    # Test that the error is raised
    with pytest.raises(ServiceValidationError, match="Voice ID not configured"):
        await entity.async_get_tts_audio(
            message="Hello world",
            language="en",
            options={},
        )


async def test_tts_supported_languages(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test TTS entity supported languages."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get the TTS entity
    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    # Verify supported languages
    assert entity.supported_languages == [
        "Any",
        "en",
        "zh",
        "de",
        "ja",
        "ar",
        "fr",
        "es",
        "ko",
    ]


@pytest.mark.parametrize(
    ("options", "expected_speed"),
    [
        pytest.param({}, DEFAULT_SPEED, id="default"),
        pytest.param({CONF_SPEED: 1.5}, 1.5, id="per_call_faster"),
        pytest.param({CONF_SPEED: 0.75}, 0.75, id="per_call_slower"),
    ],
)
async def test_tts_speed_option(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    options: dict[str, float],
    expected_speed: float,
) -> None:
    """Test the speech speed per-call option is forwarded to the client."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    await entity.async_get_tts_audio(
        message="Hello world",
        language="en",
        options=options,
    )

    assert mock_fishaudio_client.tts.convert.call_args.kwargs["speed"] == expected_speed


async def test_tts_speed_from_subentry(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test the configured per-voice speed is used without a per-call option.

    This is the Assist pipeline path, which does not pass per-call options.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "test-api-key"},
        unique_id="test_user",
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_VOICE_ID: "voice-123",
                    CONF_BACKEND: "s1",
                    CONF_LATENCY: "balanced",
                    CONF_SPEED: 1.25,
                },
                subentry_type="tts",
                title="Test Voice",
                subentry_id="test-subentry-id",
                unique_id="voice-123-s1",
            )
        ],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    # The configured speed is exposed as a default option so it is part of the cache key.
    assert entity.default_options == {CONF_SPEED: 1.25}

    await entity.async_get_tts_audio(
        message="Hello world",
        language="en",
        options={},
    )

    assert mock_fishaudio_client.tts.convert.call_args.kwargs["speed"] == 1.25


@pytest.mark.parametrize("speed", [0.1, 5.0])
async def test_tts_speed_out_of_range(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    speed: float,
) -> None:
    """Test an out-of-range per-call speed raises a validation error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None

    with pytest.raises(ServiceValidationError):
        await entity.async_get_tts_audio(
            message="Hello world",
            language="en",
            options={CONF_SPEED: speed},
        )

    mock_fishaudio_client.tts.convert.assert_not_called()


# Service-level integration tests


async def test_tts_service_speak(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    calls: list[ServiceCall],
) -> None:
    """Test TTS speak service call."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.test_voice_test_voice",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "Hello world",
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


async def test_tts_service_speak_with_language(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    calls: list[ServiceCall],
) -> None:
    """Test TTS speak service call with language parameter."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.test_voice_test_voice",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "Hola mundo",
            TextToSpeechServiceArgument.LANGUAGE: "es",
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


async def test_tts_service_speak_server_error(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    calls: list[ServiceCall],
) -> None:
    """Test TTS speak service call with server error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get the client from runtime_data and make it fail with ServerError
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    mock_fishaudio_client.tts.stream_websocket.side_effect = lambda *_args, **_kwargs: (
        _failing_stream(ServerError(500, "Internal server error"))
    )

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.test_voice_test_voice",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "Test server error",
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
        == HTTPStatus.INTERNAL_SERVER_ERROR
    )


async def test_tts_service_speak_rate_limit_error(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    calls: list[ServiceCall],
) -> None:
    """Test TTS speak service call with rate limit error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Get the client from runtime_data and make it fail with RateLimitError
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    mock_fishaudio_client.tts.stream_websocket.side_effect = lambda *_args, **_kwargs: (
        _failing_stream(RateLimitError(429, "Rate limit exceeded"))
    )

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.test_voice_test_voice",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "Test rate limit error",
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
        == HTTPStatus.INTERNAL_SERVER_ERROR
    )


@pytest.fixture
async def tts_entity(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> tts.TextToSpeechEntity:
    """Set up the integration and return the first TTS entity."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entity = hass.data[tts.DOMAIN].get_entity("tts.test_voice_test_voice")
    assert entity is not None
    return entity


async def _abandon_stream(entity: tts.TextToSpeechEntity) -> tts.TTSAudioResponse:
    """Read the first audio chunk, then stop reading the stream."""

    async def message() -> AsyncGenerator[str]:
        yield "Hello"

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(language="en", options={}, message_gen=message())
    )
    assert await anext(response.data_gen) == b"chunk"
    return response


async def test_tts_stream_closed_when_abandoned(
    tts_entity: tts.TextToSpeechEntity,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test the SDK stream is closed in the reading task when reading stops."""
    closed_in: list[asyncio.Task | None] = []

    async def stream(*_args: Any, **_kwargs: Any) -> AsyncGenerator[bytes]:
        try:
            yield b"chunk"
            yield b"chunk"
        finally:
            closed_in.append(asyncio.current_task())

    mock_fishaudio_client.tts.stream_websocket.side_effect = stream

    response = await _abandon_stream(tts_entity)
    await response.data_gen.aclose()

    assert closed_in == [asyncio.current_task()]


async def test_tts_stream_close_ignores_httpx_ws_echo(
    tts_entity: tts.TextToSpeechEntity,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test the GeneratorExit group httpx-ws raises on close is not propagated."""

    async def stream(*_args: Any, **_kwargs: Any) -> AsyncGenerator[bytes]:
        try:
            yield b"chunk"
        except GeneratorExit as err:
            raise BaseExceptionGroup("unhandled errors in a TaskGroup", [err]) from None

    mock_fishaudio_client.tts.stream_websocket.side_effect = stream

    response = await _abandon_stream(tts_entity)
    await response.data_gen.aclose()


async def test_tts_stream_close_raises_other_errors(
    tts_entity: tts.TextToSpeechEntity,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test an error raised while closing the SDK stream is not swallowed."""

    async def stream(*_args: Any, **_kwargs: Any) -> AsyncGenerator[bytes]:
        try:
            yield b"chunk"
        except GeneratorExit as err:
            raise BaseExceptionGroup(
                "unhandled errors in a TaskGroup", [err, OSError("socket broke")]
            ) from None

    mock_fishaudio_client.tts.stream_websocket.side_effect = stream

    response = await _abandon_stream(tts_entity)
    with pytest.raises(ExceptionGroup) as exc_info:
        await response.data_gen.aclose()
    assert [type(err) for err in exc_info.value.exceptions] == [OSError]


async def _stream_refused(entity: tts.TextToSpeechEntity) -> None:
    """Read a stream whose WebSocket upgrade is refused."""

    async def message() -> AsyncGenerator[str]:
        yield "Hello"

    response = await entity.async_stream_tts_audio(
        TTSAudioRequest(language="en", options={}, message_gen=message())
    )
    [chunk async for chunk in response.data_gen]


@pytest.mark.parametrize(
    ("status", "message", "reauth_flows"),
    [
        pytest.param(401, "Invalid Fish Audio API key", 1, id="invalid-key"),
        pytest.param(402, "insufficient credits", 0, id="no-credits"),
        pytest.param(403, "not allowed to use this voice", 0, id="forbidden"),
        pytest.param(429, "Rate limited by Fish Audio", 0, id="rate-limited"),
        pytest.param(500, r"refused the connection \(HTTP 500\)", 0, id="other"),
    ],
)
async def test_tts_stream_upgrade_refused(
    hass: HomeAssistant,
    tts_entity: tts.TextToSpeechEntity,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    status: int,
    message: str,
    reauth_flows: int,
) -> None:
    """Test a refused WebSocket upgrade gives a clear error, and reauth on 401."""
    error = WebSocketUpgradeError(SimpleNamespace(status_code=status))
    mock_fishaudio_client.tts.stream_websocket.side_effect = lambda *_args, **_kwargs: (
        _failing_stream(error)
    )

    with pytest.raises(HomeAssistantError, match=message) as exc_info:
        await _stream_refused(tts_entity)
    assert not isinstance(exc_info.value, UnexpectedError)
    await hass.async_block_till_done()

    flows = mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    assert len(list(flows)) == reauth_flows


async def test_tts_rest_invalid_key_starts_reauth(
    hass: HomeAssistant,
    tts_entity: tts.TextToSpeechEntity,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a rejected API key over REST starts reauthentication."""
    mock_fishaudio_client.tts.convert.side_effect = AuthenticationError(
        401, "Invalid API key"
    )

    with pytest.raises(HomeAssistantError, match="Invalid Fish Audio API key"):
        await tts_entity.async_get_tts_audio(message="Hello", language="en", options={})
    await hass.async_block_till_done()

    flows = mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    assert len(list(flows)) == 1


async def test_tts_stream_unknown_error(
    tts_entity: tts.TextToSpeechEntity,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test an error without an HTTP status is reported as unexpected."""
    mock_fishaudio_client.tts.stream_websocket.side_effect = lambda *_args, **_kwargs: (
        _failing_stream(RuntimeError("boom"))
    )

    with pytest.raises(UnexpectedError):
        await _stream_refused(tts_entity)
