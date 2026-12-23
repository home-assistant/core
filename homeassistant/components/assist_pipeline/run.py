"""Run controller for Assist pipelines."""

import asyncio
from collections.abc import AsyncIterable
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import time
from typing import Any, Protocol, override
import wave

from homeassistant.components import conversation, stt, tts
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import chat_session
from homeassistant.util import ulid as ulid_util
from homeassistant.util.limited_size_dict import LimitedSizeDict

from .agent_pipeline import _AgentPipelineProcessor
from .const import (
    DATA_LAST_WAKE_UP,
    SAMPLE_CHANNELS,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    WAKE_WORD_COOLDOWN,
)
from .debug_recording import KEY_DEBUG_RECORDING
from .default_pipeline import _DefaultPipelineProcessor
from .error import (
    DuplicateWakeUpDetectedError,
    InvalidPipelineStagesError,
    PipelineError,
    SpeechToTextError,
)
from .models import (
    PIPELINE_STAGE_ORDER,
    AudioSettings,
    Pipeline,
    PipelineEvent,
    PipelineEventCallback,
    PipelineEventType,
    PipelineStage,
    WakeWordSettings,
)
from .runtime import KEY_ASSIST_PIPELINE, PipelineRunDebug

_LOGGER = logging.getLogger(__name__)

# A recording over this size starts over, keeping the most recent audio.
MAX_DEBUG_RECORDING_FILE_BYTES = 16 * 1024 * 1024

STORED_PIPELINE_RUNS = 10


class _PipelineProcessor(Protocol):
    """Implementation boundary for processing a pipeline run."""

    @property
    def response_audio(self) -> tts.ResultStream | None:
        """Return the response audio stream."""

    @property
    def supports_streaming_response(self) -> bool | None:
        """Return whether response audio can be streamed."""

    async def async_validate(self, request: PipelineInput) -> None:
        """Validate pipeline input and prepare processing resources."""

    async def async_execute(self, request: PipelineInput) -> None:
        """Process pipeline input."""

    def invalidate(self) -> None:
        """Invalidate active processing."""

    def cleanup(self) -> None:
        """Clean up resources when a run stops early."""


