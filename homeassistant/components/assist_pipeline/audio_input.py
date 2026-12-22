"""Audio input processing for Assist pipelines."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import dataclass, field, replace
import logging
from typing import TYPE_CHECKING, Any

import audioop  # pylint: disable=deprecated-module

from homeassistant.components import voice_support
from homeassistant.core import callback
from homeassistant.util import slugify

from .audio_enhancer import AudioEnhancer, EnhancedAudioChunk, MicroVadSpeexEnhancer
from .const import BYTES_PER_CHUNK, MS_PER_CHUNK, SAMPLE_WIDTH, SATELLITE_ABORT
from .controller import PipelineController
from .error import PipelineRunValidationError, SpeechToTextError
from .models import PipelineEvent, PipelineEventType, PipelineStage
from .vad import AudioBuffer, chunk_samples

if TYPE_CHECKING:
    from .run import PipelineInput

_LOGGER = logging.getLogger(__name__)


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


def validate_audio_input(request: PipelineInput) -> None:
    """Check that the input of a run has the audio of the user."""
    if request.stt_metadata is None:
        raise PipelineRunValidationError("stt_metadata is required for speech-to-text")
    if request.stt_stream is None:
        raise PipelineRunValidationError("stt_stream is required for speech-to-text")
    if (request.wake_word_audio_ms is not None) and (request.wake_word_phrase is None):
        raise PipelineRunValidationError(
            "wake_word_phrase is required with wake_word_audio_ms"
        )


@dataclass
class AudioInput:
    """The audio of the user, from the satellite to the stages that hear it."""

    host: PipelineController
    find_command_end: bool
    audio_enhancer: AudioEnhancer | None = field(init=False, default=None)
    audio_chunking_buffer: AudioBuffer = field(
        init=False, default_factory=lambda: AudioBuffer(BYTES_PER_CHUNK)
    )
    audio_run: voice_support.AudioRun | None = field(
        init=False, default=None, repr=False
    )

    def __post_init__(self) -> None:
        """Initialize audio processing."""
        settings = self.host.audio_settings
        if not self.find_command_end:
            settings = replace(settings, is_vad_enabled=False)
        if settings.needs_processor:
            self.audio_enhancer = MicroVadSpeexEnhancer(
                settings.auto_gain_dbfs,
                settings.noise_suppression_level,
                settings.is_vad_enabled,
            )

    async def async_open(
        self, request: PipelineInput
    ) -> AsyncIterable[EnhancedAudioChunk] | None:
        """Return the processed audio, or None if its wake word was refused."""
        stt_stream = request.stt_stream
        if TYPE_CHECKING:
            assert stt_stream is not None
        skipped_ms = 0

        if self.host.start_stage == PipelineStage.STT:
            wake_word_verdict: (
                voice_support.WakeWordAccepted | voice_support.WakeWordRejected | None
            ) = None
            wake_word_audio_ms = request.wake_word_audio_ms
            self.audio_run = await self._async_start_audio_run(request, stt_stream)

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
        return self._async_process_audio(stt_stream, skipped_ms)

    @callback
    def stop_vad(self) -> None:
        """Stop voice activity detection when nothing reads its result."""
        if self.audio_enhancer is not None:
            self.audio_enhancer.stop_vad()

    async def async_close_run(self) -> None:
        """Let the run go, once the command is over or the pipeline is."""
        if self.audio_run is None:
            return
        run, self.audio_run = self.audio_run, None
        await run.async_close()

    async def _async_process_audio(
        self, audio_stream: AsyncIterable[bytes], timestamp_ms: int
    ) -> AsyncGenerator[EnhancedAudioChunk]:
        """Apply volume and optional enhancement to timestamped audio chunks."""
        volume = self.host.audio_settings.volume_multiplier
        async for samples in audio_stream:
            if volume != 1.0:
                samples = audioop.mul(samples, SAMPLE_WIDTH, volume)
            for chunk in chunk_samples(
                samples, BYTES_PER_CHUNK, self.audio_chunking_buffer
            ):
                if self.audio_enhancer is None:
                    yield EnhancedAudioChunk(
                        audio=chunk, timestamp_ms=timestamp_ms, speech_probability=None
                    )
                else:
                    yield self.audio_enhancer.enhance_chunk(chunk, timestamp_ms)
                timestamp_ms += MS_PER_CHUNK

    async def _async_start_audio_run(
        self,
        request: PipelineInput,
        audio_stream: AsyncIterable[bytes],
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
                    if self.find_command_end and audio_settings.is_vad_enabled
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
            PipelineStage.WAKE_WORD,
            f"00_wake-{slugify(wake_word_phrase or 'satellite')}",
        )
        self.host.capture_audio(wake_word_audio)
        return stt_stream
