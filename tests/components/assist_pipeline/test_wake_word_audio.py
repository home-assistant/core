"""Test wake word audio from satellites in Assist pipelines."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
import io
import os
from pathlib import Path
from queue import Queue
from unittest.mock import patch
import wave

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from homeassistant.components import assist_pipeline, stt, tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_pipeline.const import (
    CONF_DEBUG_RECORDING,
    CONF_DIR,
    DOMAIN,
    MS_PER_CHUNK,
)
from homeassistant.components.assist_pipeline.debug_recording import KEY_DEBUG_RECORDING
from homeassistant.components.assist_pipeline.run import (
    _pipeline_debug_recording_thread_proc,
)
from homeassistant.components.assist_pipeline.runtime import (
    KEY_ASSIST_PIPELINE,
    PipelineRunDebug,
)
from homeassistant.const import CONF_ENABLED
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
    pipeline_id: str | None = None,
    device_id: str | None = None,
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
        pipeline_id=pipeline_id,
        device_id=device_id,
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
        hass,
        DOMAIN,
        {DOMAIN: {CONF_DEBUG_RECORDING: {CONF_ENABLED: True, CONF_DIR: str(tmp_path)}}},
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


@pytest.mark.usefixtures("init_supporting_components", "mock_stt_provider_entity")
async def test_debug_recordings_playback(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    tmp_path: Path,
) -> None:
    """Test debug recordings are listed in the run and served over HTTP."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {CONF_DEBUG_RECORDING: {CONF_ENABLED: True, CONF_DIR: str(tmp_path)}}},
    )

    await _async_run_pipeline(
        hass, _audio_stream(WAKE, WORD, COMMAND), 2 * MS_PER_CHUNK
    )
    await hass.async_block_till_done()

    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id = next(iter(pipeline_data.pipeline_debug))
    run_id = next(iter(pipeline_data.pipeline_debug[pipeline_id]))

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {
            "type": "assist_pipeline/pipeline_debug/get",
            "pipeline_id": pipeline_id,
            "pipeline_run_id": run_id,
        }
    )
    msg = await ws_client.receive_json()
    assert msg["success"]
    recordings = {rec["name"]: rec for rec in msg["result"]["recordings"]}
    stt_name = next(name for name in recordings if name.startswith("01_stt-"))
    assert set(recordings) == {"00_wake-okay_nabu", stt_name}
    assert recordings["00_wake-okay_nabu"]["stage"] == "wake_word"
    assert recordings[stt_name]["stage"] == "stt"

    client = await hass_client()
    resp = await client.get(
        recordings["00_wake-okay_nabu"]["url"], headers={"Authorization": ""}
    )
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "audio/vnd.wave"
    assert resp.headers["Cache-Control"] == "no-store"
    with wave.open(io.BytesIO(await resp.read()), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == WAKE + WORD

    unlisted = f"/api/assist_pipeline/debug/{pipeline_id}/{run_id}/other.wav"
    resp = await client.get(unlisted)
    assert resp.status == HTTPStatus.NOT_FOUND


async def _async_record_run(hass: HomeAssistant, recording_dir: Path) -> RunDebug:
    """Run a recorded pipeline and return its debug data with its ids."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_DEBUG_RECORDING: {CONF_ENABLED: True, CONF_DIR: str(recording_dir)}
            }
        },
    )
    await _async_run_pipeline(
        hass, _audio_stream(WAKE, WORD, COMMAND), 2 * MS_PER_CHUNK
    )
    await hass.async_block_till_done()
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id = next(iter(pipeline_data.pipeline_debug))
    run_id = next(iter(pipeline_data.pipeline_debug[pipeline_id]))
    return RunDebug(
        pipeline_id, run_id, pipeline_data.pipeline_debug[pipeline_id][run_id]
    )


@dataclass
class RunDebug:
    """Ids and debug data of a recorded run."""

    pipeline_id: str
    run_id: str
    debug: PipelineRunDebug


@pytest.mark.parametrize(
    "url_template",
    [
        pytest.param(
            "/api/assist_pipeline/debug/unknown/{run_id}/00_wake-okay_nabu.wav",
            id="pipeline",
        ),
        pytest.param(
            "/api/assist_pipeline/debug/{pipeline_id}/unknown/00_wake-okay_nabu.wav",
            id="run",
        ),
        pytest.param(
            "/api/assist_pipeline/debug/{pipeline_id}/{run_id}/unlisted.wav",
            id="name",
        ),
    ],
)
@pytest.mark.usefixtures("init_supporting_components", "mock_stt_provider_entity")
async def test_debug_recording_not_found(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    tmp_path: Path,
    url_template: str,
) -> None:
    """Test unknown pipelines, runs and unlisted names return 404."""
    run = await _async_record_run(hass, tmp_path)

    client = await hass_client()
    resp = await client.get(
        url_template.format(pipeline_id=run.pipeline_id, run_id=run.run_id)
    )
    assert resp.status == HTTPStatus.NOT_FOUND


@pytest.mark.usefixtures("init_supporting_components", "mock_stt_provider_entity")
async def test_debug_recording_missing_file(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    tmp_path: Path,
) -> None:
    """Test a listed recording whose file is gone returns 404."""
    run = await _async_record_run(hass, tmp_path)
    (run.debug.recording_dir / "00_wake-okay_nabu.wav").unlink()

    client = await hass_client()
    resp = await client.get(
        f"/api/assist_pipeline/debug/{run.pipeline_id}/{run.run_id}/00_wake-okay_nabu.wav"
    )
    assert resp.status == HTTPStatus.NOT_FOUND


@pytest.mark.usefixtures("init_supporting_components", "mock_stt_provider_entity")
async def test_debug_recording_requires_admin(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    tmp_path: Path,
) -> None:
    """Test non-admin users cannot fetch debug recordings."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {CONF_DEBUG_RECORDING: {CONF_ENABLED: True, CONF_DIR: str(tmp_path)}}},
    )

    await _async_run_pipeline(
        hass, _audio_stream(WAKE, WORD, COMMAND), 2 * MS_PER_CHUNK
    )
    await hass.async_block_till_done()

    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id = next(iter(pipeline_data.pipeline_debug))
    run_id = next(iter(pipeline_data.pipeline_debug[pipeline_id]))

    client = await hass_client(hass_read_only_access_token)
    resp = await client.get(
        f"/api/assist_pipeline/debug/{pipeline_id}/{run_id}/00_wake-okay_nabu.wav"
    )
    assert resp.status == HTTPStatus.UNAUTHORIZED


