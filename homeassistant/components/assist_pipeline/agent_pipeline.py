"""Assist pipeline processor for conversation agents that hear and speak."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import asdict, dataclass, field
import logging
from typing import TYPE_CHECKING, Any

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
from .models import Pipeline, PipelineEvent, PipelineEventType, PipelineStage
from .stages import (
    AudioInput,
    PipelineConversationData,
    _PipelineController,
    async_create_tts_stream,
    async_get_intent_agent,
    async_get_pipeline_conversation_data,
    async_resolve_tts_engine_language_voice,
    async_text_to_speech,
    intent_input_language,
    tts_options,
)

if TYPE_CHECKING:
    from .run import _PipelineProcessorRequest

_LOGGER = logging.getLogger(__name__)


@callback
def async_agent_hears_or_speaks(
    hass: HomeAssistant,
    pipeline: Pipeline,
    start_stage: PipelineStage,
    end_stage: PipelineStage,
) -> bool:
    """Return True if the agent of the pipeline hears or speaks in a run.

    The pipeline of an agent that hears and speaks has neither a
    speech-to-text nor a text-to-speech engine.
    """
    if (pipeline.stt_engine is not None) or (pipeline.tts_engine is not None):
        return False
    hears = (start_stage == PipelineStage.STT) and (end_stage != PipelineStage.STT)
    speaks = (start_stage in (PipelineStage.STT, PipelineStage.INTENT)) and (
        end_stage == PipelineStage.TTS
    )
    if not (hears or speaks):
        return False

    agent_info = conversation.async_get_agent_info(
        hass, pipeline.conversation_engine or conversation.HOME_ASSISTANT_AGENT
    )
    return (
        (agent_info is not None)
        and agent_info.supports_audio_input
        and agent_info.supports_audio_output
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


@dataclass
class _AgentPipelineProcessor:
    """Process a run in which the conversation agent hears or speaks.

    The agent hears the user in runs that start with speech-to-text, and
    speaks its response in runs that end with text-to-speech.
    """

    host: _PipelineController
    tts_stream: tts.ResultStream | None = field(init=False, default=None)
    intent_agent: conversation.AgentInfo | None = field(init=False, default=None)
    _audio_input: AudioInput = field(init=False, repr=False)
    _conversation_data: PipelineConversationData | None = field(
        init=False, default=None
    )
    _follow_up: bool = field(init=False, default=False)
    """True if the agent continues a conversation it asked to follow up on."""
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
    _stopped_early: asyncio.Event = field(init=False, default_factory=asyncio.Event)
    """Set when the run stops early, which also ends the audio of the agent."""

    def __post_init__(self) -> None:
        """Initialize audio processing."""
        self._audio_input = AudioInput(self.host)

    @property
    def response_audio(self) -> tts.ResultStream | None:
        """Return the response audio stream."""
        return self.tts_stream

    @property
    def supports_streaming_response(self) -> bool | None:
        """Return whether response audio can be streamed."""
        return True if self.tts_stream is not None else None

    @callback
    def invalidate(self) -> None:
        """Invalidate this processor's active input.

        A run of one command has nothing to stop when its pipeline changes.
        """

    @callback
    def cleanup(self) -> None:
        """Clean up resources when a run stops early."""
        self._stopped_early.set()
        if self.tts_stream is not None:
            self.tts_stream.delete()
            self.tts_stream = None

    async def async_validate(self, request: _PipelineProcessorRequest) -> None:
        """Validate the run input and prepare the response audio."""
        self._conversation_data = async_get_pipeline_conversation_data(
            self.host.hass, request.session
        )
        # The agent that asked for a follow-up may not be the one of the pipeline
        self.intent_agent, self._follow_up = async_get_intent_agent(
            self.host, self._conversation_data
        )

        if self.host.start_stage == PipelineStage.STT:
            if not self.intent_agent.supports_audio_input:
                raise PipelineRunValidationError(
                    "the pipeline does not support speech-to-text"
                )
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
        elif request.intent_input is None:
            raise PipelineRunValidationError(
                "intent_input is required for intent recognition"
            )

        if self.host.end_stage == PipelineStage.TTS:
            if not self.intent_agent.supports_audio_output:
                raise PipelineRunValidationError(
                    "the pipeline does not support text-to-speech"
                )
            # Last, so an invalid run creates no ResultStream
            self._create_response_audio()

        if self._follow_up:
            # The run takes the follow-up once it is valid
            self._conversation_data.continue_conversation_agent = None

    @callback
    def _create_response_audio(self) -> None:
        """Create the stream of the response audio."""
        # A reply without audio from the agent, such as an error, is spoken
        # with the default engine, if there is one
        if tts_settings := async_resolve_tts_engine_language_voice(
            self.host.hass, self.host.language
        ):
            self.tts_stream = async_create_tts_stream(self.host, *tts_settings)
            return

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
        if self.host.start_stage == PipelineStage.STT:
            if TYPE_CHECKING:
                assert request.stt_metadata is not None
            # The agent finds the end of the command itself
            audio_stream = await self._audio_input.async_open(
                request, find_command_end=False
            )
            if audio_stream is None:
                # The wake word that starts the audio was refused
                self.cleanup()
                return
            self._agent_audio = self._async_start_agent_audio_input(
                request.stt_metadata, audio_stream
            )

        response_text = await self._async_recognize_intent(
            request.intent_input,
            request.session.conversation_id,
            request.conversation_extra_system_prompt,
        )

        if self.tts_stream is not None:
            self._async_text_to_speech(response_text)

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
        hears the user, nor the voice of the agent.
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
            audio_output=self if self.tts_stream is not None else None,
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

    @callback
    def _async_text_to_speech(self, response_text: str) -> None:
        """Speak the response, with the audio of the agent if it has any."""
        if TYPE_CHECKING:
            assert self.tts_stream is not None
            assert self.intent_agent is not None

        if self._response_audio_set:
            # Like for speech-to-text, the agent is the engine of its own audio
            engine = self.intent_agent.id
        elif (self.tts_stream.engine is not None) and response_text.strip():
            engine = self.tts_stream.engine
        else:
            # Without an engine, only the agent could speak the response
            return

        async_text_to_speech(
            self.host,
            self.tts_stream,
            response_text,
            engine=engine,
            streamed=self._response_audio_set,
        )
