"""Test TTS platform of OpenAI Conversation integration."""

import asyncio
import base64
from collections.abc import AsyncGenerator, Generator
import io
from unittest.mock import AsyncMock, MagicMock, patch
import wave

from openai.types.realtime import (
    RealtimeError,
    RealtimeErrorEvent,
    RealtimeResponse,
    RealtimeServerEvent,
    ResponseAudioDeltaEvent,
    ResponseDoneEvent,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from homeassistant.components import tts
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.openai_conversation.const import (
    CONF_CHAT_MODEL,
    CONF_TTS_SPEED,
)
from homeassistant.components.tts import (
    TextToSpeechCommonOption,
    TextToSpeechServiceArgument,
)
from homeassistant.const import CONF_PROMPT, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

pytestmark = pytest.mark.usefixtures("mock_tts_cache_dir", "mock_init_component")

TTS_ENTITY_ID = "tts.openai_tts"
MESSAGE = "Is someone at the front door?"
PCM_CHUNK = b"\x00\x01\x02\x03"
RESPONSE_DONE = ResponseDoneEvent(
    type="response.done",
    event_id="event_done",
    response=RealtimeResponse(status="completed"),
)


@pytest.fixture
def realtime_connection(mock_realtime_connect: MagicMock) -> AsyncMock:
    """Return a Realtime connection that synthesizes one audio chunk per response."""
    connection = mock_realtime_connect.return_value.__aenter__.return_value
    connection.__aiter__.return_value = [
        ResponseAudioDeltaEvent(
            type="response.output_audio.delta",
            event_id="event_audio",
            item_id="item",
            response_id="response",
            output_index=0,
            content_index=0,
            delta=base64.b64encode(PCM_CHUNK).decode(),
        ),
        RESPONSE_DONE,
    ]
    return connection


@pytest.fixture
def mock_ffmpeg() -> Generator[AsyncMock]:
    """Return a subprocess that consumes PCM and produces encoded audio."""
    process = MagicMock()
    process.stdin.drain = AsyncMock()
    process.stdout.read = AsyncMock(side_effect=[b"encoded audio", b""])
    process.wait = AsyncMock(return_value=0)
    with patch("asyncio.create_subprocess_exec", return_value=process) as ffmpeg:
        yield ffmpeg


async def test_tts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_realtime_connect: MagicMock,
    realtime_connection: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test speaking a message through a media player."""
    entity_entry = entity_registry.async_get(TTS_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.config_entry_id == mock_config_entry.entry_id
    assert entity_entry.config_subentry_id is not None
    assert (
        mock_config_entry.subentries[entity_entry.config_subentry_id].subentry_type
        == "tts"
    )

    calls = async_mock_service(hass, MP_DOMAIN, MediaPlayerService.PLAY_MEDIA)
    await hass.services.async_call(
        tts.DOMAIN,
        tts.TextToSpeechService.SPEAK,
        {
            TargetKey.ENTITY_ID: TTS_ENTITY_ID,
            TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID: "media_player.something",
            TextToSpeechServiceArgument.MESSAGE: MESSAGE,
            TextToSpeechServiceArgument.CACHE: False,
            TextToSpeechServiceArgument.OPTIONS: {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"
            },
        },
        blocking=True,
    )

    assert len(calls) == 1
    extension, data = await tts.async_get_media_source_audio(
        hass, calls[0].data[MediaPlayerServiceArgument.MEDIA_CONTENT_ID]
    )
    assert extension == "wav"
    assert len(hass.data[tts.DATA_TTS_MANAGER].mem_cache) == 1
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.readframes(2) == PCM_CHUNK

    mock_realtime_connect.assert_called_once()
    assert mock_realtime_connect.call_args.kwargs["model"] == "gpt-realtime-2.1-mini"
    session = realtime_connection.session.update.call_args.kwargs["session"]
    assert session["output_modalities"] == ["audio"]
    assert session["audio"]["output"] == {
        "voice": "marin",
        "speed": 1.0,
        "format": {"type": "audio/pcm", "rate": 24000},
    }
    assert "verbatim" in session["instructions"].lower()
    realtime_connection.response.create.assert_awaited_once_with(
        response={
            "conversation": "none",
            "input": [
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": MESSAGE}],
                }
            ],
        }
    )
    mock_realtime_connect.return_value.__aexit__.assert_awaited_once()


@pytest.mark.usefixtures("realtime_connection")
@pytest.mark.parametrize(
    "new_options",
    [
        pytest.param({CONF_CHAT_MODEL: "gpt-realtime-2.1"}, id="model"),
        pytest.param({CONF_PROMPT: "Use a happy tone."}, id="prompt"),
        pytest.param({CONF_TTS_SPEED: 1.25}, id="speed"),
    ],
)
async def test_cached_speech_after_reconfiguration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_realtime_connect: MagicMock,
    new_options: dict[str, str | float],
) -> None:
    """Test that each combination of speech settings has its own cached audio."""
    subentry = next(
        entry
        for entry in mock_config_entry.subentries.values()
        if entry.subentry_type == "tts"
    )
    media_source_id = tts.generate_media_source_id(
        hass,
        MESSAGE,
        TTS_ENTITY_ID,
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"},
        cache=False,
    )

    async def reconfigure(options: dict[str, str | float]) -> None:
        flow = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )
        result = await hass.config_entries.subentries.async_configure(
            flow["flow_id"], options
        )
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()

    await tts.async_get_media_source_audio(hass, media_source_id)
    await tts.async_get_media_source_audio(hass, media_source_id)
    mock_realtime_connect.assert_called_once()

    await reconfigure(new_options)
    await tts.async_get_media_source_audio(hass, media_source_id)
    assert [call.kwargs["model"] for call in mock_realtime_connect.call_args_list] == [
        "gpt-realtime-2.1-mini",
        new_options.get(CONF_CHAT_MODEL, "gpt-realtime-2.1-mini"),
    ]

    await reconfigure({CONF_PROMPT: "", CONF_TTS_SPEED: 1.0})
    await tts.async_get_media_source_audio(hass, media_source_id)
    assert mock_realtime_connect.call_count == 2


@pytest.mark.parametrize(
    "mock_tts_subentry_data",
    [
        pytest.param(
            {
                CONF_CHAT_MODEL: "gpt-realtime-2.1",
                CONF_PROMPT: "Use a happy tone.",
                CONF_TTS_SPEED: 1.25,
            },
            id="custom_settings",
        )
    ],
    indirect=True,
)
async def test_stream_before_message_complete(
    hass: HomeAssistant,
    mock_realtime_connect: MagicMock,
    realtime_connection: AsyncMock,
) -> None:
    """Test that speech can start while the rest of the text is still arriving."""
    waiting_for_text = asyncio.Event()
    start_message = asyncio.Event()
    continue_message = asyncio.Event()

    async def message_gen() -> AsyncGenerator[str]:
        waiting_for_text.set()
        await start_message.wait()
        yield "Hello wor"
        yield "ld. Is"
        await continue_message.wait()
        yield " it raining?"

    stream = tts.async_create_stream(
        hass,
        TTS_ENTITY_ID,
        options={
            TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
            TextToSpeechCommonOption.VOICE: "cedar",
        },
    )
    assert stream.supports_streaming_input
    stream.async_set_message_stream(message_gen())
    audio = stream.async_stream_result()

    try:
        async with asyncio.timeout(5):
            await waiting_for_text.wait()
            mock_realtime_connect.assert_not_called()
            start_message.set()
            assert len(await anext(audio)) == 44  # WAV header
            assert await anext(audio) == PCM_CHUNK
    finally:
        start_message.set()
        continue_message.set()
    assert [chunk async for chunk in audio] == [PCM_CHUNK]

    mock_realtime_connect.assert_called_once()
    assert mock_realtime_connect.call_args.kwargs["model"] == "gpt-realtime-2.1"
    session = realtime_connection.session.update.call_args.kwargs["session"]
    assert "Use a happy tone." in session["instructions"]
    assert session["audio"]["output"]["speed"] == 1.25
    assert session["audio"]["output"]["voice"] == "cedar"
    assert [
        call.kwargs["response"]["input"][0]["content"][0]["text"]
        for call in realtime_connection.response.create.await_args_list
    ] == ["Hello world.", "Is it raining?"]


@pytest.mark.usefixtures("realtime_connection", "tts_mutagen_mock")
@pytest.mark.parametrize(
    ("options", "extension", "output_args", "max_cache_entries"),
    [
        pytest.param({}, "mp3", "mp3", 1, id="default"),
        pytest.param(
            {TextToSpeechCommonOption.PREFERRED_FORMAT: "flac"},
            "flac",
            "flac",
            1,
            id="flac",
        ),
        pytest.param(
            {TextToSpeechCommonOption.PREFERRED_FORMAT: "ogg"},
            "ogg",
            "opus",
            2,
            id="ogg",
        ),
        pytest.param(
            {TextToSpeechCommonOption.PREFERRED_FORMAT: "oga"},
            "oga",
            "opus",
            2,
            id="oga",
        ),
        pytest.param(
            {TextToSpeechCommonOption.PREFERRED_FORMAT: "aac"},
            "aac",
            "adts",
            2,
            id="aac",
        ),
        pytest.param(
            {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "raw",
                TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 3,
            },
            "raw",
            "s24le",
            2,
            id="24bit_raw",
        ),
        pytest.param(
            {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "pcm",
                TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 1,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 2,
            },
            "pcm",
            "u8 -ac 2",
            2,
            id="8bit_stereo_pcm",
        ),
        pytest.param(
            {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
                TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 2,
            },
            "wav",
            "wav -ar 16000 -ac 2",
            2,
            id="resampled_wav",
        ),
        pytest.param(
            {
                TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
                TextToSpeechCommonOption.PREFERRED_BITRATE: 64,
            },
            "mp3",
            "mp3 -ar 16000 -b:a 64k",
            1,
            id="resampled_mp3",
        ),
    ],
)
async def test_audio_conversion(
    hass: HomeAssistant,
    mock_ffmpeg: AsyncMock,
    options: dict[str, str | int],
    extension: str,
    output_args: str,
    max_cache_entries: int,
) -> None:
    """Test that TTS encodes the requested format and sample settings in one pass."""
    stream = tts.async_create_stream(hass, TTS_ENTITY_ID, options=options)
    stream.async_set_message(MESSAGE)
    assert (
        b"".join([chunk async for chunk in stream.async_stream_result()])
        == b"encoded audio"
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert stream.extension == extension
    assert len(hass.data[tts.DATA_TTS_MANAGER].mem_cache) <= max_cache_entries
    mock_ffmpeg.return_value.stdin.write.assert_called_once_with(PCM_CHUNK)
    mock_ffmpeg.assert_awaited_once()
    command = " ".join(mock_ffmpeg.call_args.args)
    assert f"-i pipe:0 -f {output_args} " in command


@pytest.mark.usefixtures("realtime_connection")
@pytest.mark.parametrize(
    ("sample_bytes", "muxer"),
    [
        pytest.param(1, "u8", id="8bit"),
        pytest.param(3, "s24le", id="24bit"),
        pytest.param(4, "s32le", id="32bit"),
    ],
)
async def test_wav_sample_width(
    hass: HomeAssistant, mock_ffmpeg: AsyncMock, sample_bytes: int, muxer: str
) -> None:
    """Test that the WAV header and converted PCM use the requested sample format."""
    converted_frame = bytes(range(sample_bytes * 2))
    mock_ffmpeg.return_value.stdout.read.side_effect = [converted_frame, b""]
    stream = tts.async_create_stream(
        hass,
        TTS_ENTITY_ID,
        options={
            TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
            TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: sample_bytes,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 2,
        },
    )
    stream.async_set_message(MESSAGE)
    data = b"".join([chunk async for chunk in stream.async_stream_result()])

    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getsampwidth() == sample_bytes
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 2
        assert wav.readframes(1) == converted_frame
    mock_ffmpeg.assert_awaited_once()
    assert f"-i pipe:0 -f {muxer} -ar 16000 -ac 2" in " ".join(
        mock_ffmpeg.call_args.args
    )
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("realtime_connection")
@pytest.mark.parametrize("extension", ["raw", "pcm"])
async def test_raw_audio(hass: HomeAssistant, extension: str) -> None:
    """Test that raw speech requests receive the original PCM samples."""
    stream = tts.async_create_stream(
        hass,
        TTS_ENTITY_ID,
        options={TextToSpeechCommonOption.PREFERRED_FORMAT: extension},
    )
    stream.async_set_message(MESSAGE)
    assert (
        b"".join([chunk async for chunk in stream.async_stream_result()]) == PCM_CHUNK
    )
    assert stream.extension == extension
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(hass.data[tts.DATA_TTS_MANAGER].mem_cache) == 1


@pytest.mark.parametrize(
    "message",
    [pytest.param("", id="empty"), pytest.param(" ", id="whitespace")],
)
async def test_empty_message(
    hass: HomeAssistant, mock_realtime_connect: MagicMock, message: str
) -> None:
    """Test that no WebSocket is opened when there is no text to speak."""
    stream = tts.async_create_stream(hass, TTS_ENTITY_ID)
    stream.async_set_message(message)
    with pytest.raises(HomeAssistantError, match="OpenAI returned no speech audio"):
        await anext(stream.async_stream_result())
    mock_realtime_connect.assert_not_called()


@pytest.mark.usefixtures("realtime_connection")
async def test_get_tts_audio(hass: HomeAssistant) -> None:
    """Test that the buffered entity API returns raw samples as PCM."""
    entity = tts.get_engine_instance(hass, TTS_ENTITY_ID)
    assert isinstance(entity, tts.TextToSpeechEntity)
    assert await entity.async_get_tts_audio(
        MESSAGE,
        "en-US",
        {TextToSpeechCommonOption.PREFERRED_FORMAT: "raw"},
    ) == ("pcm", PCM_CHUNK)


@pytest.mark.usefixtures("realtime_connection")
async def test_buffered_encoded_audio(
    hass: HomeAssistant, mock_ffmpeg: AsyncMock
) -> None:
    """Test that the buffered entity API returns the requested encoded file."""
    entity = tts.get_engine_instance(hass, TTS_ENTITY_ID)
    assert isinstance(entity, tts.TextToSpeechEntity)
    assert await entity.async_get_tts_audio(
        MESSAGE, "en-US", {TextToSpeechCommonOption.PREFERRED_FORMAT: "flac"}
    ) == ("flac", b"encoded audio")
    mock_ffmpeg.assert_awaited_once()
    assert "-i pipe:0 -f flac " in " ".join(mock_ffmpeg.call_args.args)


@pytest.mark.parametrize(
    "events",
    [
        pytest.param(
            [
                RealtimeErrorEvent(
                    type="error",
                    event_id="event_error",
                    error=RealtimeError(
                        type="server_error", message="Rate limit exceeded"
                    ),
                )
            ],
            id="server_error",
        ),
        pytest.param(
            [
                ResponseDoneEvent(
                    type="response.done",
                    event_id="event_done",
                    response=RealtimeResponse(status="incomplete"),
                )
            ],
            id="incomplete_response",
        ),
        pytest.param([RESPONSE_DONE], id="missing_audio"),
        pytest.param([], id="early_disconnect"),
    ],
)
async def test_tts_error(
    hass: HomeAssistant,
    mock_realtime_connect: MagicMock,
    realtime_connection: AsyncMock,
    events: list[RealtimeServerEvent],
) -> None:
    """Test a Realtime failure is reported to the TTS client."""
    realtime_connection.__aiter__.return_value = events
    stream = tts.async_create_stream(
        hass, TTS_ENTITY_ID, options={TextToSpeechCommonOption.PREFERRED_FORMAT: "wav"}
    )
    stream.async_set_message(MESSAGE)

    with pytest.raises(HomeAssistantError):
        await anext(stream.async_stream_result())
    mock_realtime_connect.return_value.__aexit__.assert_awaited_once()


async def test_unsupported_voice(
    hass: HomeAssistant, realtime_connection: AsyncMock
) -> None:
    """Test that OpenAI receives the requested voice and its error reaches the caller."""
    realtime_connection.__aiter__.return_value = [
        RealtimeErrorEvent(
            type="error",
            event_id="event_error",
            error=RealtimeError(
                type="invalid_request_error", message="Unsupported voice: nova"
            ),
        ),
    ]
    stream = tts.async_create_stream(
        hass, TTS_ENTITY_ID, options={TextToSpeechCommonOption.VOICE: "nova"}
    )
    stream.async_set_message(MESSAGE)

    with pytest.raises(HomeAssistantError, match="Unsupported voice: nova"):
        await anext(stream.async_stream_result())
    session = realtime_connection.session.update.call_args.kwargs["session"]
    assert session["audio"]["output"]["voice"] == "nova"


async def test_connection_error(
    hass: HomeAssistant, mock_realtime_connect: MagicMock
) -> None:
    """Test that a WebSocket connection failure reaches the TTS client."""
    error = ConnectionRefusedError()
    mock_realtime_connect.return_value.__aenter__.side_effect = error
    stream = tts.async_create_stream(hass, TTS_ENTITY_ID)
    stream.async_set_message(MESSAGE)

    with pytest.raises(HomeAssistantError) as exc_info:
        await anext(stream.async_stream_result())
    assert exc_info.value.__cause__ is error
