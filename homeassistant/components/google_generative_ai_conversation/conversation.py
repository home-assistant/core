"""Conversation support for the Google Generative AI Conversation integration."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AsyncExitStack, suppress
from typing import TYPE_CHECKING, Literal, override

from google.genai.errors import APIError
from google.genai.live import AsyncSession
from google.genai.types import (
    AudioTranscriptionConfig,
    Blob,
    Content,
    ContentDict,
    FunctionResponse,
    LiveConnectConfig,
    LiveServerMessage,
    Modality,
    Part,
    PrebuiltVoiceConfig,
    SpeechConfig,
    UsageMetadata,
    VoiceActivityType,
    VoiceConfig,
)
from websockets.exceptions import WebSocketException

from homeassistant.components import conversation, tts
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_LLM_HASS_API, CONF_PROMPT, MATCH_ALL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent, llm
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.ulid import ulid_now

from . import GoogleGenerativeAIConfigEntry
from .const import CONF_VOICE, DOMAIN, LIVE_MODEL, LOGGER, TIMEOUT_MILLIS
from .entity import (
    ERROR_GETTING_RESPONSE,
    MAX_TOOL_ITERATIONS,
    GoogleGenerativeAILLMBaseEntity,
    TokenUsage,
    _format_tool,
    _validate_tool_results,
)

# The Live API speaks 24 kHz 16-bit mono PCM
LIVE_OUTPUT_FORMAT = tts.PcmFormat(sample_rate=24000, sample_width=2, channels=1)

# Google recommends chunks of 20 to 40 ms; the pipeline sends 10 ms
MS_PER_AUDIO_CHUNK = 40

# Seconds to wait for the user to start talking
NO_SPEECH_TIMEOUT = 8

# Seconds the user can talk; the model sends nothing while it listens
COMMAND_TIMEOUT = 60

# Seconds to wait for each message of the response of the model
RESPONSE_TIMEOUT = 15

# The transcript of the user can arrive in pieces; one that ends like this is
# complete
SENTENCE_ENDS = (".", "?", "!", "。", "？", "！")


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GoogleGenerativeAIConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up conversation entities."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type == "conversation":
            async_add_entities(
                [GoogleGenerativeAIConversationEntity(config_entry, subentry)],
                config_subentry_id=subentry.subentry_id,
            )
        elif subentry.subentry_type == "live":
            async_add_entities(
                [GoogleGenerativeAILiveConversationEntity(config_entry, subentry)],
                config_subentry_id=subentry.subentry_id,
            )


class GoogleGenerativeAIConversationEntity(
    conversation.ConversationEntity,
    conversation.AbstractConversationAgent,
    GoogleGenerativeAILLMBaseEntity,
):
    """Google Generative AI conversation agent."""

    _attr_supports_streaming = True

    def __init__(
        self, entry: GoogleGenerativeAIConfigEntry, subentry: ConfigSubentry
    ) -> None:
        """Initialize the agent."""
        super().__init__(entry, subentry)
        if self.subentry.data.get(CONF_LLM_HASS_API):
            self._attr_supported_features = (
                conversation.ConversationEntityFeature.CONTROL
            )

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Return a list of supported languages."""
        return MATCH_ALL

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to Home Assistant."""
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """When entity will be removed from Home Assistant."""
        conversation.async_unset_agent(self.hass, self.entry)
        await super().async_will_remove_from_hass()

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Call the API."""
        options = self.subentry.data

        try:
            await chat_log.async_provide_llm_data(
                user_input.as_llm_context(DOMAIN),
                options.get(CONF_LLM_HASS_API),
                options.get(CONF_PROMPT),
                user_input.extra_system_prompt,
            )
        except conversation.ConverseError as err:
            return err.as_conversation_result()

        await self._async_handle_chat_log(chat_log)

        return conversation.async_get_result_from_chat_log(user_input, chat_log)


