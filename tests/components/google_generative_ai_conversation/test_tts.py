"""Tests for the Google Generative AI Conversation TTS entity."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch
import wave

from google.genai import types
from google.genai.errors import APIError
from google.genai.voices import Voice, VoiceListResponse
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components import tts
from homeassistant.components.google_generative_ai_conversation.const import (
    CONF_CHAT_MODEL,
    DOMAIN,
    RECOMMENDED_TEMPERATURE,
)
from homeassistant.components.google_generative_ai_conversation.tts import (
    GoogleGenerativeAITextToSpeechOption,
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
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_API_KEY, TargetKey
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from tests.components.tts.common import retrieve_media

API_ERROR_500 = APIError("test", response_json={})
TEST_CHAT_MODEL = "models/some-tts-model"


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


@pytest.fixture
def mock_genai_client() -> Generator[AsyncMock]:
    """Mock genai_client."""
    response = _stream_chunk(b"raw-audio-bytes", "audio/L16;rate=24000")
    client = Mock()
    client.aio.models.get = AsyncMock()
    client.aio.models.generate_content = AsyncMock(return_value=response)

    client.aio.models.generate_content_stream = AsyncMock(
        side_effect=lambda **kwargs: _stream(response)
    )
    client.voices.list = Mock(return_value=VoiceListResponse(voices=[]))
    with patch(
        "homeassistant.components.google_generative_ai_conversation.Client",
        return_value=client,
    ) as mock_client:
        yield mock_client


@pytest.fixture(name="setup")
async def setup_fixture(
    hass: HomeAssistant,
    config: dict[str, Any],
    mock_genai_client: AsyncMock,
    request: pytest.FixtureRequest,
) -> None:
    """Set up the test environment.

    The chat model defaults to TEST_CHAT_MODEL; override it by indirectly
    parametrizing this fixture.
    """
    model = getattr(request, "param", TEST_CHAT_MODEL)
    config_entry = MockConfigEntry(domain=DOMAIN, data=config, version=2)
    config_entry.add_to_hass(hass)

    sub_entry = ConfigSubentry(
        data={
            tts.CONF_LANG: "en-US",
            CONF_CHAT_MODEL: model,
        },
        subentry_type="tts",
        title="Google AI TTS",
        subentry_id="test_subentry_tts_id",
        unique_id=None,
    )

    config_entry.runtime_data = mock_genai_client

    hass.config_entries.async_add_subentry(config_entry, sub_entry)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture(name="config")
def config_fixture() -> dict[str, Any]:
    """Return config."""
    return {
        CONF_API_KEY: "bla",
    }


@pytest.mark.parametrize(
    "service_data",
    [
        {
            TargetKey.ENTITY_ID: "tts.google_ai_tts",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
            TextToSpeechServiceArgument.OPTIONS: {},
        },
        {
            TargetKey.ENTITY_ID: "tts.google_ai_tts",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
            TextToSpeechServiceArgument.OPTIONS: {
                TextToSpeechCommonOption.VOICE: "voice2"
            },
        },
    ],
)
@pytest.mark.usefixtures("setup")
async def test_tts_service_speak(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_genai_client: AsyncMock,
    calls: list[ServiceCall],
    service_data: dict[str, Any],
) -> None:
    """Test tts service."""

    generate = mock_genai_client.return_value.aio.models.generate_content_stream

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
        TextToSpeechCommonOption.VOICE, "zephyr"
    )

    generate.assert_awaited_once_with(
        model=TEST_CHAT_MODEL,
        contents="There is a person at the front door.",
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_id)
                )
            ),
            temperature=RECOMMENDED_TEMPERATURE,
        ),
    )


def _library_voice(voice_id: str, language_code: str) -> Voice:
    """Build a voice returned by the voices API."""
    return Voice(
        id=voice_id,
        display_name=voice_id.title(),
        gender="female",
        language_code=language_code,
        type="prebuilt",
    )


async def _reload_entry(hass: HomeAssistant) -> None:
    """Reload the config entry so the entity loads the voice library again."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("setup", ["models/gemini-3.8-flash-tts"], indirect=True)
