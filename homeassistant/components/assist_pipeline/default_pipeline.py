"""Default implementation of the Assist pipeline engine."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Callable
from dataclasses import dataclass, field
import logging
from pathlib import Path
from typing import TYPE_CHECKING, cast

from homeassistant.components import conversation, media_player, stt, tts
from homeassistant.const import EntityStateAttribute
from homeassistant.core import callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import (
    chat_session,
    device_registry as dr,
    entity_registry as er,
    intent,
)

from .audio_enhancer import EnhancedAudioChunk
from .const import ACKNOWLEDGE_PATH
from .error import IntentRecognitionError, PipelineRunValidationError
from .models import (
    PIPELINE_STAGE_ORDER,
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
    async_text_to_speech,
    intent_input_language,
)

if TYPE_CHECKING:
    from hassil.recognize import RecognizeResult

    from .run import _PipelineProcessorRequest

_LOGGER = logging.getLogger(__name__)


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

    host: _PipelineController
    tts_stream: tts.ResultStream | None = field(init=False, default=None)
    _audio_input: AudioInput = field(init=False, repr=False)
    _wake_word: WakeWordDetection = field(init=False, repr=False)
    _stt: SpeechToText = field(init=False, repr=False)
    _conversation_data: PipelineConversationData | None = field(
        init=False, default=None
    )
    _intent_agent_only: bool = field(init=False, default=False)
    _response_text: ResponseTextStream | None = field(init=False, default=None)
    intent_agent: conversation.AgentInfo | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        """Initialize the stages."""
        self._audio_input = AudioInput(self.host)
        self._wake_word = WakeWordDetection(self.host)
        self._stt = SpeechToText(self.host)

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
        self._wake_word.invalidate()

    @callback
    def cleanup(self) -> None:
        """Clean up resources when a run stops early."""
        if self.tts_stream is not None:
            self.tts_stream.delete()
            self.tts_stream = None

    async def prepare_speech_to_text(self, metadata: stt.SpeechMetadata) -> None:
        """Prepare speech-to-text."""
        # pipeline.stt_engine can't be None or this function is not called
        await self._stt.async_prepare(
            metadata,
            cast(str, self.host.pipeline.stt_engine),
            self.host.pipeline.stt_language or self.host.language,
        )

    async def speech_to_text(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[EnhancedAudioChunk],
    ) -> str:
        """Run speech-to-text portion of pipeline. Returns the spoken text."""
        # Create a background task to prepare the conversation agents
        if self.intent_agent:
            self.host.hass.async_create_background_task(
                self._async_prepare_intent_agents(self.intent_agent.id),
                f"prepare conversation agent {self.intent_agent.id}",
            )

        return await self._stt.async_process(
            metadata, stream, self._audio_input.audio_run
        )

    async def prepare_recognize_intent(self, session: chat_session.ChatSession) -> None:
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

        try:
            if self.tts_stream and self.tts_stream.supports_streaming_input:
                self._response_text = ResponseTextStream(self.host, self.tts_stream)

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
                if self._response_text is not None:
                    self._response_text.async_add_delta(delta)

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
                    if self._response_text is not None:
                        self._response_text.async_end()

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

    async def prepare_text_to_speech(self) -> None:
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
            streamed=(self._response_text is not None)
            and self._response_text.streaming,
            override_media_path=override_media_path,
        )

    async def async_execute(self, request: _PipelineProcessorRequest) -> None:
        """Run the configured default pipeline stages."""
        try:
            await self._async_execute(request)
        finally:
            await self._audio_input.async_close_run()

    async def _async_execute(self, request: _PipelineProcessorRequest) -> None:
        """Run the stages."""
        current_stage: PipelineStage | None = self.host.start_stage
        stt_audio_buffer: list[EnhancedAudioChunk] = []
        stt_processed_stream: AsyncIterable[EnhancedAudioChunk] | None = None

        if request.stt_stream is not None:
            stt_processed_stream = await self._audio_input.async_open(
                request, find_command_end=True
            )
            if stt_processed_stream is None:
                # The wake word that starts the audio was refused
                self.cleanup()
                return

        if current_stage == PipelineStage.WAKE_WORD:
            # wake-word-detection
            assert stt_processed_stream is not None
            detect_result = await self._wake_word.async_detect(
                stt_processed_stream, stt_audio_buffer
            )
            if detect_result is None:
                # No wake word. Abort the rest of the pipeline.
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

    async def async_validate(self, request: _PipelineProcessorRequest) -> None:
        """Validate pipeline input and prepare the default stages."""
        if self.host.start_stage in (PipelineStage.WAKE_WORD, PipelineStage.STT):
            if self.host.pipeline.stt_engine is None:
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

        prepare_tasks = []

        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.WAKE_WORD)
            <= end_stage_index
        ):
            prepare_tasks.append(self._wake_word.async_prepare())

        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.STT)
            <= end_stage_index
        ):
            assert request.stt_metadata is not None
            prepare_tasks.append(self.prepare_speech_to_text(request.stt_metadata))

        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.INTENT)
            <= end_stage_index
        ):
            prepare_tasks.append(self.prepare_recognize_intent(request.session))

        if prepare_tasks:
            await asyncio.gather(*prepare_tasks)

        # Do TTS prepare separately so we don't create a ResultStream if the
        # pipeline is invalid.
        if (
            start_stage_index
            <= PIPELINE_STAGE_ORDER.index(PipelineStage.TTS)
            <= end_stage_index
        ):
            await self.prepare_text_to_speech()

        if self._intent_agent_only:
            # The run takes the follow-up once it is valid
            if TYPE_CHECKING:
                assert self._conversation_data is not None
            self._conversation_data.continue_conversation_agent = None
