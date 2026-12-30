"""Speech-to-text data models."""

from dataclasses import dataclass

from .const import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechResultState,
    VadSensitivity,
)


@dataclass
class SpeechMetadata:
    """Metadata of audio stream."""

    language: str
    format: AudioFormats
    codec: AudioCodecs
    bit_rate: AudioBitRates
    sample_rate: AudioSampleRates
    channel: AudioChannels

    vad_sensitivity: VadSensitivity | None = None
    """How quickly the engine should detect the end of speech.

    Only set when VAD is on and the engine detects the end of speech itself. None if
    the satellite provides no sensitivity. A satellite with the setting provides
    DEFAULT until the user changes it.
    """


@dataclass
class SpeechResult:
    """Result of audio Speech."""

    text: str | None
    result: SpeechResultState


@dataclass
class PartialSpeechResult:
    """Partial result of audio Speech."""

    text: str
    """Full transcript of this speaker up to this point. Words may change."""

    speaker_id: str | None = None
    """Speaker this transcript belongs to, or None if speakers are not identified."""


@dataclass
class SpeechAudioProcessing:
    """Required and preferred input audio processing settings."""

    requires_external_vad: bool
    """True if an external voice activity detector (VAD) is required.

    If False, the speech-to-text entity must detect the end of speech itself.
    """

    prefers_auto_gain_enabled: bool
    """True if input audio should adjust gain automatically for best results."""

    prefers_noise_reduction_enabled: bool
    """True if input audio should apply noise reduction for best results."""


DEFAULT_AUDIO_PROCESSING = SpeechAudioProcessing(
    requires_external_vad=True,
    prefers_auto_gain_enabled=True,
    prefers_noise_reduction_enabled=True,
)