async def _async_set_debug_recording(
    client: MockHAClientWebSocket, pipeline_id: str, enabled: bool
) -> None:
    await client.send_json_auto_id(
        {
            "type": "assist_pipeline/debug_recording/set",
            "pipeline_id": pipeline_id,
            "enabled": enabled,
        }
    )
    assert (await client.receive_json())["success"]


def _read_recordings(recording_dir: Path) -> list[tuple[str, str, bytes]]:
    """Return the pipeline name, stage and audio of every recorded file."""
    recordings = []
    for path in recording_dir.glob("**/*.wav"):
        with wave.open(str(path), "rb") as wav:
            recordings.append(
                (
                    path.parent.parent.name,
                    path.stem.split("-")[0],
                    wav.readframes(wav.getnframes()),
                )
            )
    return sorted(recordings)


@pytest.mark.parametrize(
    ("enabled", "expected_audio"),
    [
        pytest.param(
            True, [("00_wake", WAKE + WORD), ("01_stt", COMMAND)], id="switched_on"
        ),
        pytest.param(False, [], id="switched_off"),
    ],
)
@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_switched_on_in_ui(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    tmp_path: Path,
    enabled: bool,
    expected_audio: list[tuple[str, bytes]],
) -> None:
    """Test only the pipeline that is switched on records its runs."""
    recorded = assist_pipeline.async_get_pipeline(hass)
    client = await hass_ws_client(hass)
    await _async_set_debug_recording(client, recorded.id, enabled)

    for pipeline_id, wake_word_phrase in (
        (recorded.id, "okay nabu"),
        ("conversation.home_assistant", "hey jarvis"),
    ):
        events = await _async_run_pipeline(
            hass,
            _audio_stream(WAKE, WORD, COMMAND),
            2 * MS_PER_CHUNK,
            pipeline_id=pipeline_id,
            wake_word_phrase=wake_word_phrase,
        )
        assert PipelineEventType.STT_END in [event.type for event in events]
    await hass.async_block_till_done()

    assert _read_recordings(Path(hass.data[KEY_DEBUG_RECORDING].directory)) == [
        (recorded.name, stage, audio) for stage, audio in expected_audio
    ]


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_deletes_oldest_runs_when_full(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> None:
    """Test a finished run deletes the oldest recordings that no longer fit."""
    stale = Path(hass.data[KEY_DEBUG_RECORDING].directory) / "pipeline" / "stale"
    stale.mkdir(parents=True)
    (stale / "01_stt-engine.wav").write_bytes(bytes(2000))
    os.utime(stale / "01_stt-engine.wav", (1000, 1000))
    recorded = assist_pipeline.async_get_pipeline(hass)
    client = await hass_ws_client(hass)
    await _async_set_debug_recording(client, recorded.id, True)

    with patch(
        "homeassistant.components.assist_pipeline.debug_recording.DEFAULT_MAX_BYTES",
        2000,
    ):
        await _async_run_pipeline(
            hass,
            _audio_stream(WAKE, WORD, COMMAND),
            2 * MS_PER_CHUNK,
            wake_word_phrase="okay nabu",
        )
        await hass.async_block_till_done()

    assert not stale.exists()
    assert _read_recordings(Path(hass.data[KEY_DEBUG_RECORDING].directory)) == (
        _recorded_before_switch(hass)
    )


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_keeps_runs_being_recorded(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test pruning does not delete the recording of a run in progress."""
    recorded = assist_pipeline.async_get_pipeline(hass)
    client = await hass_ws_client(hass)
    await _async_set_debug_recording(client, recorded.id, True)
    streamed = asyncio.Event()
    resume = asyncio.Event()

    async def stream() -> AsyncGenerator[bytes]:
        for chunk in (WAKE, WORD, COMMAND):
            yield chunk
        streamed.set()
        await resume.wait()

    run = hass.async_create_task(_async_run_pipeline(hass, stream(), 2 * MS_PER_CHUNK))
    await streamed.wait()
    with patch(
        "homeassistant.components.assist_pipeline.debug_recording.DEFAULT_MAX_BYTES", 1
    ):
        await hass.data[KEY_DEBUG_RECORDING].async_prune()
    resume.set()
    await run
    await hass.async_block_till_done()

    assert _read_recordings(Path(hass.data[KEY_DEBUG_RECORDING].directory)) == (
        _recorded_before_switch(hass)
    )


def test_debug_recording_file_keeps_the_most_recent_audio(tmp_path: Path) -> None:
    """Test a recording that grows too large starts over instead of growing."""
    queue: Queue[str | bytes | None] = Queue()
    for message in ("00_wake-test", WAKE, WORD, COMMAND, None):
        queue.put(message)

    with patch(
        "homeassistant.components.assist_pipeline.run.MAX_DEBUG_RECORDING_FILE_BYTES",
        len(WAKE) + len(WORD),
    ):
        _pipeline_debug_recording_thread_proc(tmp_path, queue)

    with wave.open(str(tmp_path / "00_wake-test.wav"), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == COMMAND


def _recorded_before_switch(hass: HomeAssistant) -> list[tuple[str, str, bytes]]:
    name = assist_pipeline.async_get_pipeline(hass).name
    return [(name, "00_wake", WAKE + WORD), (name, "01_stt", COMMAND)]


async def _async_record_until_switched_off(
    hass: HomeAssistant,
    tmp_path: Path,
    switch_off: Callable[[], Awaitable[None]],
) -> list[tuple[str, str, bytes]]:
    """Switch recording off while a run is streaming and return what was saved."""
    pipeline = assist_pipeline.async_get_pipeline(hass)
    hass.data[KEY_DEBUG_RECORDING].enable(pipeline.id, timedelta(minutes=30))
    streamed = asyncio.Event()
    resume = asyncio.Event()

    async def stream() -> AsyncGenerator[bytes]:
        for chunk in (WAKE, WORD, COMMAND):
            yield chunk
        streamed.set()
        await resume.wait()
        yield make_10ms_chunk(b"after")

    run = hass.async_create_task(_async_run_pipeline(hass, stream(), 2 * MS_PER_CHUNK))
    await streamed.wait()
    await switch_off()
    resume.set()
    await run
    await hass.async_block_till_done()
    return _read_recordings(Path(hass.data[KEY_DEBUG_RECORDING].directory))


@pytest.mark.parametrize("device_id", ["../outside", "/outside"])
@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_stays_inside_recording_directory(
    hass: HomeAssistant,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    device_id: str,
) -> None:
    """Test a device ID cannot move the recordings out of the directory."""
    hass.data[KEY_DEBUG_RECORDING].enable(
        assist_pipeline.async_get_pipeline(hass).id, timedelta(minutes=5)
    )

    events = await _async_run_pipeline(
        hass,
        _audio_stream(WAKE, WORD, COMMAND),
        2 * MS_PER_CHUNK,
        device_id=device_id,
    )
    await hass.async_block_till_done()

    assert PipelineEventType.STT_END in [event.type for event in events]
    assert not list(tmp_path.rglob("*.wav"))
    assert "outside of" in caplog.text


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_stops_when_switched_off_during_run(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> None:
    """Test a run stops saving audio once the user switches recording off."""
    client = await hass_ws_client(hass)

    async def switch_off() -> None:
        await _async_set_debug_recording(
            client, assist_pipeline.async_get_pipeline(hass).id, False
        )

    recordings = await _async_record_until_switched_off(hass, tmp_path, switch_off)

    assert recordings == _recorded_before_switch(hass)


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_stops_when_switched_off_and_on_during_run(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> None:
    """Test a run does not carry on into a recording that was started later."""
    client = await hass_ws_client(hass)

    async def switch_off_and_on() -> None:
        pipeline_id = assist_pipeline.async_get_pipeline(hass).id
        await _async_set_debug_recording(client, pipeline_id, False)
        await _async_set_debug_recording(client, pipeline_id, True)

    recordings = await _async_record_until_switched_off(
        hass, tmp_path, switch_off_and_on
    )

    assert recordings == _recorded_before_switch(hass)


@pytest.mark.usefixtures("init_components", "mock_stt_provider_entity")
async def test_debug_recording_stops_when_expired_during_run(
    hass: HomeAssistant, tmp_path: Path, freezer: FrozenDateTimeFactory
) -> None:
    """Test a run stops saving audio once the recording time is up."""

    async def let_expire() -> None:
        freezer.tick(timedelta(minutes=31))

    recordings = await _async_record_until_switched_off(hass, tmp_path, let_expire)

    assert recordings == _recorded_before_switch(hass)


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