@pytest.mark.usefixtures("setup")
async def test_tts_voice_library(
    hass: HomeAssistant,
    mock_genai_client: AsyncMock,
) -> None:
    """Test the voice library is loaded page by page and grouped by language."""
    voices_list = mock_genai_client.return_value.voices.list
    voices_list.reset_mock()
    voices_list.side_effect = [
        VoiceListResponse(
            voices=[
                _library_voice("zephyr", "en-US"),
                _library_voice("ko-kr-advisor-1", "ko-KR"),
            ],
            next_page_token="page-2",
        ),
        VoiceListResponse(
            voices=[
                _library_voice("fr-fr-narrator-1", "fr-FR"),
                Voice(id="fr-fr-bare", language_code="fr-FR", type="prebuilt"),
                Voice(id="no-language", type="prebuilt"),
            ]
        ),
    ]
    await _reload_entry(hass)
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")

    assert [call.kwargs["page_token"] for call in voices_list.call_args_list] == [
        None,
        "page-2",
    ]
    assert all(
        call.kwargs["type_"] == ["prebuilt"] for call in voices_list.call_args_list
    )
    default_voices = entity.async_get_supported_voices("de-DE")
    assert len(default_voices) == 30
    assert entity.async_get_supported_voices("en-US") == default_voices
    assert entity.async_get_supported_voices("ko-KR") == [
        *default_voices,
        tts.Voice("ko-kr-advisor-1", "Ko-Kr-Advisor-1 (female)"),
    ]
    assert entity.async_get_supported_voices("fr-FR")[30:] == [
        tts.Voice("fr-fr-narrator-1", "Fr-Fr-Narrator-1 (female)"),
        tts.Voice("fr-fr-bare", "fr-fr-bare"),
    ]


