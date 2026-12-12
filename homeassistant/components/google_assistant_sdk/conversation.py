"""Conversation platform for the Google Assistant SDK integration."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from gassist_text import (
    AssistantAsync,
    AudioOutEncoding,
    AudioOutEvent,
    DialogStateEvent,
    EndOfUtteranceEvent,
    MicrophoneMode,
    TranscriptEvent,
)
from google.oauth2.credentials import Credentials
from grpc import RpcError

from homeassistant.components import conversation, tts
from homeassistant.const import CONF_ACCESS_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, OAuth2TokenRequestReauthError
from homeassistant.helpers import device_registry as dr, intent
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_LANGUAGE_CODE, DOMAIN, SUPPORTED_LANGUAGE_CODES
from .helpers import GoogleAssistantSDKConfigEntry, best_matching_language_code

PARALLEL_UPDATES = 0

# 16 kHz 16-bit signed little-endian mono PCM matches HA's WAV streaming fast path.
OUTPUT_AUDIO_FORMAT = tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1)
MIN_INPUT_SAMPLE_RATE = 16000
MAX_INPUT_SAMPLE_RATE = 24000
UNLOAD_CLOSE_TIMEOUT = 5
EMPTY_RESPONSE_TEXT = "<empty response>"


@dataclass(frozen=True, slots=True)
class _ConversationState:
    """Opaque Google Assistant conversation state stored on chat log entries."""

    state: bytes | None


def _get_conversation_state(chat_log: conversation.ChatLog) -> bytes | None:
    """Return the latest Google Assistant conversation state from the chat log."""
    for content in reversed(chat_log.content):
        if isinstance(content, conversation.AssistantContent) and isinstance(
            content.native, _ConversationState
        ):
            return content.native.state
    return None


class _AssistantClientHolder:
    """Ref-counted wrapper around AssistantAsync for safe channel teardown."""

    def __init__(self, client: AssistantAsync) -> None:
        """Initialize the holder."""
        self.client = client
        self._in_flight = 0
        self._closing = False
        self._closed = False
        self._close_lock = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def closed(self) -> bool:
        """Return whether the underlying client has been closed."""
        return self._closed

    def acquire(self) -> AssistantAsync:
        """Acquire a reference for one in-flight RPC."""
        self._in_flight += 1
        self._idle.clear()
        return self.client

    async def release(self) -> None:
        """Release a reference and close the client if teardown was deferred."""
        self._in_flight -= 1
        if self._in_flight == 0:
            self._idle.set()
            if self._closing:
                await self._close_now()

    def mark_closing(self) -> None:
        """Mark the client as superseded so it closes once idle."""
        self._closing = True

    async def close_if_idle(self) -> None:
        """Close the client immediately if no RPCs are in flight."""
        if self._closing and self._in_flight == 0:
            await self._close_now()

    async def wait_and_close(self) -> None:
        """Wait briefly for in-flight RPCs to complete, then close the client."""
        self._closing = True
        with suppress(TimeoutError):
            async with asyncio.timeout(UNLOAD_CLOSE_TIMEOUT):
                await self._idle.wait()
        await self._close_now()

    async def _close_now(self) -> None:
        """Close the underlying client at most once."""
        async with self._close_lock:
            if self._closed:
                return
            await self.client.close()
            self._closed = True


class _ResponseAudio:
    """Spoken response of Google Assistant, streamed lazily as raw PCM."""

    def __init__(self, audio_output: conversation.ConversationAudioOutput) -> None:
        """Initialize the response audio."""
        self._audio_output = audio_output
        self._chunks: asyncio.Queue[bytes | Exception | None] | None = None

    @property
    def has_audio(self) -> bool:
        """Return whether at least one audio chunk was streamed."""
        return self._chunks is not None

    @callback
    def async_add(self, chunk: bytes) -> None:
        """Add a chunk of raw PCM audio."""
        if not chunk:
            return
        if self._chunks is None:
            self._chunks = asyncio.Queue()
            self._audio_output.async_set_response_audio_stream(
                OUTPUT_AUDIO_FORMAT, self._async_stream()
            )
        self._chunks.put_nowait(chunk)

    @callback
    def async_fail(self, error: Exception) -> None:
        """Abort the spoken response stream with an error."""
        if self._chunks is not None:
            self._chunks.put_nowait(error)

    @callback
    def async_finish(self) -> None:
        """End the spoken response stream."""
        if self._chunks is not None:
            self._chunks.put_nowait(None)

    async def _async_stream(self) -> AsyncGenerator[bytes]:
        """Yield the spoken response."""
        if TYPE_CHECKING:
            assert self._chunks is not None
        while (item := await self._chunks.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoogleAssistantSDKConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the conversation entity."""
    async_add_entities([GoogleAssistantConversationEntity(entry)])


