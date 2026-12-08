"""Stages of Assist pipeline runs that pipeline processors share."""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import asdict, dataclass, field
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

import audioop  # pylint: disable=deprecated-module
import hass_nabucasa

from homeassistant.components import conversation, stt, tts, voice_support, wake_word
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import MATCH_ALL
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session
from homeassistant.util import language as language_util, slugify
from homeassistant.util.hass_dict import HassKey

from .audio_enhancer import AudioEnhancer, EnhancedAudioChunk, MicroVadSpeexEnhancer
from .const import (
    BYTES_PER_CHUNK,
    MS_PER_CHUNK,
    SAMPLE_CHANNELS,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    SAMPLES_PER_CHUNK,
    SATELLITE_ABORT,
)
from .error import (
    IntentRecognitionError,
    SpeechToTextError,
    TextToSpeechError,
    WakeWordDetectionAborted,
    WakeWordDetectionError,
    WakeWordTimeoutError,
)
from .models import (
    AudioSettings,
    Pipeline,
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
    WakeWordSettings,
)
from .vad import AudioBuffer, VoiceActivityTimeout, VoiceCommandSegmenter, chunk_samples

if TYPE_CHECKING:
    from .run import _PipelineProcessorRequest

_LOGGER = logging.getLogger(__name__)

KEY_PIPELINE_CONVERSATION_DATA: HassKey[dict[str, PipelineConversationData]] = HassKey(
    "pipeline_conversation_data"
)
STREAM_RESPONSE_CHARS = 60
RUN_COMMAND_TIMEOUT_MS = 15_000
"""The segmenter's cap, kept while a run says where the command ends."""


class _PipelineController(Protocol):
    """Home Assistant services exposed to a pipeline processor."""

    wake_word_verification: str | None

    @property
    def hass(self) -> HomeAssistant:
        """Return the Home Assistant instance."""

    @property
    def context(self) -> Context:
        """Return the run context."""

    @property
    def pipeline(self) -> Pipeline:
        """Return the pipeline configuration."""

    @property
    def start_stage(self) -> PipelineStage:
        """Return the first stage to process."""

    @property
    def end_stage(self) -> PipelineStage:
        """Return the last stage to process."""

    @property
    def language(self) -> str:
        """Return the run language."""

    @property
    def tts_audio_output(self) -> str | dict[str, Any] | None:
        """Return the requested TTS output options."""

    @property
    def wake_word_settings(self) -> WakeWordSettings | None:
        """Return wake word settings."""

    @property
    def audio_settings(self) -> AudioSettings:
        """Return audio processing settings."""

    @property
    def device_id(self) -> str | None:
        """Return the device associated with the run."""

    @property
    def satellite_id(self) -> str | None:
        """Return the satellite associated with the run."""

    @callback
    def process_event(self, event: PipelineEvent) -> None:
        """Forward a pipeline event."""

    @callback
    def capture_audio(self, audio_bytes: bytes | None) -> None:
        """Capture an audio chunk."""

    @callback
    def start_debug_recording(self, name: str) -> None:
        """Start a new debug recording."""

    @callback
    def accept_wake_word(self, wake_word_phrase: str) -> None:
        """Apply the duplicate wake-up policy."""


async def _take_audio(
    audio_stream: AsyncIterable[bytes], num_bytes: int
) -> tuple[bytes, AsyncIterable[bytes]]:
    """Read the first num_bytes of a stream now; return them and the rest."""
    stream = aiter(audio_stream)
    taken = bytearray()
    rest = b""
    while len(taken) < num_bytes:
        try:
            chunk = await anext(stream)
        except StopAsyncIteration:
            break
        needed = num_bytes - len(taken)
        taken += chunk[:needed]
        rest = chunk[needed:]

    async def _rest_of_stream() -> AsyncGenerator[bytes]:
        if rest:
            yield rest
        async for chunk in stream:
            if chunk:
                yield chunk

    return bytes(taken), _rest_of_stream()


@callback
def async_resolve_stt_engine_language(
    hass: HomeAssistant, language: str, engine_id: str | None = None
) -> tuple[str, str] | None:
    """Return an STT engine, the default one if not given, and its language."""
    if engine_id is None and (engine_id := stt.async_default_engine(hass)) is None:
        return None
    if (engine := stt.async_get_speech_to_text_engine(hass, engine_id)) is None:
        return None

    if languages := language_util.matches(
        language, engine.supported_languages, country=hass.config.country
    ):
        return (engine_id, languages[0])

    _LOGGER.debug(
        "Speech-to-text engine '%s' does not support language '%s'",
        engine_id,
        language,
    )
    return None