@dataclass
class PipelineRun:
    """Home Assistant controller for a pipeline run."""

    hass: HomeAssistant
    context: Context
    pipeline: Pipeline
    start_stage: PipelineStage
    end_stage: PipelineStage
    event_callback: PipelineEventCallback
    language: str = None  # type: ignore[assignment]
    runner_data: Any | None = None
    tts_audio_output: str | dict[str, Any] | None = None
    wake_word_settings: WakeWordSettings | None = None
    audio_settings: AudioSettings = field(default_factory=AudioSettings)

    id: str = field(default_factory=ulid_util.ulid_now)
    debug_recording_thread: Thread | None = None
    """Thread that records audio for debugging."""
    debug_recording_queue: Queue[str | bytes | None] | None = None
    """Queue to communicate with the debug recording thread."""
    _debug_recordings: dict[str, PipelineStage] = field(
        init=False, default_factory=dict
    )
    wake_word_verification: str | None = field(init=False, default=None)
    _device_id: str | None = None
    _satellite_id: str | None = None
    _processor: _PipelineProcessor = field(init=False, repr=False)
    _registered: bool = field(init=False, default=False, repr=False)
    _debug_recording_session: object | None = field(
        init=False, default=None, repr=False
    )
    _debug_recording_dir: Path | None = field(init=False, default=None, repr=False)
    _started: bool = field(init=False, default=False, repr=False)
    _ended: bool = field(init=False, default=False, repr=False)

    def __post_init__(self) -> None:
        """Initialize the pipeline controller."""
        self.language = self.pipeline.language or self.hass.config.language

        if PIPELINE_STAGE_ORDER.index(self.end_stage) < PIPELINE_STAGE_ORDER.index(
            self.start_stage
        ):
            raise InvalidPipelineStagesError(self.start_stage, self.end_stage)

        self._processor = _create_pipeline_processor(self)
        pipeline_data = self.hass.data[KEY_ASSIST_PIPELINE]
        if self.pipeline.id not in pipeline_data.pipeline_debug:
            pipeline_data.pipeline_debug[self.pipeline.id] = LimitedSizeDict(
                size_limit=STORED_PIPELINE_RUNS
            )
        pipeline_data.pipeline_debug[self.pipeline.id][self.id] = PipelineRunDebug()
        pipeline_data.pipeline_runs.add_run(self)
        self._registered = True

    @override
    def __eq__(self, other: object) -> bool:
        """Compare pipeline runs by id."""
        if isinstance(other, PipelineRun):
            return self.id == other.id
        return False

    @property
    def device_id(self) -> str | None:
        """Return the device associated with the run."""
        return self._device_id

    @property
    def satellite_id(self) -> str | None:
        """Return the satellite associated with the run."""
        return self._satellite_id

    @callback
    def process_event(self, event: PipelineEvent) -> None:
        """Log an event and call the listener."""
        self.event_callback(event)
        pipeline_data = self.hass.data[KEY_ASSIST_PIPELINE]
        if self.id not in pipeline_data.pipeline_debug[self.pipeline.id]:
            return
        pipeline_data.pipeline_debug[self.pipeline.id][self.id].events.append(event)

    def start(
        self, conversation_id: str, device_id: str | None, satellite_id: str | None
    ) -> None:
        """Emit the run-start event."""
        if self._started:
            raise RuntimeError("Pipeline run has already started")

        self._started = True
        self._device_id = device_id
        self._satellite_id = satellite_id
        if self.start_stage in (PipelineStage.WAKE_WORD, PipelineStage.STT):
            self._start_debug_recording_thread()

        data: dict[str, Any] = {
            "pipeline": self.pipeline.id,
            "language": self.language,
            "conversation_id": conversation_id,
        }
        if satellite_id is not None:
            data["satellite_id"] = satellite_id
        if self.runner_data is not None:
            data["runner_data"] = self.runner_data
        if (response_audio := self._processor.response_audio) is not None:
            data["tts_output"] = {
                "token": response_audio.token,
                "url": response_audio.url,
                "mime_type": response_audio.content_type,
                "stream_response": self._processor.supports_streaming_response,
            }
        self.process_event(PipelineEvent(PipelineEventType.RUN_START, data))

    async def end(self) -> None:
        """Emit the run-end event."""
        if self._ended:
            return

        if not self._started:
            self._ended = True
            self._unregister()
            return

        self._ended = True
        try:
            self.capture_audio(None)
            await self._stop_debug_recording_thread()
            data = (
                {"wake_word_verification": self.wake_word_verification}
                if self.wake_word_verification is not None
                else None
            )
            self.process_event(PipelineEvent(PipelineEventType.RUN_END, data))
        finally:
            self._unregister()

    async def async_validate(self, pipeline_input: PipelineInput) -> None:
        """Validate input and prepare the pipeline processor."""
        self._set_request_identity(pipeline_input)
        try:
            await self._processor.async_validate(pipeline_input)
        except BaseException:
            self._cleanup_failed_processor()
            self._unregister()
            raise

    async def async_execute(
        self, pipeline_input: PipelineInput, *, validate: bool = False
    ) -> None:
        """Run the pipeline processor with the Home Assistant lifecycle."""
        validation_error: PipelineError | None = None
        self._set_request_identity(pipeline_input)

        try:
            if validate:
                try:
                    await self._processor.async_validate(pipeline_input)
                except PipelineError as err:
                    validation_error = err

            self.start(
                conversation_id=pipeline_input.session.conversation_id,
                device_id=pipeline_input.device_id,
                satellite_id=pipeline_input.satellite_id,
            )
            await self._async_process(pipeline_input, validation_error)
        except PipelineError as err:
            self._cleanup_failed_processor()
            self.process_event(
                PipelineEvent(
                    PipelineEventType.ERROR,
                    {"code": err.code, "message": err.message},
                )
            )
        except BaseException:
            self._cleanup_failed_processor()
            raise
        finally:
            await self.end()

    async def _async_process(
        self,
        request: PipelineInput,
        validation_error: PipelineError | None,
    ) -> None:
        """Execute a previously validated processor request."""
        if validation_error is not None:
            raise validation_error
        if request.intent_input is not None and not request.intent_input.strip():
            raise SpeechToTextError(
                code="stt-no-text-recognized", message="No text recognized"
            )
        await self._processor.async_execute(request)

    @callback
    def _set_request_identity(self, request: PipelineInput) -> None:
        """Set identity used by controller-provided processor services."""
        self._device_id = request.device_id
        self._satellite_id = request.satellite_id

    @callback
    def _cleanup_failed_processor(self) -> None:
        """Clean up processor resources after an error."""
        self._processor.cleanup()

    @callback
    def _unregister(self) -> None:
        """Remove this run from the active run registry."""
        if self._registered:
            self.hass.data[KEY_ASSIST_PIPELINE].pipeline_runs.remove_run(self)
            self._registered = False

    @callback
    def invalidate(self) -> None:
        """Invalidate active processing for this run."""
        self._processor.invalidate()

    @callback
    def accept_wake_word(self, wake_word_phrase: str) -> None:
        """Apply Home Assistant's duplicate wake-up policy."""
        last_wake_up = self.hass.data[DATA_LAST_WAKE_UP].get(wake_word_phrase)
        if (
            last_wake_up is not None
            and (time.monotonic() - last_wake_up) < WAKE_WORD_COOLDOWN
        ):
            _LOGGER.debug("Duplicate wake-up detected for %s", wake_word_phrase)
            raise DuplicateWakeUpDetectedError(wake_word_phrase)
        self.hass.data[DATA_LAST_WAKE_UP][wake_word_phrase] = time.monotonic()

    @callback
    def capture_audio(self, audio_bytes: bytes | None) -> None:
        """Forward an audio chunk to Home Assistant capture mechanisms."""
        self._stop_debug_recording_if_switched_off()
        if self.debug_recording_queue is not None:
            self.debug_recording_queue.put_nowait(audio_bytes)

        if self._device_id is None:
            return
        audio_queue = self.hass.data[KEY_ASSIST_PIPELINE].device_audio_queues.get(
            self._device_id
        )
        if audio_queue is None:
            return
        try:
            audio_queue.queue.put_nowait(audio_bytes)
        except asyncio.QueueFull:
            audio_queue.overflow = True
            _LOGGER.warning("Audio queue full for device %s", self._device_id)

    @callback
    def start_debug_recording(self, stage: PipelineStage, name: str) -> None:
        """Start a new debug WAV file if recording is active."""
        if self.debug_recording_queue is not None:
            self.debug_recording_queue.put_nowait(name)
            self._debug_recordings[name] = stage

    def _stop_debug_recording_if_switched_off(self) -> None:
        """Finish the debug recording of a run once its pipeline stops recording."""
        if (
            self.debug_recording_queue is not None
            and self.hass.data[KEY_DEBUG_RECORDING].session(self.pipeline.id)
            is not self._debug_recording_session
        ):
            self.debug_recording_queue.put_nowait(None)
            self.debug_recording_queue = None

    def _start_debug_recording_thread(self) -> None:
        """Start the debug recording thread if configured."""
        assert self.debug_recording_thread is None
        debug_recording = self.hass.data[KEY_DEBUG_RECORDING]
        if (session := debug_recording.session(self.pipeline.id)) is None:
            return

        recording_root = Path(os.path.normpath(debug_recording.directory))
        run_recording_dir = recording_root
        if self._device_id is not None:
            run_recording_dir /= self._device_id
        run_recording_dir = Path(
            os.path.normpath(run_recording_dir / self.pipeline.name / self.id)
        )
        if not run_recording_dir.is_relative_to(recording_root):
            _LOGGER.warning(
                "Not recording audio of pipeline %s to %s, outside of %s",
                self.pipeline.name,
                run_recording_dir,
                recording_root,
            )
            return

        pipeline_data = self.hass.data[KEY_ASSIST_PIPELINE]
        if run_debug := pipeline_data.pipeline_debug[self.pipeline.id].get(self.id):
            run_debug.recording_dir = run_recording_dir
        self._debug_recording_session = session
        self._debug_recording_dir = run_recording_dir
        debug_recording.async_run_started(run_recording_dir)
        self.debug_recording_queue = Queue()
        self.debug_recording_thread = Thread(
            target=_pipeline_debug_recording_thread_proc,
            args=(run_recording_dir, self.debug_recording_queue),
            daemon=True,
        )
        self.debug_recording_thread.start()

    async def _stop_debug_recording_thread(self) -> None:
        """Stop the debug recording thread."""
        if self.debug_recording_thread is None:
            return
        await self.hass.async_add_executor_job(self.debug_recording_thread.join)
        self.debug_recording_queue = None
        self.debug_recording_thread = None
        if self._debug_recording_dir is not None:
            self.hass.data[KEY_DEBUG_RECORDING].async_run_finished(
                self._debug_recording_dir
            )
        pipeline_data = self.hass.data[KEY_ASSIST_PIPELINE]
        if run_debug := pipeline_data.pipeline_debug[self.pipeline.id].get(self.id):
            run_debug.recordings.update(self._debug_recordings)
        await self.hass.data[KEY_DEBUG_RECORDING].async_prune()