class GoogleAssistantConversationEntity(
    conversation.ConversationEntity, conversation.AbstractConversationAgent
):
    """Google Assistant SDK conversation agent."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        conversation.ConversationEntityFeature.AUDIO_INPUT
        | conversation.ConversationEntityFeature.AUDIO_OUTPUT
    )

    def __init__(self, entry: GoogleAssistantSDKConfigEntry) -> None:
        """Initialize the agent."""
        self.entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Google",
            entry_type=dr.DeviceEntryType.SERVICE,
        )
        self._client_holder: _AssistantClientHolder | None = None
        self._retiring_holders: set[_AssistantClientHolder] = set()
        self._access_token: str | None = None
        self._unloading = False
        # Guards OAuth token refresh and client holder swap, never streaming RPCs.
        self._lock = asyncio.Lock()

    @property
    @override
    def supported_languages(self) -> list[str]:
        """Return a list of supported languages."""
        return SUPPORTED_LANGUAGE_CODES

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to Home Assistant."""
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Close the assistant, releasing its gRPC channel."""
        conversation.async_unset_agent(self.hass, self.entry)
        async with self._lock:
            self._unloading = True
            holders = list(self._retiring_holders)
            if self._client_holder is not None:
                holders.append(self._client_holder)
                self._client_holder = None
            self._access_token = None
            self._retiring_holders.clear()
        if holders:
            await asyncio.gather(*(holder.wait_and_close() for holder in holders))
        await super().async_will_remove_from_hass()

    @asynccontextmanager
    async def _async_client(self) -> AsyncIterator[AssistantAsync]:
        """Yield an authenticated AssistantAsync client with safe lifecycle cleanup."""
        retiring: _AssistantClientHolder | None = None
        async with self._lock:
            if self._unloading:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="entry_not_loaded",
                )
            session = self.entry.runtime_data.session
            refreshed = False
            if not session.valid_token:
                try:
                    await session.async_ensure_token_valid()
                except OAuth2TokenRequestReauthError:
                    self.entry.async_start_reauth(self.hass)
                    raise
                refreshed = True

            access_token: str = session.token[CONF_ACCESS_TOKEN]
            if (
                self._client_holder is None
                or refreshed
                or access_token != self._access_token
            ):
                retiring = self._client_holder
                if retiring is not None:
                    retiring.mark_closing()
                    self._retiring_holders.add(retiring)
                credentials = Credentials(access_token)  # type: ignore[no-untyped-call]
                self._client_holder = _AssistantClientHolder(
                    AssistantAsync(credentials)
                )
                self._access_token = access_token

            holder = self._client_holder
            client = holder.acquire()

        try:
            if retiring is not None:
                try:
                    await retiring.close_if_idle()
                finally:
                    if retiring.closed:
                        self._retiring_holders.discard(retiring)
            yield client
        finally:
            try:
                await holder.release()
            finally:
                if holder.closed:
                    self._retiring_holders.discard(holder)

    @override
    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Process text or spoken audio with Google Assistant."""
        audio_in = user_input.audio
        input_ended = False

        def end_input() -> None:
            nonlocal input_ended
            if not input_ended and audio_in is not None:
                input_ended = True
                chat_log.end_audio_input = None
                audio_in.async_end_input()

        if audio_in is not None and (
            audio_in.pcm_format.sample_width != 2
            or audio_in.pcm_format.channels != 1
            or not MIN_INPUT_SAMPLE_RATE
            <= audio_in.pcm_format.sample_rate
            <= MAX_INPUT_SAMPLE_RATE
        ):
            end_input()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_audio_format",
            )

        language = best_matching_language_code(
            self.hass,
            user_input.language,
            self.entry.options.get(CONF_LANGUAGE_CODE),
        )
        prior_state = _get_conversation_state(chat_log)
        response_audio = (
            _ResponseAudio(user_input.audio_output)
            if user_input.audio_output is not None
            else None
        )

        latest_transcript = ""
        transcript_added = False
        dialog_text = ""
        new_conversation_state = prior_state
        microphone_mode = MicrophoneMode.UNSPECIFIED

        def add_transcript() -> None:
            nonlocal transcript_added
            if (
                audio_in is not None
                and not transcript_added
                and (transcript := latest_transcript.strip())
            ):
                transcript_added = True
                chat_log.async_add_user_content(
                    conversation.UserContent(content=transcript)
                )

        stream_error: HomeAssistantError | None = None
        try:
            async with (
                self._async_client() as client,
                aclosing(
                    client.assist_stream(
                        language_code=language,
                        text_query=None if audio_in is not None else user_input.text,
                        audio_in=audio_in.stream if audio_in is not None else None,
                        audio_in_sample_rate=(
                            audio_in.pcm_format.sample_rate
                            if audio_in is not None
                            else OUTPUT_AUDIO_FORMAT.sample_rate
                        ),
                        conversation_state=prior_state,
                        audio_out_encoding=(
                            AudioOutEncoding.LINEAR16
                            if response_audio is not None
                            else None
                        ),
                        audio_out_sample_rate=OUTPUT_AUDIO_FORMAT.sample_rate,
                    )
                ) as events,
            ):
                async for event in events:
                    if isinstance(event, EndOfUtteranceEvent):
                        end_input()
                    elif isinstance(event, TranscriptEvent):
                        if event.text:
                            latest_transcript = event.text
                        if event.is_final:
                            add_transcript()
                    elif isinstance(event, AudioOutEvent):
                        end_input()
                        if response_audio is not None:
                            response_audio.async_add(event.audio)
                    elif isinstance(event, DialogStateEvent):
                        end_input()
                        if event.text:
                            dialog_text = event.text
                        if event.conversation_state:
                            new_conversation_state = event.conversation_state
                        if event.microphone_mode is not MicrophoneMode.UNSPECIFIED:
                            microphone_mode = event.microphone_mode
        except RpcError as err:
            stream_error = HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="assist_error",
            )
            raise stream_error from err
        finally:
            if response_audio is not None:
                if stream_error is not None:
                    response_audio.async_fail(stream_error)
                else:
                    response_audio.async_finish()
            end_input()

        add_transcript()
        if audio_in is not None and not transcript_added:
            if new_conversation_state != prior_state:
                chat_log.async_add_assistant_content_without_tools(
                    conversation.AssistantContent(
                        agent_id=user_input.agent_id,
                        content="",
                        native=_ConversationState(new_conversation_state),
                    )
                )
            # No speech recognized; returning empty lets the pipeline report stt-no-text-recognized.
            return conversation.ConversationResult(
                response=intent.IntentResponse(language=language),
                conversation_id=chat_log.conversation_id,
            )

        if dialog_text.strip():
            text_response = dialog_text
        elif response_audio is None or response_audio.has_audio:
            text_response = EMPTY_RESPONSE_TEXT
        else:
            text_response = ""

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(
                agent_id=user_input.agent_id,
                content=text_response,
                native=_ConversationState(new_conversation_state),
            )
        )
        intent_response = intent.IntentResponse(language=language)
        intent_response.async_set_speech(text_response)
        return conversation.ConversationResult(
            response=intent_response,
            conversation_id=chat_log.conversation_id,
            continue_conversation=microphone_mode is MicrophoneMode.DIALOG_FOLLOW_ON,
        )