class GoogleGenerativeAILiveConversationEntity(
    conversation.ConversationEntity, GoogleGenerativeAILLMBaseEntity
):
    """Google Generative AI agent that hears and speaks with the Live API."""

    _attr_supports_streaming = True

    def __init__(
        self, entry: GoogleGenerativeAIConfigEntry, subentry: ConfigSubentry
    ) -> None:
        """Initialize the agent."""
        super().__init__(entry, subentry, LIVE_MODEL)
        self._attr_supported_features = (
            conversation.ConversationEntityFeature.AUDIO_INPUT
            | conversation.ConversationEntityFeature.AUDIO_OUTPUT
        )
        if self.subentry.data.get(CONF_LLM_HASS_API):
            self._attr_supported_features |= (
                conversation.ConversationEntityFeature.CONTROL
            )

    @property
    @override
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Return a list of supported languages."""
        return MATCH_ALL

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Respond to the text or the spoken audio of the user."""
        options = self.subentry.data

        try:
            await chat_log.async_provide_llm_data(
                user_input.as_llm_context(DOMAIN),
                options.get(CONF_LLM_HASS_API),
                options.get(CONF_PROMPT),
                user_input.extra_system_prompt,
            )
        except conversation.ConverseError as err:
            return err.as_conversation_result()

        content_count = len(chat_log.content)
        turn = _LiveTurn(
            self.hass,
            chat_log,
            self.entity_id,
            user_input,
            self._async_report_usage,
        )
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(TIMEOUT_MILLIS / 1000):
                    session = await stack.enter_async_context(
                        self._genai_client.aio.live.connect(
                            model=LIVE_MODEL,
                            config=self._create_live_config(chat_log),
                        )
                    )
            except (APIError, OSError, WebSocketException) as err:
                # pylint: disable-next=home-assistant-log-and-raise
                LOGGER.error("Error connecting to the Live API: %r", err)
                raise HomeAssistantError(ERROR_GETTING_RESPONSE) from err

            try:
                await turn.async_run(session)
            except (APIError, TimeoutError, WebSocketException) as err:
                # pylint: disable-next=home-assistant-log-and-raise
                LOGGER.error("Error in the Live session: %r", err)
                raise HomeAssistantError(ERROR_GETTING_RESPONSE) from err

        if user_input.audio is not None and len(chat_log.content) == content_count:
            # The model heard no command. Without a transcript the pipeline
            # reports that no text was recognized
            return conversation.ConversationResult(
                response=intent.IntentResponse(language=user_input.language),
                conversation_id=chat_log.conversation_id,
            )

        return conversation.async_get_result_from_chat_log(user_input, chat_log)

    def _create_live_config(self, chat_log: conversation.ChatLog) -> LiveConnectConfig:
        """Create the configuration of a Live session."""
        config = LiveConnectConfig(
            # Native audio models only respond with audio; the text of the
            # response is the transcription of their speech
            response_modalities=[Modality.AUDIO],
            input_audio_transcription=AudioTranscriptionConfig(),
            output_audio_transcription=AudioTranscriptionConfig(),
            speech_config=SpeechConfig(
                voice_config=VoiceConfig(
                    prebuilt_voice_config=PrebuiltVoiceConfig(
                        voice_name=self.subentry.data[CONF_VOICE]
                    )
                )
            ),
        )
        if isinstance(prompt := chat_log.content[0], conversation.SystemContent):
            config.system_instruction = prompt.content
        if chat_log.llm_api:
            config.tools = [
                _format_tool(tool, chat_log.llm_api.custom_serializer)
                for tool in chat_log.llm_api.tools
            ]
        return config


class _ResponseAudio:
    """Spoken response of the model, as one audio stream for the whole turn."""

    def __init__(self, audio_output: conversation.ConversationAudioOutput) -> None:
        """Initialize the response audio."""
        self._audio_output = audio_output
        self._chunks: asyncio.Queue[bytes | None] | None = None
        self._finished = False

    @callback
    def async_add(self, chunk: bytes) -> None:
        """Add a chunk of the spoken response."""
        if self._finished:
            return
        if self._chunks is None:
            self._chunks = asyncio.Queue()
            self._audio_output.async_set_response_audio_stream(
                LIVE_OUTPUT_FORMAT, self._async_stream()
            )
        self._chunks.put_nowait(chunk)

    @callback
    def async_finish(self) -> None:
        """End the spoken response."""
        if self._finished:
            return
        self._finished = True
        if self._chunks is not None:
            self._chunks.put_nowait(None)

    async def _async_stream(self) -> AsyncGenerator[bytes]:
        """Yield the spoken response."""
        if TYPE_CHECKING:
            assert self._chunks is not None
        while (chunk := await self._chunks.get()) is not None:
            yield chunk