@callback
def async_resolve_tts_engine_language_voice(
    hass: HomeAssistant, language: str, engine_id: str | None = None
) -> tuple[str, str, str | None] | None:
    """Return a TTS engine, the default one if not given, its language and voice."""
    if engine_id is None and (engine_id := tts.async_default_engine(hass)) is None:
        return None
    if (engine := tts.get_engine_instance(hass, engine_id)) is None:
        return None

    if languages := language_util.matches(
        language, engine.supported_languages, country=hass.config.country
    ):
        voices = engine.async_get_supported_voices(languages[0])
        return (engine_id, languages[0], voices[0].voice_id if voices else None)

    _LOGGER.debug(
        "Text-to-speech engine '%s' does not support language '%s'",
        engine_id,
        language,
    )
    return None


@dataclass
class AudioInput:
    """The audio of the user, from the satellite to the stages that hear it."""

    host: _PipelineController
    audio_enhancer: AudioEnhancer | None = field(init=False, default=None)
    audio_chunking_buffer: AudioBuffer = field(
        init=False, default_factory=lambda: AudioBuffer(BYTES_PER_CHUNK)
    )
    audio_run: voice_support.AudioRun | None = field(
        init=False, default=None, repr=False
    )

    def __post_init__(self) -> None:
        """Initialize audio processing."""
        if self.host.audio_settings.needs_processor:
            self.audio_enhancer = MicroVadSpeexEnhancer(
                self.host.audio_settings.auto_gain_dbfs,
                self.host.audio_settings.noise_suppression_level,
                self.host.audio_settings.is_vad_enabled,
            )

    async def async_open(
        self, request: _PipelineProcessorRequest, *, find_command_end: bool
    ) -> AsyncIterable[EnhancedAudioChunk] | None:
        """Return the processed audio, or None if its wake word was refused.

        find_command_end says whether an audio run may end the voice command.
        """
        stt_stream = request.stt_stream
        if TYPE_CHECKING:
            assert stt_stream is not None
        skipped_ms = 0

        if self.host.start_stage == PipelineStage.STT:
            wake_word_verdict: (
                voice_support.WakeWordAccepted | voice_support.WakeWordRejected | None
            ) = None
            wake_word_audio_ms = request.wake_word_audio_ms
            self.audio_run = await self._async_start_audio_run(
                request, stt_stream, find_command_end
            )

            if self.audio_run is not None:
                stt_stream = self.audio_run.async_stream()
                wake_word_verdict = await self._async_wake_word_verdict(self.audio_run)
                if isinstance(wake_word_verdict, voice_support.WakeWordAccepted):
                    # Something that found the wake word knows where it
                    # ends better than the threshold a device crossed.
                    wake_word_audio_ms = wake_word_verdict.wake_word_audio_ms

            if wake_word_audio_ms is not None:
                # Settle the wake word before reading its audio, so a refused or
                # duplicate detection never waits on the stream
                if (request.wake_word_phrase is not None) and (
                    not self._accept_wake_word_audio(
                        request.wake_word_phrase,
                        wake_word_audio_ms,
                        wake_word_verdict,
                    )
                ):
                    return None
                # Whole chunks only, since the partial chunk at the end is dropped
                skipped_ms = (wake_word_audio_ms // MS_PER_CHUNK) * MS_PER_CHUNK
                stt_stream = await self._async_split_wake_word_audio(
                    stt_stream,
                    skipped_ms * BYTES_PER_CHUNK // MS_PER_CHUNK,
                    request.wake_word_phrase,
                )
            elif request.wake_word_phrase is not None:
                # The satellite detected the wake word itself
                self.host.accept_wake_word(request.wake_word_phrase)

        # Timestamps count from the start of the stream, as when the
        # pipeline detects the wake word itself
        if self.host.audio_settings.needs_processor:
            # VAD/noise suppression/auto gain/volume
            return self.process_enhance_audio(stt_stream, skipped_ms)
        # Volume multiplier only
        return self.process_volume_only(stt_stream, skipped_ms)

    async def async_close_run(self) -> None:
        """Let the run go, once the command is over or the pipeline is."""
        if self.audio_run is None:
            return
        run, self.audio_run = self.audio_run, None
        await run.async_close()

    async def process_volume_only(
        self, audio_stream: AsyncIterable[bytes], start_ms: int = 0
    ) -> AsyncGenerator[EnhancedAudioChunk]:
        """Apply volume transformation only with optional chunking.

        No VAD/audio enhancements are applied.
        """
        timestamp_ms = start_ms
        async for chunk in audio_stream:
            if self.host.audio_settings.volume_multiplier != 1.0:
                chunk = audioop.mul(
                    chunk, SAMPLE_WIDTH, self.host.audio_settings.volume_multiplier
                )

            for sub_chunk in chunk_samples(
                chunk, BYTES_PER_CHUNK, self.audio_chunking_buffer
            ):
                yield EnhancedAudioChunk(
                    audio=sub_chunk,
                    timestamp_ms=timestamp_ms,
                    speech_probability=None,  # no VAD
                )
                timestamp_ms += MS_PER_CHUNK

    async def process_enhance_audio(
        self, audio_stream: AsyncIterable[bytes], start_ms: int = 0
    ) -> AsyncGenerator[EnhancedAudioChunk]:
        """Split audio into chunks and apply audio enhancements.

        Applies VAD/noise suppression/auto gain/volume
        transformation.
        """
        assert self.audio_enhancer is not None

        timestamp_ms = start_ms
        async for dirty_samples in audio_stream:
            if self.host.audio_settings.volume_multiplier != 1.0:
                # Static gain
                dirty_samples = audioop.mul(
                    dirty_samples,
                    SAMPLE_WIDTH,
                    self.host.audio_settings.volume_multiplier,
                )

            # Split into chunks for audio enhancements/VAD
            for dirty_chunk in chunk_samples(
                dirty_samples, BYTES_PER_CHUNK, self.audio_chunking_buffer
            ):
                yield self.audio_enhancer.enhance_chunk(dirty_chunk, timestamp_ms)
                timestamp_ms += MS_PER_CHUNK

    async def _async_start_audio_run(
        self,
        request: _PipelineProcessorRequest,
        audio_stream: AsyncIterable[bytes],
        find_command_end: bool,
    ) -> voice_support.AudioRun | None:
        """Open an audio run over the stream, or None to go on without one."""
        audio_settings = self.host.audio_settings
        return await voice_support.async_start_run(
            self.host.hass,
            voice_support.AudioRunRequest(
                satellite_id=self.host.satellite_id,
                wake_word_phrase=request.wake_word_phrase,
                wake_word_audio_ms=request.wake_word_audio_ms,
                silence_seconds=(
                    audio_settings.silence_seconds
                    if find_command_end and audio_settings.is_vad_enabled
                    else None
                ),
            ),
            audio_stream,
        )

    async def _async_wake_word_verdict(
        self, audio_run: voice_support.AudioRun
    ) -> voice_support.WakeWordAccepted | voice_support.WakeWordRejected | None:
        """Wait for the wake word verdict and record how verification ended."""
        try:
            wake_word_verdict = await audio_run.async_wake_word()
        except asyncio.CancelledError as err:
            self.host.wake_word_verification = (
                "satellite_aborted" if err.args == (SATELLITE_ABORT,) else "cancelled"
            )
            raise
        if audio_run.wake_word_timed_out:
            self.host.wake_word_verification = "timed_out"
        return wake_word_verdict

    @callback
    def _accept_wake_word_audio(
        self,
        wake_word_phrase: str,
        wake_word_audio_ms: int,
        verdict: voice_support.WakeWordAccepted | voice_support.WakeWordRejected | None,
    ) -> bool:
        """Accept the wake word whose audio starts the stream, unless refused.

        Accepting starts the duplicate cooldown, which a refused detection
        must not do, so the run's verdict comes first.
        """
        wake_word_output: dict[str, Any] = {
            "wake_word_phrase": wake_word_phrase,
            "wake_word_audio_ms": wake_word_audio_ms,
        }
        if isinstance(verdict, voice_support.WakeWordRejected):
            accepted = False
            wake_word_output["reason"] = verdict.reason or "unverified"
        else:
            self.host.accept_wake_word(wake_word_phrase)
            accepted = True

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.WAKE_WORD_END
                if accepted
                else PipelineEventType.WAKE_WORD_REJECTED,
                {"wake_word_output": wake_word_output},
            )
        )
        return accepted

    async def _async_split_wake_word_audio(
        self,
        stt_stream: AsyncIterable[bytes],
        num_bytes: int,
        wake_word_phrase: str | None,
    ) -> AsyncIterable[bytes]:
        """Take the wake word audio off the start of the stream; return the rest."""
        # Read the wake word audio now, so it is captured (and saved to its own
        # debug recording) as when the pipeline detects the wake word itself
        try:
            wake_word_audio, stt_stream = await _take_audio(stt_stream, num_bytes)
        except asyncio.CancelledError, TimeoutError:
            raise
        except Exception as src_error:
            _LOGGER.exception("Unexpected error during speech-to-text")
            raise SpeechToTextError(
                code="stt-stream-failed",
                message="Unexpected error during speech-to-text",
            ) from src_error
        self.host.start_debug_recording(
            f"00_wake-{slugify(wake_word_phrase or 'satellite')}"
        )
        self.host.capture_audio(wake_word_audio)
        return stt_stream


