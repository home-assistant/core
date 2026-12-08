"""Assist pipeline processor for conversation agents that hear or speak."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, override

from homeassistant.components import conversation, stt, tts
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent

from .audio_enhancer import EnhancedAudioChunk
from .const import SAMPLE_CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from .default_pipeline import (
    _DefaultPipelineProcessor,
    async_resolve_stt_engine_language,
    async_resolve_tts_engine_language_voice,
)
from .error import PipelineRunValidationError, SpeechToTextError, TextToSpeechError
from .models import PipelineEvent, PipelineEventType, PipelineStage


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
class _AgentPipelineProcessor(_DefaultPipelineProcessor):
    """Process a pipeline whose conversation agent can hear or speak.

    The agent hears the user when the pipeline has no speech-to-text engine,
    and speaks its response when the pipeline has no text-to-speech engine.
    """

    _agent_audio_input: bool = field(init=False, default=False)
    """True if the conversation agent receives the spoken audio instead of STT."""
    _agent_audio_output: bool = field(init=False, default=False)
    """True if the conversation agent provides the response audio instead of TTS."""
    _agent_audio: conversation.ConversationAudioInput | None = field(
        init=False, default=None
    )
    """Spoken audio of the user for the agent, once the run listens."""
    _pending_intent_start: dict[str, Any] | None = field(init=False, default=None)
    """Data of the start of intent recognition, held back while the agent listens."""
    _agent_transcript: str | None = field(init=False, default=None)
    """Transcript of the spoken audio, once the agent added it."""
    _agent_listening_ended: asyncio.Event = field(
        init=False, default_factory=asyncio.Event
    )
    _stopped_early: asyncio.Event = field(init=False, default_factory=asyncio.Event)
    """Set when the run stops early, which also ends the audio of the agent."""

    @property
    @override
    def supports_streaming_response(self) -> bool | None:
        """Return whether response audio can be streamed."""
        if (self.tts_stream is not None) and self._agent_audio_output:
            return True
        return super().supports_streaming_response

    @callback
    @override
    def cleanup(self) -> None:
        """Clean up resources when a run stops early."""
        self._stopped_early.set()
        super().cleanup()

    @callback
    @override
    def _speech_to_text_settings(self) -> tuple[str, str] | None:
        """Return the speech-to-text engine and language, or None for none."""
        if self.host.pipeline.stt_engine is not None:
            return super()._speech_to_text_settings()
        if (self.intent_agent is not None) and self.intent_agent.supports_audio_input:
            self._agent_audio_input = True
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
    @override
    def _validate_text_to_speech(self) -> None:
        """Check the response of the run can be spoken."""
        if (
            (self.host.pipeline.tts_engine is None)
            and (self.intent_agent is not None)
            and self.intent_agent.supports_audio_output
        ):
            self._agent_audio_output = True
            return
        super()._validate_text_to_speech()

    @callback
    @override
    def _audio_run_silence_seconds(self) -> float | None:
        """Return the silence that ends the command, or None to not end it."""
        if self._agent_audio_input:
            # The agent finds the end of the command
            return None
        return super()._audio_run_silence_seconds()

    @override
    async def _async_listen(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[EnhancedAudioChunk],
    ) -> str | None:
        """Hear the voice command and return its text.

        None means intent recognition hears the audio itself.
        """
        if not self._agent_audio_input:
            return await super()._async_listen(metadata, stream)
        self._agent_audio = self.start_agent_audio_input(metadata, stream)
        return None

    @callback
    def start_agent_audio_input(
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
            async for chunk in self._speech_to_text_stream(
                # Satellites stop sending audio when listening ends, so a read
                # that waits for more must end with it
                audio_stream=_async_until(stream, self._agent_listening_ended),
                stt_vad=None,
            ):
                yield chunk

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
        self._agent_listening_ended.set()
        # Even if the agent never reads its audio again
        self.host.hass.async_create_task(
            self._async_close_audio_run(), "close the audio run of the agent"
        )
        # Satellites stop listening here
        self._async_stt_vad_end(self._stt_last_timestamp_ms or 0)
        if self._agent_transcript is not None:
            self._async_send_agent_stt_end(self._agent_transcript)
        self.host.process_event(
            PipelineEvent(PipelineEventType.INTENT_START, intent_start)
        )
        if self._streamed_response:
            # The agent set its response audio while it listened
            self._async_start_streaming_response_audio()

    @callback
    def _async_agent_transcript(self, transcript: str) -> None:
        """Send the transcript of the spoken audio, once its input ended."""
        if self._agent_transcript is not None:
            return

        self._agent_transcript = transcript
        if self._pending_intent_start is None:
            self._async_send_agent_stt_end(transcript)

    @callback
    def _async_send_agent_stt_end(self, transcript: str) -> None:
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
        if self._streamed_response:
            raise RuntimeError("The response audio of this turn is already set")

        if TYPE_CHECKING:
            assert self.tts_stream is not None
        self._streamed_response = True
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

    @callback
    @override
    def _may_handle_locally(self) -> bool:
        """Return True if sentence triggers and local intents may answer."""
        # The agent hears spoken audio before there is text to match, and a
        # local response would not have the voice of an agent that speaks
        return (
            super()._may_handle_locally()
            and (self._agent_audio is None)
            and not self._agent_audio_output
        )

    @override
    async def recognize_intent(
        self,
        intent_input: str | None,
        conversation_id: str,
        conversation_extra_system_prompt: str | None,
    ) -> tuple[str, bool]:
        """Run intent recognition portion of pipeline.

        The conversation agent gets either the text or the spoken audio.

        Returns (speech, all_targets_in_satellite_area).
        """
        try:
            return await super().recognize_intent(
                intent_input, conversation_id, conversation_extra_system_prompt
            )
        finally:
            # For an agent that fails while the input is open
            self._async_end_agent_input()

    @callback
    @override
    def _async_send_intent_start(self, intent_start: dict[str, Any]) -> None:
        """Send INTENT_START, once the agent has heard the user."""
        if self._agent_audio is None:
            super()._async_send_intent_start(intent_start)
            return
        # Satellites keep listening until the agent has heard the user
        self._pending_intent_start = intent_start

    @callback
    @override
    def _streams_response_text(self) -> bool:
        """Return True if the response text can stream into text-to-speech."""
        # The audio of the agent replaces any speech of its text
        return super()._streams_response_text() and not self._agent_audio_output

    @callback
    @override
    def _async_chat_log_delta(self, delta: dict[str, Any]) -> None:
        """Handle a chat log delta of intent recognition, before listeners do."""
        if delta.get("role") == "user":
            # Listeners get the transcript of spoken audio in stt-end
            if self._agent_audio is not None:
                self._async_agent_transcript(delta["content"])
            return
        # The agent heard the user once it responds
        self._async_end_agent_input()

    @callback
    @override
    def _conversation_input(
        self, user_input: conversation.ConversationInput
    ) -> conversation.ConversationInput:
        """Return the input for the conversation agent."""
        return replace(
            user_input,
            audio=self._agent_audio,
            audio_output=self if self._agent_audio_output else None,
        )

    @callback
    @override
    def _async_conversation_ended(
        self, conversation_result: conversation.ConversationResult
    ) -> None:
        """Handle the result of the conversation, before intent-end."""
        # For an agent that returns while the input is open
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

    @override
    def _has_spoken_response(
        self, tts_input: str, all_targets_in_satellite_area: bool
    ) -> bool:
        """Return True if the response of intent recognition can be spoken."""
        if self._streamed_response:
            return True
        if (self.tts_stream is not None) and (self.tts_stream.engine is None):
            # Without an engine, only the agent could speak the response
            return False
        return super()._has_spoken_response(tts_input, all_targets_in_satellite_area)

    @override
    async def prepare_text_to_speech(self) -> None:
        """Prepare text-to-speech."""
        if not self._agent_audio_output:
            await super().prepare_text_to_speech()
            return

        # Replies without audio from the agent use the default engine, if any
        if tts_settings := async_resolve_tts_engine_language_voice(
            self.host.hass, self.host.language
        ):
            self._async_create_tts_stream(*tts_settings)
            return

        # Only the agent can speak the response
        tts_options = self._tts_options(None)
        try:
            self.tts_stream = tts.async_create_audio_stream(
                self.host.hass, options=tts_options
            )
        except HomeAssistantError as err:
            raise TextToSpeechError(
                code="tts-not-supported",
                message=f"Response audio does not support options {tts_options}: {err}",
            ) from err

    @callback
    @override
    def _tts_engine_id(self) -> str | None:
        """Return the engine of the response audio."""
        if self._agent_audio_output and self._streamed_response and self.intent_agent:
            # Like for speech-to-text, the agent is the engine of its own audio
            return self.intent_agent.id
        return super()._tts_engine_id()