class _LiveTurn:
    """One turn of a conversation in a Live session."""

    def __init__(
        self,
        hass: HomeAssistant,
        chat_log: conversation.ChatLog,
        agent_id: str,
        user_input: conversation.ConversationInput,
        usage_callback: Callable[[TokenUsage], None] | None = None,
    ) -> None:
        """Initialize the turn."""
        self._hass = hass
        self._chat_log = chat_log
        self._agent_id = agent_id
        self._user_input = user_input
        self._usage_callback = usage_callback
        self._response_audio: _ResponseAudio | None = None
        if user_input.audio_output is not None:
            self._response_audio = _ResponseAudio(user_input.audio_output)
        self._speech_started = False
        self._input_ended = False
        self._responding = False
        self._transcript = ""
        self._transcript_added = False

    async def async_run(self, session: AsyncSession) -> None:
        """Send the input of the user and add the response to the chat log."""
        sender: asyncio.Task[None] | None = None
        try:
            if (audio := self._user_input.audio) is not None:
                if history := _history_turns(self._chat_log.content[1:]):
                    await session.send_client_content(
                        turns=history, turn_complete=False
                    )
                sender = self._hass.async_create_task(
                    self._async_send_audio(session, audio),
                    "google_generative_ai_live_audio",
                )
            else:
                await session.send_client_content(
                    turns=_history_turns(self._chat_log.content[1:]),
                    turn_complete=True,
                )

            for _iteration in range(MAX_TOOL_ITERATIONS):
                tool_results = [
                    content
                    async for content in self._chat_log.async_add_delta_content_stream(
                        self._agent_id, self._async_receive_step(session)
                    )
                    if isinstance(content, conversation.ToolResultContent)
                ]
                if not tool_results:
                    break
                await session.send_tool_response(
                    function_responses=[
                        FunctionResponse(
                            id=result.tool_call_id,
                            name=result.tool_name,
                            response=_validate_tool_results(
                                {
                                    "data": result.result.data,
                                    "error": result.result.error,
                                }
                            ),
                        )
                        for result in tool_results
                    ]
                )
        finally:
            if self._response_audio is not None:
                self._response_audio.async_finish()
            if sender is not None:
                sender.cancel()
                # A broken connection also ends the receiving side, which raises
                with suppress(asyncio.CancelledError, APIError, WebSocketException):
                    await sender
            self._async_add_transcript()

    async def _async_send_audio(
        self, session: AsyncSession, audio: conversation.ConversationAudioInput
    ) -> None:
        """Send the spoken audio of the user until the input ends."""
        pcm_format = audio.pcm_format
        mime_type = f"audio/pcm;rate={pcm_format.sample_rate}"
        bytes_per_chunk = (
            pcm_format.sample_rate
            * pcm_format.sample_width
            * pcm_format.channels
            * MS_PER_AUDIO_CHUNK
            // 1000
        )
        buffer = bytearray()
        async for chunk in audio.stream:
            buffer += chunk
            while len(buffer) >= bytes_per_chunk:
                await session.send_realtime_input(
                    audio=Blob(
                        data=bytes(buffer[:bytes_per_chunk]), mime_type=mime_type
                    )
                )
                del buffer[:bytes_per_chunk]
        if self._input_ended:
            return

        # The satellite stopped before the model found the end of the command
        if buffer:
            buffer += bytes(bytes_per_chunk - len(buffer))
            await session.send_realtime_input(
                audio=Blob(data=bytes(buffer), mime_type=mime_type)
            )
        await session.send_realtime_input(audio_stream_end=True)

    async def _async_receive_step(
        self, session: AsyncSession
    ) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
        """Convert the messages of one model step to chat log deltas."""
        started = False
        tool_called = False
        last_usage: UsageMetadata | None = None
        messages = session.receive()
        try:
            while (message := await self._async_next_message(messages)) is not None:
                if (usage := message.usage_metadata) is not None:
                    last_usage = usage
                deltas = self._async_handle_message(message)
                if message.tool_call is not None:
                    tool_called = True
                if (
                    content := message.server_content
                ) is not None and content.generation_complete:
                    # Pieces of the transcript of the user come before
                    self._async_add_transcript()
                    if not tool_called and self._response_audio is not None:
                        # The model waits for the tool results to speak again
                        self._response_audio.async_finish()
                for delta in deltas:
                    if not started:
                        started = True
                        yield {"role": "assistant"}
                    yield delta
        finally:
            if last_usage is not None and self._usage_callback is not None:
                self._usage_callback(TokenUsage.from_live_usage(last_usage))

    async def _async_next_message(
        self, messages: AsyncIterator[LiveServerMessage]
    ) -> LiveServerMessage | None:
        """Return the next message of the model step, or None at its end."""
        listening = self._user_input.audio is not None and not self._input_ended
        if not listening:
            timeout = RESPONSE_TIMEOUT
        elif self._speech_started:
            timeout = COMMAND_TIMEOUT
        else:
            timeout = NO_SPEECH_TIMEOUT
        try:
            async with asyncio.timeout(timeout):
                return await anext(messages, None)
        except TimeoutError:
            if not listening or self._speech_started:
                raise
        self._async_end_input()
        return None

    @callback
    def _async_handle_message(
        self, message: LiveServerMessage
    ) -> list[conversation.AssistantContentDeltaDict]:
        """Handle a message of the model and return its chat log deltas."""
        deltas: list[conversation.AssistantContentDeltaDict] = []
        if (usage := message.usage_metadata) is not None:
            self._chat_log.async_trace(
                {
                    "stats": {
                        "input_tokens": usage.prompt_token_count,
                        "cached_input_tokens": usage.cached_content_token_count or 0,
                        "output_tokens": usage.response_token_count,
                    }
                }
            )

        if (activity := message.voice_activity) is not None:
            if activity.voice_activity_type is VoiceActivityType.ACTIVITY_START:
                self._speech_started = True
            elif activity.voice_activity_type is VoiceActivityType.ACTIVITY_END:
                # The model found the end of the command
                self._async_end_input()

        if (content := message.server_content) is not None:
            if (
                self._user_input.audio is not None
                and content.input_transcription
                and content.input_transcription.text
            ):
                self._speech_started = True
                self._async_add_transcript_piece(content.input_transcription.text)
            if content.model_turn:
                for part in content.model_turn.parts or []:
                    if part.inline_data and part.inline_data.data:
                        self._async_start_response()
                        if self._response_audio is not None:
                            self._response_audio.async_add(part.inline_data.data)
            if content.output_transcription and content.output_transcription.text:
                self._async_start_response()
                deltas.append({"content": content.output_transcription.text})

        if message.tool_call is not None:
            self._async_start_response()
            deltas.extend(
                {
                    "tool_calls": [
                        llm.ToolInput(
                            id=call.id or ulid_now(),
                            tool_name=call.name or "",
                            tool_args=call.args or {},
                        )
                    ]
                }
                for call in message.tool_call.function_calls or []
            )

        return deltas

    @callback
    def _async_end_input(self) -> None:
        """Stop listening to the user."""
        if self._input_ended or self._user_input.audio is None:
            return
        self._input_ended = True
        self._user_input.audio.async_end_input()

    @callback
    def _async_start_response(self) -> None:
        """Stop listening once the model responds."""
        if self._responding:
            return
        self._responding = True
        self._async_end_input()
        if self._transcript.rstrip().endswith(SENTENCE_ENDS):
            self._async_add_transcript()

    @callback
    def _async_add_transcript_piece(self, text: str) -> None:
        """Add a piece of the transcript of the user."""
        if self._transcript_added:
            LOGGER.debug("Dropping a transcript piece after the transcript: %s", text)
            return
        self._transcript += text
        if self._responding and self._transcript.rstrip().endswith(SENTENCE_ENDS):
            self._async_add_transcript()

    @callback
    def _async_add_transcript(self) -> None:
        """Add the transcript of the user to the chat log, once."""
        if self._transcript_added or not (transcript := self._transcript.strip()):
            return
        self._transcript_added = True
        self._chat_log.async_add_user_content(
            conversation.UserContent(content=transcript)
        )


def _history_turns(
    contents: list[conversation.Content],
) -> list[Content | ContentDict]:
    """Convert the chat log to text turns for the Live API."""
    turns: list[Content | ContentDict] = []
    for content in contents:
        if isinstance(content, conversation.UserContent) and content.content:
            role = "user"
        elif isinstance(content, conversation.AssistantContent) and content.content:
            role = "model"
        else:
            continue
        turns.append(Content(role=role, parts=[Part.from_text(text=content.content)]))
    return turns