@pytest.mark.parametrize("setup", ["models/gemini-3.8-flash-tts"], indirect=True)
@pytest.mark.usefixtures("setup")
async def test_tts_voice_library_error(
    hass: HomeAssistant,
    mock_genai_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the prebuilt voices are kept when the voice library cannot be loaded."""
    mock_genai_client.return_value.voices.list.side_effect = RuntimeError("boom")
    await _reload_entry(hass)
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")

    assert "Could not load the Google AI voice library: boom" in caplog.text
    assert len(entity.async_get_supported_voices("ko-KR")) == 30


@pytest.mark.parametrize("setup", ["models/gemini-3.8-flash-tts"], indirect=True)
@pytest.mark.usefixtures("setup")
async def test_tts_voice_library_page_limit(
    hass: HomeAssistant,
    mock_genai_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the voice library stops paging when the API never ends the listing."""
    voices_list = mock_genai_client.return_value.voices.list
    voices_list.reset_mock()
    voices_list.side_effect = None
    voices_list.return_value = VoiceListResponse(
        voices=[_library_voice("fr-fr-narrator-1", "fr-FR")],
        next_page_token="again",
    )
    await _reload_entry(hass)

    assert voices_list.call_count == 10
    assert "Stopped loading the Google AI voice library after 10 pages" in caplog.text


@pytest.mark.parametrize(
    "setup", ["gemini-3.1-flash-tts-preview", TEST_CHAT_MODEL], indirect=True
)
@pytest.mark.usefixtures("setup")
async def test_tts_voice_library_not_loaded_for_older_model(
    hass: HomeAssistant,
    mock_genai_client: AsyncMock,
) -> None:
    """Test models without voice library support do not query the voices API."""
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_genai_client.return_value.voices.list.assert_not_called()


@pytest.mark.usefixtures("setup")
async def test_tts_service_speak_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_genai_client: AsyncMock,
    calls: list[ServiceCall],
) -> None:
    """Test service call with HTTP response 500."""
    service_data = {
        TargetKey.ENTITY_ID: "tts.google_ai_tts",
        TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
        TextToSpeechServiceArgument.MESSAGE: "There is a person at the front door.",
        TextToSpeechServiceArgument.OPTIONS: {TextToSpeechCommonOption.VOICE: "voice1"},
    }
    generate = mock_genai_client.return_value.aio.models.generate_content_stream
    generate.side_effect = API_ERROR_500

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

    voice_id = service_data[TextToSpeechServiceArgument.OPTIONS].get(
        TextToSpeechCommonOption.VOICE
    )

    generate.assert_awaited_once_with(
        model=TEST_CHAT_MODEL,
        contents="There is a person at the front door.",
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_id)
                )
            ),
            temperature=RECOMMENDED_TEMPERATURE,
        ),
    )


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_supported_languages(hass: HomeAssistant) -> None:
    """Test the supported languages are unique and cover regional variants."""
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    languages = entity.supported_languages

    assert len(languages) == len(set(languages))
    assert {"en-US", "en-GB", "es-419", "kk-KZ", "yue-HK", "zh-CN", "zh-TW"} <= set(
        languages
    )


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("model", "sampling"),
    [
        ("gemini-2.5-flash-preview-tts", True),
        ("gemini-3.1-flash-tts-preview", True),
        ("gemini-3.8-flash-tts", False),
        ("models/gemini-3.8-flash-lite-tts", False),
        ("gemini-4-flash-tts-preview", False),
    ],
)
async def test_tts_wire_parameters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_genai_transport: AsyncMock,
    model: str,
    sampling: bool,
) -> None:
    """TTS independently omits temperature, without adding thinking or changing voices."""
    subentry = mock_config_entry.subentries["ulid-tts"]
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data={**subentry.data, CONF_CHAT_MODEL: model}
    )
    await hass.async_block_till_done()
    mock_genai_transport.return_value = [
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "inlineData": {
                                    "data": "YXVkaW8=",
                                    "mimeType": "audio/L16;rate=24000",
                                }
                            }
                        ],
                    }
                }
            ]
        }
    ]
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    with patch(
        "homeassistant.components.google_generative_ai_conversation.tts.convert_to_wav",
        return_value=b"wav",
    ):
        assert await entity.async_get_tts_audio(
            "Hello", "en-US", {TextToSpeechCommonOption.VOICE: "zephyr"}
        ) == ("wav", b"wav")
    config = mock_genai_transport.call_args.kwargs["http_request"].data[
        "generationConfig"
    ]
    assert ("temperature" in config) is sampling
    assert not {"thinkingConfig", "topP", "topK"}.intersection(config)
    assert config["responseModalities"] == ["AUDIO"]
    assert (
        config["speechConfig"]["voice_config"]["prebuilt_voice_config"]["voice_name"]
        == "zephyr"
    )


def _audio_response(mime_type: str) -> dict[str, Any]:
    """Build a raw generateContent response with audio."""
    return {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {"inlineData": {"data": "YXVkaW8=", "mimeType": mime_type}}
                    ],
                }
            }
        ]
    }


@pytest.fixture
def wav_audio() -> bytes:
    """Create a complete WAV with known PCM samples."""
    output = BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(b"\x00\x00\x01\x00\xff\x7f\x00\x80")
    return output.getvalue()


@pytest.mark.usefixtures("setup")
@pytest.mark.parametrize(
    ("mime_type", "header_size"),
    [("audio/wav", 0), ("audio/L16;rate=24000", 44)],
)
async def test_tts_audio_formats(
    hass: HomeAssistant,
    wav_audio: bytes,
    mime_type: str,
    header_size: int,
) -> None:
    """Preserve complete WAV output and wrap legacy PCM exactly once."""
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    response = entity._genai_client.aio.models.generate_content.return_value
    response.candidates[0].content.parts[0].inline_data = types.Blob(
        data=wav_audio[header_size:], mime_type=mime_type
    )

    audio_format, audio_data = await entity.async_get_tts_audio(
        "Hello", "en-US", dict(entity.default_options)
    )

    assert audio_format == "wav"
    assert audio_data == wav_audio
    with wave.open(BytesIO(audio_data), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.getframerate() == 24000
        assert audio.getnframes() == 4
        assert audio.readframes(4) == b"\x00\x00\x01\x00\xff\x7f\x00\x80"


def _stream_chunk(data: bytes, mime_type: str) -> types.GenerateContentResponse:
    """Build a response carrying an audio payload."""
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    parts=[types.Part.from_bytes(data=data, mime_type=mime_type)]
                )
            )
        ]
    )


