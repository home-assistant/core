"""Test wake word audio from satellites in Assist pipelines."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import wave

import pytest

from homeassistant.components import assist_pipeline, stt, tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_pipeline.const import (
    CONF_DEBUG_RECORDING_DIR,
    DOMAIN,
    MS_PER_CHUNK,
)
from homeassistant.components.assist_pipeline.debug_recording import (
    DEFAULT_RECORDING_DIR,
    KEY_DEBUG_RECORDING,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import MockSTTProviderEntity, make_10ms_chunk

WAKE = make_10ms_chunk(b"wake")
WORD = make_10ms_chunk(b"word")
COMMAND = make_10ms_chunk(b"command")


async def _audio_stream(*chunks: bytes) -> AsyncGenerator[bytes]:
    for chunk in chunks:
        yield chunk


async def _async_run_pipeline(
    hass: HomeAssistant,
    audio_stream: AsyncIterable[bytes],
    wake_word_audio_ms: int,
    end_stage: assist_pipeline.PipelineStage = assist_pipeline.PipelineStage.STT,
    start_stage: assist_pipeline.PipelineStage = assist_pipeline.PipelineStage.STT,
    wake_word_phrase: str | None = "okay nabu",
    is_vad_enabled: bool = False,
) -> list[PipelineEvent]:
    events: list[PipelineEvent] = []
    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=stt.SpeechMetadata(
            language="",
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        stt_stream=audio_stream,
        wake_word_phrase=wake_word_phrase,
        wake_word_audio_ms=wake_word_audio_ms,
        audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=is_vad_enabled),
        start_stage=start_stage,
        end_stage=end_stage,
    )
    return events


@pytest.mark.parametrize(
    ("wake_word_audio_ms", "expected_stt_audio"),
    [
        pytest.param(2 * MS_PER_CHUNK, COMMAND, id="whole_chunks"),
        # Rounded down to whole chunks, so the stream's last chunk isn't cut short
        pytest.param(
            MS_PER_CHUNK + (MS_PER_CHUNK // 2), WORD + COMMAND, id="within_chunk"
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_wake_word_audio(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    wake_word_audio_ms: int,
    expected_stt_audio: bytes,
) -> None:
    """Test the wake word is accepted and its audio removed for speech-to-text."""
    events = await _async_run_pipeline(
        hass, _audio_stream(WAKE, WORD, COMMAND), wake_word_audio_ms
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_END,
        PipelineEventType.STT_START,
        PipelineEventType.STT_END,
        PipelineEventType.RUN_END,
    ]
    assert events[1].data == {
        "wake_word_output": {
            "wake_word_phrase": "okay nabu",
            "wake_word_audio_ms": wake_word_audio_ms,
        }
    }
    assert b"".join(mock_stt_provider_entity.received) == expected_stt_audio


@pytest.mark.parametrize(
    "end_stage",
    [
        pytest.param(assist_pipeline.PipelineStage.STT, id="end_at_stt"),
        pytest.param(assist_pipeline.PipelineStage.TTS, id="end_at_tts"),
    ],
)
@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_wake_word_audio_duplicate(
    hass: HomeAssistant, end_stage: assist_pipeline.PipelineStage
) -> None:
    """Test a wake word another satellite just woke up with ends the run."""
    first_events = await _async_run_pipeline(
        hass, _audio_stream(WAKE, COMMAND), MS_PER_CHUNK
    )
    second_events = await _async_run_pipeline(
        hass, _audio_stream(WAKE, COMMAND), MS_PER_CHUNK, end_stage
    )

    assert first_events[1].type is PipelineEventType.WAKE_WORD_END
    # The same error as for a duplicate without wake word audio
    assert [event.type for event in second_events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert second_events[1].data["code"] == "duplicate_wake_up_detected"
    # The text-to-speech stream prepared for the run is removed
    assert not hass.data[tts.DATA_TTS_MANAGER].token_to_stream


@pytest.mark.usefixtures(
    "init_components", "mock_stt_provider_entity", "mock_wake_word_provider_entity"
)
async def test_wake_word_audio_detected_by_pipeline(hass: HomeAssistant) -> None:
    """Test a run starting at wake word detection accepts the wake word once."""
    events = await _async_run_pipeline(
        hass,
        _audio_stream(make_10ms_chunk(b"wake word"), COMMAND),
        MS_PER_CHUNK,
        start_stage=assist_pipeline.PipelineStage.WAKE_WORD,
        # The phrase the mock wake word entity detects
        wake_word_phrase="Test Wake Word",
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.WAKE_WORD_START,
        PipelineEventType.WAKE_WORD_END,
        PipelineEventType.STT_START,
        PipelineEventType.STT_END,
        PipelineEventType.RUN_END,
    ]


@pytest.mark.usefixtures("init_components")
async def test_wake_word_audio_requires_phrase(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
) -> None:
    """Test wake word audio is rejected without the phrase it belongs to."""
    events = await _async_run_pipeline(
        hass, _audio_stream(WAKE, COMMAND), MS_PER_CHUNK, wake_word_phrase=None
    )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert events[1].data == {
        "code": "validation-error",
        "message": "wake_word_phrase is required with wake_word_audio_ms",
    }
    assert not mock_stt_provider_entity.received


@pytest.mark.usefixtures("init_components")
async def test_wake_word_audio_timestamps(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
) -> None:
    """Test audio timestamps count from the start of the stream."""
    with patch.object(
        mock_stt_provider_entity,
        "async_get_audio_processing",
        return_value=stt.SpeechAudioProcessing(
            requires_external_vad=False,
            prefers_auto_gain_enabled=True,
            prefers_noise_reduction_enabled=True,
        ),
    ):
        events = await _async_run_pipeline(
            hass,
            _audio_stream(WAKE, WORD, COMMAND),
            2 * MS_PER_CHUNK,
            is_vad_enabled=True,
        )

    # The provider ends the command after the last chunk, which starts 20 ms
    # into the stream, as when the pipeline detects the wake word itself
    assert [
        event.data for event in events if event.type is PipelineEventType.STT_VAD_END
    ] == [{"timestamp": 2 * MS_PER_CHUNK}]


@pytest.mark.usefixtures("init_supporting_components", "mock_stt_provider_entity")
async def test_wake_word_audio_debug_recording(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test the wake word audio is saved to its own debug recording."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {CONF_DEBUG_RECORDING_DIR: str(tmp_path)}}
    )

    await _async_run_pipeline(
        hass, _audio_stream(WAKE, WORD, COMMAND), 2 * MS_PER_CHUNK
    )
    await hass.async_block_till_done()

    # <debug_recording_dir>/<pipeline name>/<run id>/<file>
    run_dirs = [run_dir for p in tmp_path.iterdir() for run_dir in p.iterdir()]
    assert len(run_dirs) == 1
    files = {path.name: path for path in run_dirs[0].iterdir()}
    wake_name = "00_wake-okay_nabu.wav"
    stt_names = [name for name in files if name.startswith("01_stt-")]
    assert wake_name in files
    assert len(stt_names) == 1

    with wave.open(str(files[wake_name]), "rb") as wake_wav:
        assert wake_wav.readframes(wake_wav.getnframes()) == WAKE + WORD
    with wave.open(str(files[stt_names[0]]), "rb") as stt_wav:
        assert stt_wav.readframes(stt_wav.getnframes()) == COMMAND


@pytest.mark.parametrize(
    ("minutes", "recorded"),
    [pytest.param(5, True, id="on"), pytest.param(None, False, id="off")],
)
@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_switched_on_in_ui(
    hass: HomeAssistant, tmp_path: Path, minutes: int | None, recorded: bool
) -> None:
    """Test runs record to the default directory only while recording is on."""
    hass.config.config_dir = str(tmp_path)
    if minutes is not None:
        hass.data[KEY_DEBUG_RECORDING].enable(
            assist_pipeline.async_get_pipeline(hass).id, timedelta(minutes=minutes)
        )

    await _async_run_pipeline(
        hass, _audio_stream(WAKE, WORD, COMMAND), 2 * MS_PER_CHUNK
    )
    await hass.async_block_till_done()

    assert (tmp_path / DEFAULT_RECORDING_DIR).exists() is recorded


@pytest.mark.usefixtures("init_components")
async def test_wake_word_audio_read_error(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a failure while reading the wake word audio is reported as an error."""

    async def _failing_stream() -> AsyncGenerator[bytes]:
        yield WAKE
        raise OSError("satellite went away")

    events = await _async_run_pipeline(hass, _failing_stream(), 2 * MS_PER_CHUNK)

    assert events[-2].type is PipelineEventType.ERROR
    assert events[-2].data["code"] == "stt-stream-failed"
    assert events[-1].type is PipelineEventType.RUN_END
    assert not mock_stt_provider_entity.received


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_wake_word_audio_duplicate_does_not_wait(hass: HomeAssistant) -> None:
    """Test a duplicate wake word is refused even if its audio stops early.

    The second satellite said the wake word was two chunks but sent only one
    before going quiet; the duplicate check shouldn't wait for the second.
    """
    first_events = await _async_run_pipeline(
        hass, _audio_stream(WAKE, COMMAND), MS_PER_CHUNK
    )
    stalled = asyncio.Event()

    async def _stalling_stream() -> AsyncGenerator[bytes]:
        yield WAKE
        await stalled.wait()

    async with asyncio.timeout(5):
        second_events = await _async_run_pipeline(
            hass, _stalling_stream(), 2 * MS_PER_CHUNK
        )

    assert first_events[1].type is PipelineEventType.WAKE_WORD_END
    assert [event.type for event in second_events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert second_events[1].data["code"] == "duplicate_wake_up_detected"


@pytest.mark.usefixtures("init_components")
async def test_wake_word_audio_split_within_chunk(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a chunk holding the end of the wake word and the start of the command."""
    events = await _async_run_pipeline(
        hass, _audio_stream(WAKE + COMMAND), MS_PER_CHUNK
    )

    assert events[1].type is PipelineEventType.WAKE_WORD_END
    assert mock_stt_provider_entity.received == [COMMAND]


@pytest.mark.usefixtures("init_components")
async def test_wake_word_audio_stream_ends_early(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test a stream that ends before the wake word audio does."""
    events = await _async_run_pipeline(hass, _audio_stream(WAKE), 2 * MS_PER_CHUNK)

    assert events[1].type is PipelineEventType.WAKE_WORD_END
    assert events[-1].type is PipelineEventType.RUN_END
    assert not mock_stt_provider_entity.received


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_wake_word_audio_read_timeout(hass: HomeAssistant) -> None:
    """Test a timeout while reading the wake word audio is not reported as an error."""

    async def _timing_out_stream() -> AsyncGenerator[bytes]:
        yield WAKE
        raise TimeoutError

    with pytest.raises(TimeoutError):
        await _async_run_pipeline(hass, _timing_out_stream(), 2 * MS_PER_CHUNK)