@dataclass
class WakeWordDetection:
    """Wake word detection in Home Assistant."""

    host: _PipelineController
    wake_word_entity_id: str | None = field(init=False, default=None, repr=False)
    wake_word_entity: wake_word.WakeWordDetectionEntity = field(init=False, repr=False)
    _invalidated: bool = field(init=False, default=False)

    @callback
    def invalidate(self) -> None:
        """Abort detection at the next audio chunk."""
        self._invalidated = True

    async def async_prepare(self) -> None:
        """Prepare wake-word-detection."""
        entity_id = (
            self.host.pipeline.wake_word_entity
            or wake_word.async_default_entity(self.host.hass)
        )
        if entity_id is None:
            raise WakeWordDetectionError(
                code="wake-engine-missing",
                message="No wake word engine",
            )

        wake_word_entity = wake_word.async_get_wake_word_detection_entity(
            self.host.hass, entity_id
        )
        if wake_word_entity is None:
            raise WakeWordDetectionError(
                code="wake-provider-missing",
                message=f"No wake-word-detection provider for: {entity_id}",
            )

        self.wake_word_entity_id = entity_id
        self.wake_word_entity = wake_word_entity

    async def async_detect(
        self,
        stream: AsyncIterable[EnhancedAudioChunk],
        audio_chunks_for_stt: list[EnhancedAudioChunk],
    ) -> wake_word.DetectionResult | None:
        """Run wake-word-detection portion of pipeline. Returns detection result."""
        metadata_dict = asdict(
            stt.SpeechMetadata(
                language="",
                format=stt.AudioFormats.WAV,
                codec=stt.AudioCodecs.PCM,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            )
        )

        wake_word_settings = self.host.wake_word_settings or WakeWordSettings()

        # Remove language since it doesn't apply to wake words yet
        metadata_dict.pop("language", None)

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.WAKE_WORD_START,
                {
                    "entity_id": self.wake_word_entity_id,
                    "metadata": metadata_dict,
                    "timeout": wake_word_settings.timeout or 0,
                },
            )
        )

        self.host.start_debug_recording(f"00_wake-{self.wake_word_entity_id}")

        wake_word_vad: VoiceActivityTimeout | None = None
        if (wake_word_settings.timeout is not None) and (
            wake_word_settings.timeout > 0
        ):
            # Use VAD to determine timeout
            wake_word_vad = VoiceActivityTimeout(wake_word_settings.timeout)

        # Audio chunk buffer. This audio will be forwarded to speech-to-text
        # after wake-word-detection.
        num_audio_chunks_to_buffer = int(
            (wake_word_settings.audio_seconds_to_buffer * SAMPLE_RATE)
            / SAMPLES_PER_CHUNK
        )

        stt_audio_buffer: deque[EnhancedAudioChunk] | None = None
        if num_audio_chunks_to_buffer > 0:
            stt_audio_buffer = deque(maxlen=num_audio_chunks_to_buffer)

        try:
            # Detect wake word(s)
            result = await self.wake_word_entity.async_process_audio_stream(
                self._wake_word_audio_stream(
                    audio_stream=stream,
                    stt_audio_buffer=stt_audio_buffer,
                    wake_word_vad=wake_word_vad,
                ),
                self.host.pipeline.wake_word_id,
            )

            if stt_audio_buffer is not None:
                # All audio kept from right before the wake word was detected as
                # a single chunk.
                audio_chunks_for_stt.extend(stt_audio_buffer)
        except WakeWordDetectionAborted:
            raise
        except WakeWordTimeoutError:
            _LOGGER.debug("Timeout during wake word detection")
            raise
        except Exception as src_error:
            _LOGGER.exception("Unexpected error during wake-word-detection")
            raise WakeWordDetectionError(
                code="wake-stream-failed",
                message="Unexpected error during wake-word-detection",
            ) from src_error

        _LOGGER.debug("wake-word-detection result %s", result)

        if result is None:
            wake_word_output: dict[str, Any] = {}
        else:
            self.host.accept_wake_word(result.wake_word_phrase)

            if result.queued_audio:
                # Add audio that was pending at detection.
                #
                # Because detection occurs *after* the wake word was actually
                # spoken, we need to make sure pending audio is forwarded to
                # speech-to-text so the user does not have to pause before
                # speaking the voice command.
                audio_chunks_for_stt.extend(
                    EnhancedAudioChunk(
                        audio=chunk_ts[0],
                        timestamp_ms=chunk_ts[1],
                        speech_probability=None,
                    )
                    for chunk_ts in result.queued_audio
                )

            wake_word_output = asdict(result)

            # Remove non-JSON fields
            wake_word_output.pop("queued_audio", None)

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.WAKE_WORD_END,
                {"wake_word_output": wake_word_output},
            )
        )

        return result

    async def _wake_word_audio_stream(
        self,
        audio_stream: AsyncIterable[EnhancedAudioChunk],
        stt_audio_buffer: deque[EnhancedAudioChunk] | None,
        wake_word_vad: VoiceActivityTimeout | None,
        sample_rate: int = SAMPLE_RATE,
        sample_width: int = SAMPLE_WIDTH,
    ) -> AsyncIterable[tuple[bytes, int]]:
        """Yield audio chunks with timestamps (milliseconds since start of stream).

        Adds audio to a ring buffer that will be forwarded to speech-to-text after
        detection. Times out if VAD detects enough silence.
        """
        async for chunk in audio_stream:
            if self._invalidated:
                raise WakeWordDetectionAborted

            self.host.capture_audio(chunk.audio)
            yield chunk.audio, chunk.timestamp_ms

            # Wake-word-detection occurs *after* the wake word was actually
            # spoken. Keeping audio right before detection allows the voice
            # command to be spoken immediately after the wake word.
            if stt_audio_buffer is not None:
                stt_audio_buffer.append(chunk)

            if wake_word_vad is not None:
                chunk_seconds = (len(chunk.audio) // sample_width) / sample_rate
                if not wake_word_vad.process(chunk_seconds, chunk.speech_probability):
                    raise WakeWordTimeoutError(
                        code="wake-word-timeout", message="Wake word was not detected"
                    )


@dataclass
class SpeechToText:
    """Speech-to-text with an engine."""

    host: _PipelineController
    stt_provider: stt.SpeechToTextEntity | stt.Provider = field(init=False, repr=False)
    _stt_last_timestamp_ms: int | None = field(init=False, default=None)
    _sent_stt_vad_end: bool = field(init=False, default=False)

    async def async_prepare(
        self, metadata: stt.SpeechMetadata, engine: str, language: str
    ) -> None:
        """Prepare speech-to-text."""
        stt_provider = stt.async_get_speech_to_text_engine(self.host.hass, engine)

        if stt_provider is None:
            raise SpeechToTextError(
                code="stt-provider-missing",
                message=f"No speech-to-text provider for: {engine}",
            )

        metadata.language = language

        if not stt_provider.check_metadata(metadata):
            raise SpeechToTextError(
                code="stt-provider-unsupported-metadata",
                message=(
                    f"Provider {stt_provider.name} does not support input speech "
                    f"to text metadata {metadata}"
                ),
            )

        self.stt_provider = stt_provider

    async def async_process(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[EnhancedAudioChunk],
        audio_run: voice_support.AudioRun | None,
    ) -> str:
        """Run speech-to-text portion of pipeline. Returns the spoken text."""
        if isinstance(self.stt_provider, stt.Provider):
            engine = self.stt_provider.name
        else:
            engine = self.stt_provider.entity_id

        audio_processing = self.stt_provider.async_get_audio_processing(metadata)
        is_vad_enabled = self.host.audio_settings.is_vad_enabled
        provider_vad = is_vad_enabled and not audio_processing.requires_external_vad

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.STT_START,
                {
                    "engine": engine,
                    "metadata": asdict(metadata),
                    "audio_processing": asdict(audio_processing),
                },
            )
        )

        self.host.start_debug_recording(f"01_stt-{engine}")

        # While the run listens, it alone says where the command ends,
        # and what it said stands once it is done
        run: voice_support.AudioRun | None = None
        if (
            is_vad_enabled
            and (audio_run is not None)
            and (audio_run.listening or (audio_run.speech_ended_ms is not None))
        ):
            run = audio_run

        stt_vad: VoiceCommandSegmenter | None = None
        command_timeout_ms: int | None = None
        if is_vad_enabled and audio_processing.requires_external_vad:
            if run is None:
                stt_vad = VoiceCommandSegmenter(
                    silence_seconds=self.host.audio_settings.silence_seconds
                )
            else:
                command_timeout_ms = RUN_COMMAND_TIMEOUT_MS

        try:
            # Transcribe audio stream
            process_audio_stream = (
                self.stt_provider.async_process_audio_stream
                if isinstance(self.stt_provider, stt.Provider)
                else self.stt_provider.internal_async_process_audio_stream
            )
            result = await process_audio_stream(
                metadata,
                self._speech_to_text_stream(
                    audio_stream=stream,
                    stt_vad=stt_vad,
                    run=run,
                    command_timeout_ms=command_timeout_ms,
                ),
            )
        except asyncio.CancelledError, TimeoutError:
            raise  # expected
        except hass_nabucasa.auth.Unauthenticated as src_error:
            raise SpeechToTextError(
                code="cloud-auth-failed",
                message="Home Assistant Cloud authentication failed",
            ) from src_error
        except Exception as src_error:
            _LOGGER.exception("Unexpected error during speech-to-text")
            raise SpeechToTextError(
                code="stt-stream-failed",
                message="Unexpected error during speech-to-text",
            ) from src_error

        _LOGGER.debug("speech-to-text result %s", result)

        # The provider found the end of speech by returning the transcript --
        # unless something already said where the command ended, or the run
        # did so at or past the end of the audio.
        if not self._sent_stt_vad_end:
            if (run is not None) and (run.speech_ended_ms is not None):
                self._async_stt_vad_end(run.speech_ended_ms)
            elif provider_vad:
                self._async_stt_vad_end(self._stt_last_timestamp_ms or 0)

        if result.result != stt.SpeechResultState.SUCCESS:
            raise SpeechToTextError(
                code="stt-stream-failed",
                message="speech-to-text failed",
            )

        if not result.text:
            raise SpeechToTextError(
                code="stt-no-text-recognized", message="No text recognized"
            )

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.STT_END,
                {
                    "stt_output": {
                        "text": result.text,
                    }
                },
            )
        )

        return result.text

    async def _speech_to_text_stream(
        self,
        audio_stream: AsyncIterable[EnhancedAudioChunk],
        stt_vad: VoiceCommandSegmenter | None,
        run: voice_support.AudioRun | None = None,
        command_timeout_ms: int | None = None,
        sample_rate: int = SAMPLE_RATE,
        sample_width: int = SAMPLE_WIDTH,
    ) -> AsyncGenerator[bytes]:
        """Yield audio chunks until the command ends or speech-to-text completes.

        While the run listens it alone says where the command ends; a run
        that goes away mid-command ends it there.
        """
        sent_vad_start = False
        first_timestamp_ms: int | None = None

        async for chunk in audio_stream:
            self.host.capture_audio(chunk.audio)

            if run is not None:
                if first_timestamp_ms is None:
                    first_timestamp_ms = chunk.timestamp_ms

                if (not sent_vad_start) and (run.speech_started_ms is not None):
                    self._async_stt_vad_start(run.speech_started_ms)
                    sent_vad_start = True

                # The run hears the audio ahead of speech-to-text
                if (run.speech_ended_ms is not None) and (
                    chunk.timestamp_ms >= run.speech_ended_ms
                ):
                    self._async_stt_vad_end(run.speech_ended_ms)
                    break

                if (not run.listening) and (run.speech_ended_ms is None):
                    _LOGGER.debug(
                        "The run stopped listening at %s ms",
                        chunk.timestamp_ms,
                    )
                    self._async_stt_vad_end(chunk.timestamp_ms)
                    break

                if (command_timeout_ms is not None) and (
                    chunk.timestamp_ms - first_timestamp_ms >= command_timeout_ms
                ):
                    _LOGGER.debug(
                        "The run did not end the command within %s ms",
                        command_timeout_ms,
                    )
                    self._async_stt_vad_end(chunk.timestamp_ms)
                    break

            if stt_vad is not None:
                chunk_seconds = (len(chunk.audio) // sample_width) / sample_rate
                if not stt_vad.process(chunk_seconds, chunk.speech_probability):
                    # Silence detected at the end of voice command
                    self._async_stt_vad_end(chunk.timestamp_ms)
                    break

                if stt_vad.in_command and (not sent_vad_start):
                    # Speech detected at start of voice command
                    self._async_stt_vad_start(chunk.timestamp_ms)
                    sent_vad_start = True

            self._stt_last_timestamp_ms = chunk.timestamp_ms
            yield chunk.audio

    @callback
    def _async_stt_vad_start(self, timestamp_ms: int) -> None:
        """Send STT_VAD_START."""
        self.host.process_event(
            PipelineEvent(PipelineEventType.STT_VAD_START, {"timestamp": timestamp_ms})
        )

    @callback
    def _async_stt_vad_end(self, timestamp_ms: int) -> None:
        """Send STT_VAD_END and record that it was sent."""
        self._sent_stt_vad_end = True
        self.host.process_event(
            PipelineEvent(PipelineEventType.STT_VAD_END, {"timestamp": timestamp_ms})
        )


@callback
def async_get_intent_agent(
    host: _PipelineController, conversation_data: PipelineConversationData
) -> tuple[conversation.AgentInfo, bool]:
    """Return the agent of the run, and True if it continues a conversation."""
    if (continue_agent := conversation_data.continue_conversation_agent) is not None:
        agent_info = conversation.async_get_agent_info(host.hass, continue_agent)
        if agent_info is None:
            conversation_data.continue_conversation_agent = None
            raise IntentRecognitionError(
                code="intent-agent-not-found",
                message=(
                    f"Intent recognition engine {continue_agent}"
                    " asked for follow-up but is no longer found"
                ),
            )
        return (agent_info, True)

    agent_info = conversation.async_get_agent_info(
        host.hass,
        host.pipeline.conversation_engine or conversation.HOME_ASSISTANT_AGENT,
    )
    if agent_info is None:
        engine = host.pipeline.conversation_engine or "default"
        raise IntentRecognitionError(
            code="intent-not-supported",
            message=f"Intent recognition engine {engine} is not found",
        )
    return (agent_info, False)


def intent_input_language(pipeline: Pipeline) -> str:
    """Return the language that intent recognition uses."""
    if pipeline.conversation_language == MATCH_ALL:
        # LLMs support all languages ('*') so use languages from the
        # pipeline for intent fallback.
        #
        # We prioritize the STT and TTS languages because they may be more
        # specific, such as "zh-CN" instead of just "zh". This is necessary
        # for languages whose intents are split out by region when
        # preferring local intent matching.
        return pipeline.stt_language or pipeline.tts_language or pipeline.language
    return pipeline.conversation_language


class ResponseTextStream:
    """Stream the response text into text-to-speech, once it is long enough."""

    def __init__(self, host: _PipelineController, tts_stream: tts.ResultStream) -> None:
        """Initialize the stream."""
        self._host = host
        self._tts_stream = tts_stream
        self._tts_input_stream: asyncio.Queue[str | None] = asyncio.Queue()
        self._chat_log_role: str | None = None
        self._delta_character_count = 0
        self._last_assistant_content = ""
        self.streaming = False

    @callback
    def async_add_delta(self, delta: dict[str, Any]) -> None:
        """Add a chat log delta of the response."""
        if role := delta.get("role"):
            self._chat_log_role = role

            # Keep TTS from running a new assistant message into the
            # previous one, for example around a tool call
            if (
                role == "assistant"
                and self._last_assistant_content
                and not self._last_assistant_content[-1].isspace()
            ):
                self._tts_input_stream.put_nowait(" ")
                self._last_assistant_content = " "

        # We are only interested in assistant deltas
        if self._chat_log_role != "assistant":
            return

        if content := delta.get("content"):
            self._tts_input_stream.put_nowait(content)
            self._last_assistant_content = content

        if self.streaming:
            return

        # Streamed responses are not cached. That's why we
        # only start streaming text after we have received
        # enough characters that indicates it will be a long
        # response or if we have received text, and then a
        # tool call.

        # Tool call after we already received text
        start_streaming = self._delta_character_count > 0 and delta.get("tool_calls")

        # Count characters in the content and test if we
        # exceed streaming threshold
        if not start_streaming and content:
            self._delta_character_count += len(content)
            start_streaming = self._delta_character_count > STREAM_RESPONSE_CHARS

        if not start_streaming:
            return

        self.streaming = True

        self._host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_PROGRESS,
                {
                    "tts_start_streaming": True,
                },
            )
        )

        tts_input_stream = self._tts_input_stream

        async def tts_input_stream_generator() -> AsyncGenerator[str]:
            """Yield TTS input stream."""
            while (tts_input := await tts_input_stream.get()) is not None:
                yield tts_input

        # Concatenate all existing queue items
        parts = []
        while not tts_input_stream.empty():
            parts.append(tts_input_stream.get_nowait())
        tts_input_stream.put_nowait(
            "".join(
                # At this point parts is only strings,
                # None indicates end of queue
                cast(list[str], parts)
            )
        )

        self._tts_stream.async_set_message_stream(tts_input_stream_generator())

    @callback
    def async_end(self) -> None:
        """End the response text."""
        if self.streaming:
            self._tts_input_stream.put_nowait(None)