async def _stream(
    *chunks: types.GenerateContentResponse,
) -> AsyncGenerator[types.GenerateContentResponse]:
    """Yield the responses for one synthesis request."""
    for chunk in chunks:
        yield chunk


@pytest.mark.usefixtures("setup")
async def test_tts_audio_stream(
    hass: HomeAssistant, mock_genai_client: AsyncMock
) -> None:
    """Synthesize each sentence as it arrives instead of buffering the message."""
    generate = mock_genai_client.return_value.aio.models.generate_content_stream
    mime_type = "audio/l16; rate=24000; channels=1"
    parts = [
        types.Part(text="metadata"),
        types.Part.from_bytes(data=b"\xff\x7f", mime_type=mime_type),
        types.Part.from_bytes(data=b"\x00\x80", mime_type=mime_type),
    ]
    generate.side_effect = [
        _stream(
            _stream_chunk(b"\x00\x00", mime_type),
            _stream_chunk(b"", "audio/wav"),
            _stream_chunk(b"\x01\x00", mime_type),
        ),
        _stream(
            types.GenerateContentResponse(
                candidates=[types.Candidate(content=types.Content(parts=parts))]
            )
        ),
    ]
    rest_of_message = asyncio.Event()

    async def _message() -> AsyncGenerator[str]:
        yield "First sentence. "
        yield "Second"
        await rest_of_message.wait()
        yield " sentence."

    stream = tts.async_create_stream(
        hass,
        "tts.google_ai_tts",
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
    )
    stream.async_set_message_stream(_message())
    chunks = stream.async_stream_result()

    try:
        # The first sentence is spoken while the message is still open.
        async with asyncio.timeout(1):
            header = await anext(chunks)
            first_chunk = await anext(chunks)
        assert first_chunk == b"\x00\x00"
    finally:
        rest_of_message.set()

    audio = header + first_chunk + b"".join([chunk async for chunk in chunks])

    assert [call.kwargs["contents"] for call in generate.call_args_list] == [
        "First sentence.",
        "Second sentence.",
    ]
    assert header[4:8] == b"\xff\xff\xff\xff"
    assert header[40:44] == b"\xff\xff\xff\xff"
    with wave.open(BytesIO(audio), "rb") as wav_reader:
        assert wav_reader.getnchannels() == 1
        assert wav_reader.getsampwidth() == 2
        assert wav_reader.getframerate() == 24000
        assert wav_reader.readframes(4) == b"\x00\x00\x01\x00\xff\x7f\x00\x80"


@pytest.mark.usefixtures("setup")
@pytest.mark.parametrize("missing", [0, 1], ids=["first", "last"])
async def test_tts_audio_stream_missing_sentence(
    hass: HomeAssistant, mock_genai_client: AsyncMock, missing: int
) -> None:
    """Stop at the first sentence without audio."""
    generate = mock_genai_client.return_value.aio.models.generate_content_stream
    replies = [_stream(_stream_chunk(b"\x00\x00", "audio/L16;rate=24000"))]
    replies.insert(missing, _stream(types.GenerateContentResponse(candidates=[])))
    generate.side_effect = replies

    stream = tts.async_create_stream(
        hass,
        "tts.google_ai_tts",
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
    )
    stream.async_set_message("First sentence. Second sentence.")

    with pytest.raises(
        HomeAssistantError, match="No audio was returned for one sentence"
    ):
        _ = b"".join([chunk async for chunk in stream.async_stream_result()])
    assert generate.await_count == missing + 1