@dataclass(kw_only=True)
class PipelineInput:
    """Input to a pipeline run."""

    run: PipelineRun
    session: chat_session.ChatSession
    stt_metadata: stt.SpeechMetadata | None = None
    stt_stream: AsyncIterable[bytes] | None = None
    wake_word_phrase: str | None = None
    wake_word_audio_ms: int | None = None
    """Length of the audio of wake_word_phrase at the start of the stream.

    It is removed before speech-to-text. Requires wake_word_phrase.
    """
    intent_input: str | None = None
    tts_input: str | None = None
    conversation_extra_system_prompt: str | None = None
    device_id: str | None = None
    satellite_id: str | None = None

    async def execute(self, validate: bool = False) -> None:
        """Run pipeline."""
        await self.run.async_execute(self, validate=validate)

    async def validate(self) -> None:
        """Validate pipeline input against start stage."""
        await self.run.async_validate(self)


@callback
def _async_should_use_agent_pipeline(
    hass: HomeAssistant,
    pipeline: Pipeline,
    start_stage: PipelineStage,
    end_stage: PipelineStage,
) -> bool:
    """Return whether the run should use the agent pipeline."""
    if (pipeline.stt_engine is not None) or (pipeline.tts_engine is not None):
        return False
    needs_agent_audio_input = (start_stage == PipelineStage.STT) and (
        end_stage != PipelineStage.STT
    )
    needs_agent_audio_output = (
        start_stage in (PipelineStage.STT, PipelineStage.INTENT)
    ) and (end_stage == PipelineStage.TTS)
    if not (needs_agent_audio_input or needs_agent_audio_output):
        return False

    agent_info = conversation.async_get_agent_info(
        hass, pipeline.conversation_engine or conversation.HOME_ASSISTANT_AGENT
    )
    return (
        (agent_info is not None)
        and agent_info.supports_audio_input
        and agent_info.supports_audio_output
    )


