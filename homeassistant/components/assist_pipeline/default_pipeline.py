"""Default implementation of the Assist pipeline engine."""

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Coroutine
from dataclasses import asdict, dataclass, field
from functools import partial
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import hass_nabucasa

from homeassistant.components import (
    conversation,
    media_player,
    stt,
    tts,
    voice_support,
    wake_word,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers import (
    chat_session,
    device_registry as dr,
    entity_registry as er,
    intent,
)

from .audio_enhancer import EnhancedAudioChunk
from .audio_input import AudioInput, validate_audio_input
from .const import (
    ACKNOWLEDGE_PATH,
    PAUSE_PROMPT_PATH,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    SAMPLES_PER_CHUNK,
)
from .controller import PipelineController
from .conversation_helpers import (
    PipelineConversationData,
    async_get_intent_agent,
    async_get_pipeline_conversation_data,
    convert_intent_errors,
    intent_input_language,
)
from .error import (
    PipelineRunValidationError,
    SpeechToTextError,
    WakeWordDetectionAborted,
    WakeWordDetectionError,
    WakeWordTimeoutError,
)
from .models import (
    PIPELINE_STAGE_ORDER,
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
    WakeWordSettings,
)
from .response_audio import async_create_tts_stream, async_text_to_speech
from .vad import VoiceActivityTimeout, VoiceCommandSegmenter

if TYPE_CHECKING:
    from hassil.recognize import RecognizeResult

    from .run import PipelineInput

_LOGGER = logging.getLogger(__name__)

STREAM_RESPONSE_CHARS = 60
RUN_COMMAND_TIMEOUT_MS = 15_000
"""The segmenter's cap, kept while a run says where the command ends."""


@callback
def _async_local_fallback_intent_filter(result: RecognizeResult) -> bool:
    """Filter out intents that are not local fallback."""
    return result.intent.name in (
        intent.INTENT_GET_STATE,
        media_player.INTENT_MEDIA_SEARCH_AND_PLAY,
    )


@dataclass
class _DefaultPipelineProcessor:
    """Process the stages in a default Assist pipeline."""

    host: PipelineController
    stt_provider: stt.SpeechToTextEntity | stt.Provider = field(init=False, repr=False)
    tts_stream: tts.ResultStream | None = field(init=False, default=None)
    wake_word_entity_id: str | None = field(init=False, default=None, repr=False)
    wake_word_entity: wake_word.WakeWordDetectionEntity = field(init=False, repr=False)
    _audio_input: AudioInput = field(init=False, repr=False)
    _conversation_data: PipelineConversationData | None = field(
        init=False, default=None
    )
    _intent_agent_only: bool = field(init=False, default=False)
    _streamed_response_text: bool = field(init=False, default=False)
    _invalidated: bool = field(init=False, default=False)
    _stt_last_timestamp_ms: int | None = field(init=False, default=None)
    _sent_stt_vad_end: bool = field(init=False, default=False)
    _stt_read_to_end: bool = field(init=False, default=False)
    """Speech-to-text read the audio to where the command ended."""
    _paused: asyncio.Event = field(init=False, default_factory=asyncio.Event)
    """Nobody spoke after the wake word, so the command is asked for."""
    intent_agent: conversation.AgentInfo | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        """Initialize audio processing."""
        self._audio_input = AudioInput(self.host, find_command_end=True)

    @property
    def response_audio(self) -> tts.ResultStream | None:
        """Return the response audio stream."""
        return self.tts_stream

    @property
    def supports_streaming_response(self) -> bool | None:
        """Return whether response audio can be streamed."""
        if self.tts_stream is None:
            return None
        if not self.tts_stream.supports_streaming_input:
            return False
        if self.intent_agent is None:
            return None
        return self.intent_agent.supports_streaming

    @callback
    def invalidate(self) -> None:
        """Invalidate this processor's active input."""
        self._invalidated = True

    @callback
    def cleanup(self) -> None:
        """Clean up resources when a run stops early."""
        if self.tts_stream is not None:
            self.tts_stream.delete()
            self.tts_stream = None

    @callback
    def prepare_wake_word_detection(self) -> None:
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

    async def wake_word_detection(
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
        metadata_dict.pop("vad_sensitivity")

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

    @callback
    def prepare_speech_to_text(self, metadata: stt.SpeechMetadata) -> None:
        """Prepare speech-to-text."""
        # pipeline.stt_engine can't be None or this function is not called
        stt_provider = stt.async_get_speech_to_text_engine(
            self.host.hass,
            self.host.pipeline.stt_engine,  # type: ignore[arg-type]
        )

        if stt_provider is None:
            engine = self.host.pipeline.stt_engine
            raise SpeechToTextError(
                code="stt-provider-missing",
                message=f"No speech-to-text provider for: {engine}",
            )

        metadata.language = self.host.pipeline.stt_language or self.host.language

        if not stt_provider.check_metadata(metadata):
            raise SpeechToTextError(
                code="stt-provider-unsupported-metadata",
                message=(
                    f"Provider {stt_provider.name} does not support input speech "
                    f"to text metadata {metadata}"
                ),
            )

        self.stt_provider = stt_provider

    async def speech_to_text(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[EnhancedAudioChunk],
    ) -> str | None:
        """Run speech-to-text portion of pipeline.

        Returns the spoken text, or None when nobody spoke after the wake word.
        """
        # Create a background task to prepare the conversation agents
        if self.intent_agent:
            self.host.hass.async_create_background_task(
                self._async_prepare_intent_agents(self.intent_agent.id),
                f"prepare conversation agent {self.intent_agent.id}",
            )

        if isinstance(self.stt_provider, stt.Provider):
            engine = self.stt_provider.name
        else:
            engine = self.stt_provider.entity_id

        audio_processing = self.stt_provider.async_get_audio_processing(metadata)
        is_vad_enabled = self.host.audio_settings.is_vad_enabled
        provider_vad = is_vad_enabled and not audio_processing.requires_external_vad
        metadata.vad_sensitivity = (
            self.host.audio_settings.vad_sensitivity if provider_vad else None
        )

        metadata_dict = asdict(metadata)
        metadata_dict.pop("vad_sensitivity")

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.STT_START,
                {
                    "engine": engine,
                    "metadata": metadata_dict,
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
            and ((audio_run := self._audio_input.audio_run) is not None)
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

        if stt_vad is None:
            # Nothing reads the speech probability of the audio from here on
            self._audio_input.stop_vad()

        remove_pause_listener: CALLBACK_TYPE | None = None
        if (run is not None) and self._can_ask_for_command():
            # Heard when the app says so: speech-to-text that is still
            # connecting reads no audio, so the stream would not notice
            remove_pause_listener = run.async_on_speech_waiting(
                partial(self._async_ask_if_paused, run)
            )
            # The app may have said so already
            self._async_ask_if_paused(run)

        try:
            # Transcribe audio stream
            process_audio_stream = (
                self.stt_provider.async_process_audio_stream
                if isinstance(self.stt_provider, stt.Provider)
                else self.stt_provider.internal_async_process_audio_stream
            )
            result = await self._unless_paused(
                process_audio_stream(
                    metadata,
                    self._speech_to_text_stream(
                        audio_stream=stream,
                        stt_vad=stt_vad,
                        run=run,
                        command_timeout_ms=command_timeout_ms,
                    ),
                )
            )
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
        finally:
            if remove_pause_listener is not None:
                remove_pause_listener()

        if result is None:
            # Nobody spoke after the wake word; the end of speech went out
            # with the pause
            self.host.process_event(
                PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": ""}})
            )
            return None

        _LOGGER.debug("speech-to-text result %s", result)

        # The provider found the end of speech by returning the transcript --
        # unless something already said where the command ended, or the run
        # did so at or past the end of the audio.
        if not self._sent_stt_vad_end:
            if (run is not None) and (run.speech_ended_ms is not None):
                self._async_stt_vad_end(run.speech_ended_ms)
            elif provider_vad or (
                run is not None and not run.listening and self._stt_read_to_end
            ):
                self._async_stt_vad_end(self._stt_last_timestamp_ms or 0)

        if result.result != stt.SpeechResultState.SUCCESS:
            if (
                (run is not None)
                and (run.speech_started_ms is None)
                and self._stt_read_to_end
            ):
                # Nobody spoke, which some providers fail on: nothing was
                # said, as after a question nobody answers. The run need not
                # have said so yet; a busy app may still be catching up when
                # the command's cap ends the audio. A provider that gave up
                # before that, as one that cannot be reached does, failed.
                raise SpeechToTextError(
                    code="stt-no-text-recognized", message="Nobody spoke"
                )
            raise SpeechToTextError(
                code="stt-stream-failed",
                message="speech-to-text failed",
            )

        if not result.text or not result.text.strip():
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

                # The command was asked for; it is heard in a run of its own
                if self._paused.is_set():
                    break

                if (not sent_vad_start) and (run.speech_started_ms is not None):
                    self._async_stt_vad_start(run.speech_started_ms)
                    sent_vad_start = True

                # The run hears the audio ahead of speech-to-text
                if (run.speech_ended_ms is not None) and (
                    chunk.timestamp_ms >= run.speech_ended_ms
                ):
                    self._async_stt_vad_end(run.speech_ended_ms)
                    break

                if run.interrupted:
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

        self._stt_read_to_end = True

    async def _unless_paused(
        self, transcribe: Coroutine[Any, Any, stt.SpeechResult]
    ) -> stt.SpeechResult | None:
        """Return the provider's transcript, unless nobody spoke.

        None once the run says nobody spoke after the wake word: a transcript
        of the silence is not waited for.
        """
        provider = asyncio.create_task(transcribe)
        paused = asyncio.create_task(self._paused.wait())
        try:
            await asyncio.wait((provider, paused), return_when=asyncio.FIRST_COMPLETED)
        finally:
            paused.cancel()
            if not provider.done():
                provider.cancel()
            # Wait for the provider to stop, collecting its own failure. A run
            # cancelled meanwhile is still cancelled.
            await asyncio.gather(provider, return_exceptions=True)
        if self._paused.is_set():
            return None
        return provider.result()

    @callback
    def _async_ask_if_paused(self, run: voice_support.AudioRun) -> None:
        """Ask for the command if nobody has spoken since the wake word.

        Decided once. Once the command has begun or ended, there is nothing
        to ask.
        """
        if (
            self._paused.is_set()
            or (run.speech_waiting_ms is None)
            or (run.speech_started_ms is not None)
            or self._sent_stt_vad_end
        ):
            return
        _LOGGER.debug(
            "Nobody spoke after the wake word; asking at %s ms",
            run.speech_waiting_ms,
        )
        self._async_stt_vad_end(run.speech_waiting_ms)
        self._paused.set()

    @callback
    def _can_ask_for_command(self) -> bool:
        """Return if the run can ask for the command after a pause.

        The sound that asks is sent as the run's reply, which needs
        text-to-speech.
        """
        return self.tts_stream is not None

    async def _async_ask_for_command(self, conversation_id: str) -> None:
        """Say the assistant is listening, and listen again for the command.

        The satellite hears the command in a run of its own, as after a
        question it asked.
        """
        if TYPE_CHECKING:
            assert self.intent_agent is not None
        self.host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_START,
                {
                    "engine": self.intent_agent.id,
                    "language": intent_input_language(self.host.pipeline),
                    "intent_input": "",
                    "conversation_id": conversation_id,
                    "device_id": self.host.device_id,
                    "satellite_id": self.host.satellite_id,
                    "prefer_local_intents": self.host.pipeline.prefer_local_intents,
                },
            )
        )
        response = intent.IntentResponse(language=self.host.language)
        result = conversation.ConversationResult(
            response=response,
            conversation_id=conversation_id,
            continue_conversation=True,
        )
        self.host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_END,
                {"processed_locally": True, "intent_output": result.as_dict()},
            )
        )
        # A sound, the same in every language, instead of speech
        await self.text_to_speech("", override_media_path=PAUSE_PROMPT_PATH)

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
    def prepare_recognize_intent(self, session: chat_session.ChatSession) -> None:
        """Prepare recognizing an intent."""
        self._conversation_data = async_get_pipeline_conversation_data(
            self.host.hass, session
        )
        self.intent_agent, self._intent_agent_only = async_get_intent_agent(
            self.host, self._conversation_data
        )

    async def _async_prepare_intent_agents(self, agent_id: str) -> None:
        """Prepare the agents that intent recognition uses."""
        language = intent_input_language(self.host.pipeline)
        # Local intents run on the default agent before the pipeline agent.
        # Without them, loading the language intents would only cost memory.
        if (
            agent_id != conversation.HOME_ASSISTANT_AGENT
            and self.host.pipeline.prefer_local_intents
            and not self._intent_agent_only
        ):
            await conversation.async_prepare_intents(self.host.hass, language)
        await conversation.async_prepare_agent(self.host.hass, agent_id, language)

    async def recognize_intent(
        self,
        intent_input: str,
        conversation_id: str,
        conversation_extra_system_prompt: str | None,
    ) -> tuple[str, bool]:
        """Run intent recognition portion of pipeline.

        Returns (speech, all_targets_in_satellite_area).
        """
        if self.intent_agent is None or self._conversation_data is None:
            raise RuntimeError("Recognize intent was not prepared")

        input_language = intent_input_language(self.host.pipeline)

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_START,
                {
                    "engine": self.intent_agent.id,
                    "language": input_language,
                    "intent_input": intent_input,
                    "conversation_id": conversation_id,
                    "device_id": self.host.device_id,
                    "satellite_id": self.host.satellite_id,
                    "prefer_local_intents": self.host.pipeline.prefer_local_intents,
                },
            )
        )

        with convert_intent_errors():
            if self.tts_stream and self.tts_stream.supports_streaming_input:
                tts_input_stream: asyncio.Queue[str | None] | None = asyncio.Queue()
            else:
                tts_input_stream = None
            chat_log_role = None
            delta_character_count = 0
            last_assistant_content = ""

            @callback
            def chat_log_delta_listener(
                chat_log: conversation.ChatLog, delta: dict
            ) -> None:
                """Handle chat log delta."""
                if delta.get("role") == "user":
                    # Listeners only get the response
                    return

                self.host.process_event(
                    PipelineEvent(
                        PipelineEventType.INTENT_PROGRESS,
                        {
                            "chat_log_delta": delta,
                        },
                    )
                )
                if tts_input_stream is None:
                    return

                nonlocal chat_log_role, last_assistant_content

                if role := delta.get("role"):
                    chat_log_role = role

                    # Keep TTS from running a new assistant message into the
                    # previous one, for example around a tool call
                    if (
                        role == "assistant"
                        and last_assistant_content
                        and not last_assistant_content[-1].isspace()
                    ):
                        tts_input_stream.put_nowait(" ")
                        last_assistant_content = " "

                # We are only interested in assistant deltas
                if chat_log_role != "assistant":
                    return

                if content := delta.get("content"):
                    tts_input_stream.put_nowait(content)
                    last_assistant_content = content

                if self._streamed_response_text:
                    return

                nonlocal delta_character_count

                # Streamed responses are not cached. That's why we
                # only start streaming text after we have received
                # enough characters that indicates it will be a long
                # response or if we have received text, and then a
                # tool call.

                # Tool call after we already received text
                start_streaming = delta_character_count > 0 and delta.get("tool_calls")

                # Count characters in the content and test if we
                # exceed streaming threshold
                if not start_streaming and content:
                    delta_character_count += len(content)
                    start_streaming = delta_character_count > STREAM_RESPONSE_CHARS

                if not start_streaming:
                    return

                self._streamed_response_text = True

                self.host.process_event(
                    PipelineEvent(
                        PipelineEventType.INTENT_PROGRESS,
                        {
                            "tts_start_streaming": True,
                        },
                    )
                )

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

                assert self.tts_stream is not None
                self.tts_stream.async_set_message_stream(tts_input_stream_generator())

            user_input = conversation.ConversationInput(
                text=intent_input,
                context=self.host.context,
                conversation_id=conversation_id,
                device_id=self.host.device_id,
                satellite_id=self.host.satellite_id,
                language=input_language,
                agent_id=self.intent_agent.id,
                extra_system_prompt=conversation_extra_system_prompt,
            )

            with (
                chat_session.async_get_chat_session(
                    self.host.hass,
                    user_input.conversation_id,
                    context=user_input.context,
                ) as session,
                conversation.async_get_chat_log(
                    self.host.hass,
                    session,
                    user_input,
                    chat_log_delta_listener=chat_log_delta_listener,
                ) as chat_log,
            ):
                agent_id = self.intent_agent.id
                processed_locally = agent_id == conversation.HOME_ASSISTANT_AGENT
                all_targets_in_satellite_area = False
                intent_response: intent.IntentResponse | None = None
                if not processed_locally and not self._intent_agent_only:
                    # Sentence triggers override conversation agent
                    if (
                        trigger_response_text
                        := await conversation.async_handle_sentence_triggers(
                            self.host.hass, user_input, chat_log
                        )
                    ) is not None:
                        # Sentence trigger matched
                        agent_id = "sentence_trigger"
                        processed_locally = True
                        intent_response = intent.IntentResponse(
                            self.host.pipeline.conversation_language
                        )
                        intent_response.async_set_speech(trigger_response_text)

                    intent_filter: Callable[[RecognizeResult], bool] | None = None
                    # If the LLM has API access, we filter out some sentences that are
                    # interfering with LLM operation.
                    if (
                        intent_agent_state := self.host.hass.states.get(
                            self.intent_agent.id
                        )
                    ) and intent_agent_state.attributes.get(
                        EntityStateAttribute.SUPPORTED_FEATURES, 0
                    ) & conversation.ConversationEntityFeature.CONTROL:
                        intent_filter = _async_local_fallback_intent_filter

                    # Try local intents
                    if (
                        intent_response is None
                        and self.host.pipeline.prefer_local_intents
                        and (
                            intent_response := await conversation.async_handle_intents(
                                self.host.hass,
                                user_input,
                                chat_log,
                                intent_filter=intent_filter,
                            )
                        )
                    ):
                        # Local intent matched
                        agent_id = conversation.HOME_ASSISTANT_AGENT
                        processed_locally = True

                # It was already handled, create response and add to chat history
                if intent_response is not None:
                    speech: str = intent_response.speech.get("plain", {}).get(
                        "speech", ""
                    )
                    chat_log.async_add_assistant_content_without_tools(
                        conversation.AssistantContent(
                            agent_id=agent_id,
                            content=speech,
                        )
                    )
                    conversation_result = conversation.ConversationResult(
                        response=intent_response,
                        conversation_id=session.conversation_id,
                    )

                else:
                    # Fall back to pipeline conversation agent
                    try:
                        conversation_result = await conversation.async_converse(
                            hass=self.host.hass,
                            text=user_input.text,
                            conversation_id=user_input.conversation_id,
                            device_id=user_input.device_id,
                            satellite_id=user_input.satellite_id,
                            context=user_input.context,
                            language=user_input.language,
                            agent_id=user_input.agent_id,
                            extra_system_prompt=user_input.extra_system_prompt,
                        )
                    finally:
                        # Text-to-speech waits for the end of a streamed response,
                        # also when the agent fails or the run is cancelled
                        if tts_input_stream and self._streamed_response_text:
                            tts_input_stream.put_nowait(None)
                    speech = conversation_result.response.speech.get("plain", {}).get(
                        "speech", ""
                    )
                    # Agents that do not use the chat log only answer in their result.
                    if chat_log.content[-1].role == "user" and speech:
                        chat_log.async_add_assistant_content_without_tools(
                            conversation.AssistantContent(
                                agent_id=agent_id,
                                content=speech,
                            )
                        )

                if agent_id == conversation.HOME_ASSISTANT_AGENT:
                    # Check if all targeted entities were in the same area as
                    # the satellite device.
                    # If so, the satellite should respond with an acknowledge beep
                    # instead of a full response.
                    all_targets_in_satellite_area = (
                        self._get_all_targets_in_satellite_area(
                            conversation_result.response,
                            self.host.satellite_id,
                            self.host.device_id,
                        )
                    )

        _LOGGER.debug("conversation result %s", conversation_result)

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_END,
                {
                    "processed_locally": processed_locally,
                    "intent_output": conversation_result.as_dict(),
                },
            )
        )

        if conversation_result.continue_conversation:
            self._conversation_data.continue_conversation_agent = agent_id

        return (speech, all_targets_in_satellite_area)

    def _get_all_targets_in_satellite_area(
        self,
        intent_response: intent.IntentResponse,
        satellite_id: str | None,
        device_id: str | None,
    ) -> bool:
        """Return true if all targeted entities were in the same area as the device."""
        if (
            intent_response.response_type is not intent.IntentResponseType.ACTION_DONE
            or not intent_response.matched_states
        ):
            return False

        entity_registry = er.async_get(self.host.hass)
        device_registry = dr.async_get(self.host.hass)

        area_id: str | None = None

        if (
            satellite_id is not None
            and (target_entity_entry := entity_registry.async_get(satellite_id))
            is not None
        ):
            area_id = target_entity_entry.area_id
            device_id = target_entity_entry.device_id

        if area_id is None:
            if device_id is None:
                return False

            device_entry = device_registry.async_get(device_id)
            if device_entry is None:
                return False

            area_id = dr.async_get_effective_area_id(self.host.hass, device_entry)
            if area_id is None:
                return False

        for state in intent_response.matched_states:
            target_entity_entry = entity_registry.async_get(state.entity_id)
            if target_entity_entry is None:
                return False

            target_area_id = target_entity_entry.area_id
            if target_area_id is None:
                if target_entity_entry.device_id is None:
                    return False

                target_device_entry = device_registry.async_get(
                    target_entity_entry.device_id
                )
                if target_device_entry is None:
                    return False

                target_area_id = dr.async_get_effective_area_id(
                    self.host.hass, target_device_entry
                )

            if target_area_id != area_id:
                return False

        return True

    @callback
    def prepare_text_to_speech(self) -> None:
        """Prepare text-to-speech."""
        # pipeline.tts_engine can't be None or this function is not called
        self.tts_stream = async_create_tts_stream(
            self.host,
            cast(str, self.host.pipeline.tts_engine),
            self.host.pipeline.tts_language,
            self.host.pipeline.tts_voice,
        )

    async def text_to_speech(
        self, tts_input: str, override_media_path: Path | None = None
    ) -> None:
        """Run text-to-speech portion of pipeline."""
        assert self.tts_stream is not None

        async_text_to_speech(
            self.host,
            self.tts_stream,
            tts_input,
            engine=self.tts_stream.engine,
            streamed=self._streamed_response_text,
            override_media_path=override_media_path,
        )

    async def async_execute(self, request: PipelineInput) -> None:
        """Run the configured default pipeline stages."""
        try:
            await self._async_execute(request)
        finally:
            await self._audio_input.async_close_run()

    async def _async_execute(self, request: PipelineInput) -> None:
        """Run the stages."""
        current_stage: PipelineStage | None = self.host.start_stage
        stt_audio_buffer: list[EnhancedAudioChunk] = []
        stt_processed_stream: AsyncIterable[EnhancedAudioChunk] | None = None

        if request.stt_stream is not None:
            stt_processed_stream = await self._audio_input.async_open(request)
            if stt_processed_stream is None:
                # The wake word that starts the audio was refused
                self.cleanup()
                return

        if current_stage == PipelineStage.WAKE_WORD:
            # wake-word-detection
            assert stt_processed_stream is not None
            detect_result = await self.wake_word_detection(
                stt_processed_stream, stt_audio_buffer
            )
            if detect_result is None:
                # No wake word. Abort the rest of the pipeline.
                self.cleanup()
                return

            current_stage = PipelineStage.STT

        # speech-to-text
        intent_input = request.intent_input
        if current_stage == PipelineStage.STT:
            assert request.stt_metadata is not None
            assert stt_processed_stream is not None

            stt_input_stream = stt_processed_stream

            if stt_audio_buffer:
                # Send audio in the buffer first to speech-to-text,
                # then move on to stt_stream.
                # This is basically an async itertools.chain.
                async def buffer_then_audio_stream() -> AsyncGenerator[
                    EnhancedAudioChunk
                ]:
                    # Buffered audio
                    for chunk in stt_audio_buffer:
                        yield chunk

                    # Streamed audio
                    assert stt_processed_stream is not None
                    async for chunk in stt_processed_stream:
                        yield chunk

                stt_input_stream = buffer_then_audio_stream()

            intent_input = await self.speech_to_text(
                request.stt_metadata,
                stt_input_stream,
            )
            # The run ends with the command
            await self._audio_input.async_close_run()
            if intent_input is None:
                # Nobody spoke after the wake word
                if self.host.end_stage != PipelineStage.STT:
                    await self._async_ask_for_command(request.session.conversation_id)
                return
            current_stage = PipelineStage.INTENT

        if self.host.end_stage != PipelineStage.STT:
            tts_input = request.tts_input
            all_targets_in_satellite_area = False

            if current_stage == PipelineStage.INTENT:
                # intent-recognition
                assert intent_input is not None
                (
                    tts_input,
                    all_targets_in_satellite_area,
                ) = await self.recognize_intent(
                    intent_input,
                    request.session.conversation_id,
                    request.conversation_extra_system_prompt,
                )
                if all_targets_in_satellite_area or tts_input.strip():
                    current_stage = PipelineStage.TTS
                else:
                    # Skip TTS
                    current_stage = PipelineStage.END
                    if not self._streamed_response_text:
                        self.cleanup()

            if self.host.end_stage != PipelineStage.INTENT:
                # text-to-speech
                if current_stage == PipelineStage.TTS:
                    if all_targets_in_satellite_area:
                        # Use acknowledge media instead of full response
                        await self.text_to_speech(
                            tts_input or "", override_media_path=ACKNOWLEDGE_PATH
                        )
                    else:
                        assert tts_input is not None
                        await self.text_to_speech(tts_input)

    async def async_validate(self, request: PipelineInput) -> None:
        """Validate pipeline input and prepare the default stages."""
        if self.host.start_stage in (PipelineStage.WAKE_WORD, PipelineStage.STT):
            if self.host.pipeline.stt_engine is None:
                raise PipelineRunValidationError(
                    "the pipeline does not support speech-to-text"
                )
            validate_audio_input(request)
        elif self.host.start_stage == PipelineStage.INTENT:
            if request.intent_input is None:
                raise PipelineRunValidationError(
                    "intent_input is required for intent recognition"
                )
        elif self.host.start_stage == PipelineStage.TTS:
            if request.tts_input is None:
                raise PipelineRunValidationError(
                    "tts_input is required for text-to-speech"
                )
        if self.host.end_stage == PipelineStage.TTS:
            if self.host.pipeline.tts_engine is None:
                raise PipelineRunValidationError(
                    "the pipeline does not support text-to-speech"
                )

        start_stage_index = PIPELINE_STAGE_ORDER.index(self.host.start_stage)
        end_stage_index = PIPELINE_STAGE_ORDER.index(self.host.end_stage)

        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.WAKE_WORD)
            <= end_stage_index
        ):
            self.prepare_wake_word_detection()

        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.STT)
            <= end_stage_index
        ):
            assert request.stt_metadata is not None
            self.prepare_speech_to_text(request.stt_metadata)

        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.INTENT)
            <= end_stage_index
        ):
            self.prepare_recognize_intent(request.session)

        # Prepare text-to-speech last, so an invalid pipeline does not
        # create a ResultStream.
        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.TTS)
            <= end_stage_index
        ):
            self.prepare_text_to_speech()

        if self._intent_agent_only:
            # The run takes the follow-up once it is valid
            if TYPE_CHECKING:
                assert self._conversation_data is not None
            self._conversation_data.continue_conversation_agent = None