@callback
def tts_options(host: _PipelineController, voice: str | None) -> dict[str, Any]:
    """Return the options of the response audio."""
    options: dict[str, Any] = {}
    if voice is not None:
        options[TextToSpeechCommonOption.VOICE] = voice

    if isinstance(host.tts_audio_output, dict):
        options.update(host.tts_audio_output)
    elif isinstance(host.tts_audio_output, str):
        options[TextToSpeechCommonOption.PREFERRED_FORMAT] = host.tts_audio_output
        if host.tts_audio_output == "wav":
            # 16 Khz, 16-bit mono
            options[TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE] = SAMPLE_RATE
            options[TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS] = (
                SAMPLE_CHANNELS
            )
            options[TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES] = SAMPLE_WIDTH
    return options


@callback
def async_create_tts_stream(
    host: _PipelineController, engine: str, language: str | None, voice: str | None
) -> tts.ResultStream:
    """Create the stream of the response audio of a text-to-speech engine."""
    options = tts_options(host, voice)
    try:
        return tts.async_create_stream(
            hass=host.hass,
            engine=engine,
            language=language,
            options=options,
        )
    except HomeAssistantError as err:
        raise TextToSpeechError(
            code="tts-not-supported",
            message=(
                f"Text-to-speech engine {engine} "
                f"does not support language {language}"
                f" or options {options}:"
                f" {err}"
            ),
        ) from err