@pytest.mark.usefixtures("setup")
async def test_tts_audio_stream_without_message(hass: HomeAssistant) -> None:
    """Raise when the message has nothing to synthesize."""
    stream = tts.async_create_stream(
        hass,
        "tts.google_ai_tts",
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
    )
    stream.async_set_message("")

    with pytest.raises(
        HomeAssistantError, match="No content returned from TTS generation"
    ):
        _ = b"".join([chunk async for chunk in stream.async_stream_result()])


@pytest.mark.usefixtures("setup")
@pytest.mark.parametrize(
    ("chunks", "expected_error"),
    [
        pytest.param(
            [types.GenerateContentResponse(candidates=())],
            "No audio was returned for one sentence",
            id="no_candidates",
        ),
        pytest.param(
            [_stream_chunk(b"", "audio/L16;rate=24000")],
            "No audio was returned for one sentence",
            id="empty_payload",
        ),
        pytest.param(
            [_stream_chunk(b"RIFF", "audio/wav")],
            "Unsupported audio MIME type: audio/wav",
            id="wav_container",
        ),
        pytest.param(
            [_stream_chunk(b"\x00\x00", "audio/mpeg")],
            "Unsupported audio MIME type: audio/mpeg",
            id="unsupported_format",
        ),
        pytest.param(
            [_stream_chunk(b"\x00\x00", "audio/LPC")],
            "Unsupported audio MIME type: audio/LPC",
            id="compressed_audio",
        ),
        pytest.param(
            [_stream_chunk(b"\x00\x00", "audio/L16; rate=24000; channels=2")],
            "Unsupported audio MIME type: audio/L16; rate=24000; channels=2",
            id="stereo",
        ),
        pytest.param(
            [_stream_chunk(b"\x00\x00", "audio/L16;rate=0")],
            "Unsupported audio MIME type: audio/L16;rate=0",
            id="invalid_rate",
        ),
        pytest.param(
            [
                _stream_chunk(b"\x00\x00", "audio/L16;rate=24000"),
                _stream_chunk(b"\x01\x00", "audio/L16;rate=48000"),
            ],
            (
                "Audio format changed mid-stream: "
                "audio/L16;rate=24000 -> audio/L16;rate=48000"
            ),
            id="format_changed",
        ),
    ],
)
async def test_tts_audio_stream_errors(
    hass: HomeAssistant,
    mock_genai_client: AsyncMock,
    chunks: list[types.GenerateContentResponse],
    expected_error: str,
) -> None:
    """Raise when the stream has no usable audio."""
    generate = mock_genai_client.return_value.aio.models.generate_content_stream
    generate.side_effect = [_stream(*chunks)]

    stream = tts.async_create_stream(
        hass,
        "tts.google_ai_tts",
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
    )
    stream.async_set_message("Hello")

    with pytest.raises(HomeAssistantError, match=expected_error):
        _ = b"".join([chunk async for chunk in stream.async_stream_result()])


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("model", "expected_options"),
    [
        pytest.param(
            "gemini-3.8-flash-tts",
            [
                TextToSpeechCommonOption.VOICE,
                GoogleGenerativeAITextToSpeechOption.STYLE,
            ],
            id="flash_3_8",
        ),
        pytest.param(
            "models/gemini-3.8-flash-lite-tts",
            [
                TextToSpeechCommonOption.VOICE,
                GoogleGenerativeAITextToSpeechOption.STYLE,
            ],
            id="flash_lite_3_8",
        ),
        pytest.param(
            "gemini-3.1-flash-tts-preview",
            [TextToSpeechCommonOption.VOICE],
            id="flash_3_1_preview",
        ),
        pytest.param(
            "gemini-2.5-flash-preview-tts",
            [TextToSpeechCommonOption.VOICE],
            id="flash_2_5_preview",
        ),
    ],
)
async def test_tts_supported_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    model: str,
    expected_options: list[str],
) -> None:
    """Test the style option is only offered for models with speech metadata."""
    subentry = mock_config_entry.subentries["ulid-tts"]
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data={**subentry.data, CONF_CHAT_MODEL: model}
    )
    await hass.async_block_till_done()

    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    assert entity.supported_options == expected_options


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_style_wire_parameters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_genai_transport: AsyncMock,
) -> None:
    """Test the style is sent as speech metadata instead of being part of the text."""
    subentry = mock_config_entry.subentries["ulid-tts"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_CHAT_MODEL: "gemini-3.8-flash-tts"},
    )
    await hass.async_block_till_done()
    mock_genai_transport.return_value = [_audio_response("audio/wav")]
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")

    await entity.async_get_tts_audio(
        "Hello",
        "en-US",
        {
            TextToSpeechCommonOption.VOICE: "zephyr",
            GoogleGenerativeAITextToSpeechOption.STYLE: "cheerful",
        },
    )

    body = mock_genai_transport.call_args.kwargs["http_request"].data
    assert body["contents"][0]["parts"] == [
        {"text": "Hello", "speechMetadata": {"style": "cheerful"}}
    ]


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_style_not_supported_by_model(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the style option is rejected for models without speech metadata."""
    subentry = mock_config_entry.subentries["ulid-tts"]
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_CHAT_MODEL: "gemini-3.1-flash-tts-preview"},
    )
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError, match="style"):
        await hass.services.async_call(
            tts.DOMAIN,
            "speak",
            {
                TargetKey.ENTITY_ID: "tts.google_ai_tts",
                TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
                TextToSpeechServiceArgument.MESSAGE: "Hello",
                TextToSpeechServiceArgument.OPTIONS: {
                    GoogleGenerativeAITextToSpeechOption.STYLE: "cheerful"
                },
            },
            blocking=True,
        )


@pytest.mark.usefixtures("setup")
async def test_tts_unsupported_audio_format(hass: HomeAssistant) -> None:
    """Keep unsupported audio formats as visible failures."""
    entity = hass.data[tts.DOMAIN].get_entity("tts.google_ai_tts")
    response = entity._genai_client.aio.models.generate_content.return_value
    response.candidates[0].content.parts[0].inline_data = types.Blob(
        data=b"unsupported-audio", mime_type="audio/mpeg"
    )

    with pytest.raises(
        HomeAssistantError, match="Unsupported audio MIME type: audio/mpeg"
    ):
        await entity.async_get_tts_audio("Hello", "en-US", dict(entity.default_options))


@pytest.mark.usefixtures("mock_init_component")
async def test_tts_default_model(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    calls: list[ServiceCall],
    mock_genai_transport: AsyncMock,
) -> None:
    """Test the recommended model is used when the subentry sets none."""
    mock_genai_transport.return_value = [_audio_response("audio/L16;rate=24000")]

    await hass.services.async_call(
        tts.DOMAIN,
        "speak",
        {
            TargetKey.ENTITY_ID: "tts.google_ai_tts",
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: "Hello",
        },
        blocking=True,
    )
    assert (
        await retrieve_media(
            hass,
            hass_client,
            calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID],
        )
        == HTTPStatus.OK
    )

    mock_genai_transport.assert_awaited_once()
    request = mock_genai_transport.call_args.kwargs["http_request"]
    assert "models/gemini-3.8-flash-tts:streamGenerateContent" in request.url


async def test_tts_list_voices(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_genai_voices: Mock,
) -> None:
    """Test the voices of the voice library are offered for their language."""
    mock_genai_voices.return_value = VoiceListResponse(
        voices=[_library_voice("es-es-narrator-1", "es-ES")]
    )
    with patch("google.genai.models.AsyncModels.get"):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "tts/engine/voices",
            "engine_id": "tts.google_ai_tts",
            "language": "es-ES",
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert {
        "voice_id": "es-es-narrator-1",
        "name": "Es-Es-Narrator-1 (female)",
    } in msg["result"]["voices"]
