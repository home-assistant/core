"""Controller interface for Assist pipeline processors."""

from typing import Any, Protocol

from homeassistant.core import Context, HomeAssistant, callback

from .models import (
    AudioSettings,
    Pipeline,
    PipelineEvent,
    PipelineStage,
    WakeWordSettings,
)


class PipelineController(Protocol):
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
    def start_debug_recording(self, stage: PipelineStage, name: str) -> None:
        """Start a new debug recording."""

    @callback
    def accept_wake_word(self, wake_word_phrase: str) -> None:
        """Apply the duplicate wake-up policy."""