@callback
def async_text_to_speech(
    host: _PipelineController,
    tts_stream: tts.ResultStream,
    tts_input: str,
    *,
    engine: str | None,
    streamed: bool,
    override_media_path: Path | None = None,
) -> None:
    """Speak the response, unless it already streams into the response audio."""
    host.process_event(
        PipelineEvent(
            PipelineEventType.TTS_START,
            {
                "engine": engine,
                "language": host.pipeline.tts_language,
                "voice": host.pipeline.tts_voice,
                "tts_input": tts_input,
                "acknowledge_override": override_media_path is not None,
            },
        )
    )

    if override_media_path:
        tts_stream.async_override_result(override_media_path)
    elif not streamed:
        tts_stream.async_set_message(tts_input)

    tts_output = {
        "media_id": tts_stream.media_source_id,
        "token": tts_stream.token,
        "url": tts_stream.url,
        "mime_type": tts_stream.content_type,
    }

    host.process_event(
        PipelineEvent(PipelineEventType.TTS_END, {"tts_output": tts_output})
    )


@dataclass
class PipelineConversationData:
    """Hold data for the duration of a conversation."""

    continue_conversation_agent: str | None = None
    """The agent that requested the conversation to be continued."""


@callback
def async_get_pipeline_conversation_data(
    hass: HomeAssistant, session: chat_session.ChatSession
) -> PipelineConversationData:
    """Get the pipeline data for a specific conversation."""
    all_conversation_data = hass.data.get(KEY_PIPELINE_CONVERSATION_DATA)
    if all_conversation_data is None:
        all_conversation_data = {}
        hass.data[KEY_PIPELINE_CONVERSATION_DATA] = all_conversation_data

    data = all_conversation_data.get(session.conversation_id)
    if data is not None:
        return data

    @callback
    def do_cleanup() -> None:
        """Handle cleanup."""
        all_conversation_data.pop(session.conversation_id)

    session.async_on_cleanup(do_cleanup)
    data = all_conversation_data[session.conversation_id] = PipelineConversationData()
    return data
