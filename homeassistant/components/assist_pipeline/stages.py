"""Stages of Assist pipeline runs that pipeline processors share."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import dataclass, field
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import audioop  # pylint: disable=deprecated-module

from homeassistant.components import conversation, tts, voice_support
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
    SATELLITE_ABORT,
)
from .error import IntentRecognitionError, SpeechToTextError, TextToSpeechError
from .models import (
    AudioSettings,
    Pipeline,
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
    WakeWordSettings,
)
from .vad import AudioBuffer, chunk_samples

if TYPE_CHECKING:
    from .run import _PipelineProcessorRequest

_LOGGER = logging.getLogger(__name__)

KEY_PIPELINE_CONVERSATION_DATA: HassKey[dict[str, PipelineConversationData]] = HassKey(
    "pipeline_conversation_data"
)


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
