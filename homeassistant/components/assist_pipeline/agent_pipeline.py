"""Assist pipeline processor for conversation agents that hear or speak."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import asdict, dataclass, field
import logging
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components import conversation, stt, tts
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import chat_session, intent

from .audio_enhancer import EnhancedAudioChunk
from .const import SAMPLE_CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from .error import (
    IntentRecognitionError,
    PipelineRunValidationError,
    SpeechToTextError,
    TextToSpeechError,
)
from .models import (
    PIPELINE_STAGE_ORDER,
    Pipeline,
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
from .stages import (
    AudioInput,
    PipelineConversationData,
    ResponseTextStream,
    SpeechToText,
    WakeWordDetection,
    _PipelineController,
    async_create_tts_stream,
    async_get_intent_agent,
    async_get_pipeline_conversation_data,
    async_resolve_stt_engine_language,
    async_resolve_tts_engine_language_voice,
    async_text_to_speech,
    intent_input_language,
    tts_options,
)

if TYPE_CHECKING:
    from .run import _PipelineProcessorRequest

_LOGGER = logging.getLogger(__name__)


@callback
def async_agent_replaces_engine(
    hass: HomeAssistant,
    pipeline: Pipeline,
    start_stage: PipelineStage,
    end_stage: PipelineStage,
) -> bool:
    """Return True if a run needs an engine that the pipeline leaves to its agent."""
    needs_stt = (pipeline.stt_engine is None) and (
        start_stage in (PipelineStage.WAKE_WORD, PipelineStage.STT)
    )
    needs_tts = (
        (pipeline.tts_engine is None)
        and (end_stage == PipelineStage.TTS)
        and (
            PIPELINE_STAGE_ORDER.index(start_stage)
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.INTENT)
        )
    )
    if not (needs_stt or needs_tts):
        return False

    agent_info = conversation.async_get_agent_info(
        hass, pipeline.conversation_engine or conversation.HOME_ASSISTANT_AGENT
    )
    return (agent_info is not None) and (
        (needs_stt and agent_info.supports_audio_input)
        or (needs_tts and agent_info.supports_audio_output)
    )


async def _async_until[T](
    stream: AsyncIterable[T], stop: asyncio.Event
) -> AsyncGenerator[T]:
    """Yield from the stream until it ends or stop is set, also while it waits."""
    items = aiter(stream)
    stopped = asyncio.ensure_future(stop.wait())
    next_item: asyncio.Future[T | None] | None = None
    try:
        while True:
            next_item = asyncio.ensure_future(anext(items, None))
            await asyncio.wait(
                (next_item, stopped), return_when=asyncio.FIRST_COMPLETED
            )
            if stopped.done():
                return
            if (item := next_item.result()) is None:
                return
            yield item
    finally:
        stopped.cancel()
        if (next_item is not None) and (not next_item.done()):
            next_item.cancel()
            await asyncio.wait((next_item,))
        # A source that already gave its next item waits at a yield, holding
        # what it opened
        if isinstance(items, AsyncGenerator):
            await items.aclose()


async def _async_buffer_then_stream(
    buffer: list[EnhancedAudioChunk], stream: AsyncIterable[EnhancedAudioChunk]
) -> AsyncGenerator[EnhancedAudioChunk]:
    """Yield the buffered audio, then the streamed audio."""
    for chunk in buffer:
        yield chunk
    async for chunk in stream:
        yield chunk


@dataclass
class _AgentPipelineProcessor:
    """Process a run in which the conversation agent hears or speaks.

    The agent hears the user when the pipeline has no speech-to-text engine,
    and speaks its response when the pipeline has no text-to-speech engine.
    """

    host: _PipelineController
    tts_stream: tts.ResultStream | None = field(init=False, default=None)
    intent_agent: conversation.AgentInfo | None = field(init=False, default=None)
    _audio_input: AudioInput = field(init=False, repr=False)
    _wake_word: WakeWordDetection = field(init=False, repr=False)
    _stt: SpeechToText | None = field(init=False, default=None, repr=False)
    """Speech-to-text with an engine, unless the agent hears the user."""
    _conversation_data: PipelineConversationData | None = field(
        init=False, default=None
    )
    _follow_up: bool = field(init=False, default=False)
    """True if the agent continues a conversation it asked to follow up on."""
    _agent_hears: bool = field(init=False, default=False)
    """True if the agent receives the spoken audio instead of speech-to-text."""
    _agent_speaks: bool = field(init=False, default=False)
    """True if the agent provides the response audio instead of text-to-speech."""
    _agent_audio: conversation.ConversationAudioInput | None = field(
        init=False, default=None
    )
    """Spoken audio of the user for the agent, once the run listens."""
    _last_audio_timestamp_ms: int | None = field(init=False, default=None)
    _pending_intent_start: dict[str, Any] | None = field(init=False, default=None)
    """Data of the start of intent recognition, held back while the agent listens."""
    _agent_transcript: str | None = field(init=False, default=None)
    """Transcript of the spoken audio, once the agent added it."""
    _listening_ended: asyncio.Event = field(init=False, default_factory=asyncio.Event)
    _response_audio_set: bool = field(init=False, default=False)
    _response_text: ResponseTextStream | None = field(init=False, default=None)
    _stopped_early: asyncio.Event = field(init=False, default_factory=asyncio.Event)
    """Set when the run stops early, which also ends the audio of the agent."""

    def __post_init__(self) -> None:
        """Initialize the stages."""
        self._audio_input = AudioInput(self.host)
        self._wake_word = WakeWordDetection(self.host)

    @property
    def response_audio(self) -> tts.ResultStream | None:
        """Return the response audio stream."""
        return self.tts_stream

    @property
    def supports_streaming_response(self) -> bool | None:
        """Return whether response audio can be streamed."""
        if self.tts_stream is None:
            return None
        if self._agent_speaks:
            return True
        if not self.tts_stream.supports_streaming_input:
            return False
        if self.intent_agent is None:
            return None
        return self.intent_agent.supports_streaming

    @callback
    def invalidate(self) -> None:
        """Invalidate this processor's active input."""
        self._wake_word.invalidate()

    @callback
    def cleanup(self) -> None:
        """Clean up resources when a run stops early."""
        self._stopped_early.set()
        if self.tts_stream is not None:
            self.tts_stream.delete()
            self.tts_stream = None

    async def async_validate(self, request: _PipelineProcessorRequest) -> None:
        """Validate the run input and prepare its stages."""
        start_stage_index = PIPELINE_STAGE_ORDER.index(self.host.start_stage)
        end_stage_index = PIPELINE_STAGE_ORDER.index(self.host.end_stage)

        # Whether the agent hears or speaks depends on the agent of the run
        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.INTENT)
            <= end_stage_index
        ):
            self._conversation_data = async_get_pipeline_conversation_data(
                self.host.hass, request.session
            )
            self.intent_agent, self._follow_up = async_get_intent_agent(
                self.host, self._conversation_data
            )

        stt_settings: tuple[str, str] | None = None
        if self.host.start_stage in (PipelineStage.WAKE_WORD, PipelineStage.STT):
            stt_settings = self._speech_to_text_settings()
            if request.stt_metadata is None:
                raise PipelineRunValidationError(
                    "stt_metadata is required for speech-to-text"
                )
            if request.stt_stream is None:
                raise PipelineRunValidationError(
                    "stt_stream is required for speech-to-text"
                )
            if (request.wake_word_audio_ms is not None) and (
                request.wake_word_phrase is None
            ):
                raise PipelineRunValidationError(
                    "wake_word_phrase is required with wake_word_audio_ms"
                )
        elif self.host.start_stage == PipelineStage.INTENT:
            if request.intent_input is None:
                raise PipelineRunValidationError(
                    "intent_input is required for intent recognition"
                )
        if self.host.end_stage == PipelineStage.TTS:
            self._validate_text_to_speech()

        prepare_tasks = []
        if self.host.start_stage == PipelineStage.WAKE_WORD:
            prepare_tasks.append(self._wake_word.async_prepare())
        if (stt_settings is not None) and (
            end_stage_index >= PIPELINE_STAGE_ORDER.index(PipelineStage.STT)
        ):
            if TYPE_CHECKING:
                assert request.stt_metadata is not None
            self._stt = SpeechToText(self.host)
            prepare_tasks.append(
                self._stt.async_prepare(request.stt_metadata, *stt_settings)
            )
        if prepare_tasks:
            await asyncio.gather(*prepare_tasks)

        # Separately, so an invalid run creates no ResultStream
        if self.host.end_stage == PipelineStage.TTS:
            self._prepare_text_to_speech()

        if self._follow_up:
            # The run takes the follow-up once it is valid
            if TYPE_CHECKING:
                assert self._conversation_data is not None
            self._conversation_data.continue_conversation_agent = None

    @callback
    def _speech_to_text_settings(self) -> tuple[str, str] | None:
        """Return the speech-to-text engine and language, or None if the agent hears."""
        if (engine := self.host.pipeline.stt_engine) is not None:
            return (engine, self.host.pipeline.stt_language or self.host.language)
        if (self.intent_agent is not None) and self.intent_agent.supports_audio_input:
            self._agent_hears = True
            return None
        # Runs for a transcript only, like the answer to a question of a
        # satellite, have no agent that can hear the user
        if (self.host.end_stage == PipelineStage.STT) and (
            default_stt := async_resolve_stt_engine_language(
                self.host.hass, self.host.language
            )
        ):
            return default_stt
        raise PipelineRunValidationError("the pipeline does not support speech-to-text")

    @callback
    def _validate_text_to_speech(self) -> None:
        """Check the response of the run can be spoken."""
        if self.host.pipeline.tts_engine is not None:
            return
        if (self.intent_agent is not None) and self.intent_agent.supports_audio_output:
            self._agent_speaks = True
            return
        raise PipelineRunValidationError("the pipeline does not support text-to-speech")

    @callback
    def _prepare_text_to_speech(self) -> None:
        """Create the stream of the response audio."""
        if not self._agent_speaks:
            # Validation checked the pipeline has an engine
            self.tts_stream = async_create_tts_stream(
                self.host,
                cast(str, self.host.pipeline.tts_engine),
                self.host.pipeline.tts_language,
                self.host.pipeline.tts_voice,
            )
            return

        # Replies without audio from the agent use the default engine, if any
        if tts_settings := async_resolve_tts_engine_language_voice(
            self.host.hass, self.host.language
        ):
            self.tts_stream = async_create_tts_stream(self.host, *tts_settings)
            return

        # Only the agent can speak the response
        options = tts_options(self.host, None)
        try:
            self.tts_stream = tts.async_create_audio_stream(
                self.host.hass, options=options
            )
        except HomeAssistantError as err:
            raise TextToSpeechError(
                code="tts-not-supported",
                message=f"Response audio does not support options {options}: {err}",
            ) from err

    async def async_execute(self, request: _PipelineProcessorRequest) -> None:
        """Run the stages of the run."""
        try:
            await self._async_execute(request)
        finally:
            await self._audio_input.async_close_run()

    async def _async_execute(self, request: _PipelineProcessorRequest) -> None:
        """Run the stages."""
        current_stage = self.host.start_stage
        stt_audio_buffer: list[EnhancedAudioChunk] = []
        audio_stream: AsyncIterable[EnhancedAudioChunk] | None = None

        if request.stt_stream is not None:
            # The agent finds the end of the command itself
            audio_stream = await self._audio_input.async_open(
                request, find_command_end=not self._agent_hears
            )
            if audio_stream is None:
                # The wake word that starts the audio was refused
                self.cleanup()
                return

        if current_stage == PipelineStage.WAKE_WORD:
            if TYPE_CHECKING:
                assert audio_stream is not None
            if (
                await self._wake_word.async_detect(audio_stream, stt_audio_buffer)
            ) is None:
                # No wake word. Abort the rest of the pipeline.
                return
            current_stage = PipelineStage.STT

        intent_input = request.intent_input
        if current_stage == PipelineStage.STT:
            if TYPE_CHECKING:
                assert request.stt_metadata is not None
                assert audio_stream is not None
            if stt_audio_buffer:
                audio_stream = _async_buffer_then_stream(stt_audio_buffer, audio_stream)
            if self._agent_hears:
                self._agent_audio = self._async_start_agent_audio_input(
                    request.stt_metadata, audio_stream
                )
            else:
                intent_input = await self._async_speech_to_text(
                    request.stt_metadata, audio_stream
                )
                # The run ends with the command
                await self._audio_input.async_close_run()

        if self.host.end_stage == PipelineStage.STT:
            return

        tts_input = await self._async_recognize_intent(
            intent_input,
            request.session.conversation_id,
            request.conversation_extra_system_prompt,
        )

        if (self.host.end_stage == PipelineStage.TTS) and self._has_spoken_response(
            tts_input
        ):
            self._async_text_to_speech(tts_input)

    async def _async_speech_to_text(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[EnhancedAudioChunk],
    ) -> str:
        """Transcribe the voice command with the engine. Returns the spoken text."""
        if TYPE_CHECKING:
            assert self._stt is not None
        if self.intent_agent is not None:
            self.host.hass.async_create_background_task(
                conversation.async_prepare_agent(
                    self.host.hass,
                    self.intent_agent.id,
                    intent_input_language(self.host.pipeline),
                ),
                f"prepare conversation agent {self.intent_agent.id}",
            )
        return await self._stt.async_process(
            metadata, stream, self._audio_input.audio_run
        )

    @callback
    def _async_start_agent_audio_input(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[EnhancedAudioChunk],
    ) -> conversation.ConversationAudioInput:
        """Start sending the spoken audio to the conversation agent.

        The agent finds the end of the voice command itself, so the audio goes
        on until the input ends.
        """
        if TYPE_CHECKING:
            assert self.intent_agent is not None

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.STT_START,
                {"engine": self.intent_agent.id, "metadata": asdict(metadata)},
            )
        )
        self.host.start_debug_recording(f"01_stt-{self.intent_agent.id}")

        async def agent_audio_stream() -> AsyncGenerator[bytes]:
            # Satellites stop sending audio when listening ends, so a read
            # that waits for more must end with it
            async for chunk in _async_until(stream, self._listening_ended):
                self.host.capture_audio(chunk.audio)
                self._last_audio_timestamp_ms = chunk.timestamp_ms
                yield chunk.audio

        return conversation.ConversationAudioInput(
            pcm_format=tts.PcmFormat(
                sample_rate=SAMPLE_RATE,
                sample_width=SAMPLE_WIDTH,
                channels=SAMPLE_CHANNELS,
            ),
            stream=agent_audio_stream(),
            async_end_input=self._async_end_agent_input,
        )

    @callback
    def _async_end_agent_input(self) -> None:
        """End the spoken input of the agent and start intent recognition, once."""
        if (intent_start := self._pending_intent_start) is None:
            return

        self._pending_intent_start = None
        self._listening_ended.set()
        # Even if the agent never reads its audio again
        self.host.hass.async_create_task(
            self._audio_input.async_close_run(), "close the audio run of the agent"
        )
        # Satellites stop listening here
        self.host.process_event(
            PipelineEvent(
                PipelineEventType.STT_VAD_END,
                {"timestamp": self._last_audio_timestamp_ms or 0},
            )
        )
        if self._agent_transcript is not None:
            self._async_send_stt_end(self._agent_transcript)
        self.host.process_event(
            PipelineEvent(PipelineEventType.INTENT_START, intent_start)
        )
        if self._response_audio_set:
            # The agent set its response audio while it listened
            self._async_start_streaming_response_audio()

    @callback
    def _async_agent_transcript(self, transcript: str) -> None:
        """Send the transcript of the spoken audio, once its input ended."""
        if self._agent_transcript is not None:
            return

        self._agent_transcript = transcript
        if self._pending_intent_start is None:
            self._async_send_stt_end(transcript)

    @callback
    def _async_send_stt_end(self, transcript: str) -> None:
        """Send STT_END with the transcript of the agent."""
        self.host.process_event(
            PipelineEvent(
                PipelineEventType.STT_END, {"stt_output": {"text": transcript}}
            )
        )

    @callback
    def async_set_audio_stream(
        self, pcm_format: tts.PcmFormat, audio_stream: AsyncGenerator[bytes]
    ) -> None:
        """Play the spoken response of the conversation agent.

        With audio input, the first audio ends the input if it is still open.
        """
        if self._response_audio_set:
            raise RuntimeError("The response audio of this turn is already set")

        if TYPE_CHECKING:
            assert self.tts_stream is not None
        self._response_audio_set = True
        self.tts_stream.async_set_audio_stream(
            pcm_format,
            # Its audio would otherwise outlive a cancelled run
            _async_until(self._async_end_input_with(audio_stream), self._stopped_early),
        )
        if self._pending_intent_start is None:
            self._async_start_streaming_response_audio()

    async def _async_end_input_with(
        self, audio_stream: AsyncGenerator[bytes]
    ) -> AsyncGenerator[bytes]:
        """Yield the response audio, ending the spoken input at its first chunk."""
        try:
            async for chunk in audio_stream:
                self._async_end_agent_input()
                yield chunk
        finally:
            await audio_stream.aclose()

    @callback
    def _async_start_streaming_response_audio(self) -> None:
        """Tell satellites to play the response audio of the agent."""
        self.host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_PROGRESS,
                {"tts_start_streaming": True},
            )
        )

    async def _async_recognize_intent(
        self,
        intent_input: str | None,
        conversation_id: str,
        conversation_extra_system_prompt: str | None,
    ) -> str:
        """Run intent recognition with the agent. Returns the response text.

        The agent gets either the text or the spoken audio. Local intents and
        sentence triggers don't answer: they have no text before the agent
        hears the user, nor the voice of an agent that speaks.
        """
        if TYPE_CHECKING:
            assert self.intent_agent is not None
            assert self._conversation_data is not None

        input_language = intent_input_language(self.host.pipeline)
        intent_start: dict[str, Any] = {
            "engine": self.intent_agent.id,
            "language": input_language,
            "intent_input": intent_input,
            "conversation_id": conversation_id,
            "device_id": self.host.device_id,
            "satellite_id": self.host.satellite_id,
            "prefer_local_intents": self.host.pipeline.prefer_local_intents,
        }
        if self._agent_audio is None:
            self.host.process_event(
                PipelineEvent(PipelineEventType.INTENT_START, intent_start)
            )
        else:
            # Satellites keep listening until the agent has heard the user
            self._pending_intent_start = intent_start

        # The audio of an agent that speaks replaces any speech of its text
        if (
            (self.tts_stream is not None)
            and (not self._agent_speaks)
            and self.tts_stream.supports_streaming_input
        ):
            self._response_text = ResponseTextStream(self.host, self.tts_stream)

        @callback
        def chat_log_delta_listener(
            chat_log: conversation.ChatLog, delta: dict
        ) -> None:
            """Handle chat log delta."""
            if delta.get("role") == "user":
                # Listeners get the transcript of spoken audio in stt-end
                if self._agent_audio is not None:
                    self._async_agent_transcript(delta["content"])
                return

            self.host.process_event(
                PipelineEvent(
                    PipelineEventType.INTENT_PROGRESS, {"chat_log_delta": delta}
                )
            )
            if self._response_text is not None:
                self._response_text.async_add_delta(delta)

        user_input = conversation.ConversationInput(
            text=intent_input or "",
            context=self.host.context,
            conversation_id=conversation_id,
            device_id=self.host.device_id,
            satellite_id=self.host.satellite_id,
            language=input_language,
            agent_id=self.intent_agent.id,
            extra_system_prompt=conversation_extra_system_prompt,
            audio=self._agent_audio,
            audio_output=self if self._agent_speaks else None,
        )

        try:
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
                    audio=user_input.audio,
                    audio_output=user_input.audio_output,
                )
                speech: str = conversation_result.response.speech.get("plain", {}).get(
                    "speech", ""
                )
                # Agents that do not use the chat log only answer in their result.
                if chat_log.content[-1].role == "user" and speech:
                    chat_log.async_add_assistant_content_without_tools(
                        conversation.AssistantContent(
                            agent_id=self.intent_agent.id,
                            content=speech,
                        )
                    )
                if self._response_text is not None:
                    self._response_text.async_end()
        except conversation.ConversationBusyError as src_error:
            raise IntentRecognitionError(
                code="intent-busy",
                message=str(src_error),
            ) from src_error
        except Unauthorized as src_error:
            raise IntentRecognitionError(
                code="intent-unauthorized",
                message="Not allowed to continue this conversation",
            ) from src_error
        except Exception as src_error:
            _LOGGER.exception("Unexpected error during intent recognition")
            raise IntentRecognitionError(
                code="intent-failed",
                message="Unexpected error during intent recognition",
            ) from src_error
        finally:
            # For an agent that returns or fails while the input is open
            self._async_end_agent_input()

        if (
            (self._agent_audio is not None)
            and (self._agent_transcript is None)
            # An agent that failed before hearing the user has an error to speak
            and (
                conversation_result.response.response_type
                is not intent.IntentResponseType.ERROR
            )
        ):
            raise SpeechToTextError(
                code="stt-no-text-recognized", message="No text recognized"
            )

        _LOGGER.debug("conversation result %s", conversation_result)

        self.host.process_event(
            PipelineEvent(
                PipelineEventType.INTENT_END,
                {
                    "processed_locally": False,
                    "intent_output": conversation_result.as_dict(),
                },
            )
        )

        if conversation_result.continue_conversation:
            self._conversation_data.continue_conversation_agent = self.intent_agent.id

        return speech

    def _has_spoken_response(self, tts_input: str) -> bool:
        """Return True if the response of intent recognition can be spoken."""
        if self._response_audio_set:
            return True
        if TYPE_CHECKING:
            assert self.tts_stream is not None
        if self.tts_stream.engine is None:
            # Without an engine, only the agent could speak the response
            return False
        return bool(tts_input.strip())

    @callback
    def _async_text_to_speech(self, tts_input: str) -> None:
        """Run the text-to-speech portion of the run."""
        if TYPE_CHECKING:
            assert self.tts_stream is not None
            assert self.intent_agent is not None

        async_text_to_speech(
            self.host,
            self.tts_stream,
            tts_input,
            # Like for speech-to-text, the agent is the engine of its own audio
            engine=(
                self.intent_agent.id
                if self._response_audio_set
                else self.tts_stream.engine
            ),
            streamed=self._response_audio_set
            or ((self._response_text is not None) and self._response_text.streaming),
        )