def _create_pipeline_processor(run: PipelineRun) -> _PipelineProcessor:
    """Create the processor of the pipeline run."""
    if _async_should_use_agent_pipeline(
        run.hass, run.pipeline, run.start_stage, run.end_stage
    ):
        return _AgentPipelineProcessor(run)
    return _DefaultPipelineProcessor(run)


def _open_debug_recording(path: Path) -> wave.Wave_write:
    wav_writer = wave.open(str(path), "wb")
    wav_writer.setframerate(SAMPLE_RATE)
    wav_writer.setsampwidth(SAMPLE_WIDTH)
    wav_writer.setnchannels(SAMPLE_CHANNELS)
    return wav_writer


def _pipeline_debug_recording_thread_proc(
    run_recording_dir: Path,
    queue: Queue[str | bytes | None],
    message_timeout: float = 5,
) -> None:
    """Write pipeline audio to debug WAV files."""
    wav_writer: wave.Wave_write | None = None
    wav_path: Path | None = None
    written = 0
    try:
        _LOGGER.debug("Saving wake/stt audio to %s", run_recording_dir)
        run_recording_dir.mkdir(parents=True, exist_ok=True)
        while True:
            message = queue.get(timeout=message_timeout)
            if message is None:
                break
            if isinstance(message, str):
                if wav_writer is not None:
                    wav_writer.close()
                wav_path = run_recording_dir / f"{message}.wav"
                wav_writer = _open_debug_recording(wav_path)
                written = 0
            elif isinstance(message, bytes) and wav_writer is not None:
                if wav_path is not None and (
                    written + len(message) > MAX_DEBUG_RECORDING_FILE_BYTES
                ):
                    wav_writer.close()
                    wav_writer = _open_debug_recording(wav_path)
                    written = 0
                wav_writer.writeframes(message)
                written += len(message)
    except Empty:
        pass
    except Exception:
        _LOGGER.exception("Unexpected error in debug recording thread")
    finally:
        if wav_writer is not None:
            wav_writer.close()
