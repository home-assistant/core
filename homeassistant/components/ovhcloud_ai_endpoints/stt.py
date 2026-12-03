"""Speech-to-text support for OVHcloud AI Endpoints."""

from collections.abc import AsyncIterable
import io
from typing import override
import wave

from openai import OpenAIError, omit

from homeassistant.components import stt
from homeassistant.const import CONF_PROMPT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OVHcloudAIEndpointsConfigEntry
from .const import LOGGER
from .entity import OVHcloudAIEndpointsEntity

PARALLEL_UPDATES = 0

# The languages OpenAI documents for Whisper; the transcription endpoint
# expects the primary subtag of each tag, an ISO-639-1 code.
SUPPORTED_LANGUAGES = [
    "af-ZA",  # Afrikaans
    "ar-SA",  # Arabic
    "hy-AM",  # Armenian
    "az-AZ",  # Azerbaijani
    "be-BY",  # Belarusian
    "bs-BA",  # Bosnian
    "bg-BG",  # Bulgarian
    "ca-ES",  # Catalan
    "zh-CN",  # Chinese (Mandarin)
    "hr-HR",  # Croatian
    "cs-CZ",  # Czech
    "da-DK",  # Danish
    "nl-NL",  # Dutch
    "en-US",  # English
    "et-EE",  # Estonian
    "fi-FI",  # Finnish
    "fr-FR",  # French
    "gl-ES",  # Galician
    "de-DE",  # German
    "el-GR",  # Greek
    "he-IL",  # Hebrew
    "hi-IN",  # Hindi
    "hu-HU",  # Hungarian
    "is-IS",  # Icelandic
    "id-ID",  # Indonesian
    "it-IT",  # Italian
    "ja-JP",  # Japanese
    "kn-IN",  # Kannada
    "kk-KZ",  # Kazakh
    "ko-KR",  # Korean
    "lv-LV",  # Latvian
    "lt-LT",  # Lithuanian
    "mk-MK",  # Macedonian
    "ms-MY",  # Malay
    "mr-IN",  # Marathi
    "mi-NZ",  # Maori
    "ne-NP",  # Nepali
    "no-NO",  # Norwegian
    "fa-IR",  # Persian
    "pl-PL",  # Polish
    "pt-PT",  # Portuguese
    "ro-RO",  # Romanian
    "ru-RU",  # Russian
    "sr-RS",  # Serbian
    "sk-SK",  # Slovak
    "sl-SI",  # Slovenian
    "es-ES",  # Spanish
    "sw-KE",  # Swahili
    "sv-SE",  # Swedish
    "fil-PH",  # Tagalog (Filipino)
    "ta-IN",  # Tamil
    "th-TH",  # Thai
    "tr-TR",  # Turkish
    "uk-UA",  # Ukrainian
    "ur-PK",  # Urdu
    "vi-VN",  # Vietnamese
    "cy-GB",  # Welsh
]


def _whisper_language(language: str) -> str:
    """Return the language code the transcription endpoint expects."""
    code = language.split("-", maxsplit=1)[0]
    # Filipino has no ISO-639-1 code: Whisper takes it as Tagalog
    return "tl" if code == "fil" else code


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OVHcloudAIEndpointsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up speech-to-text entities."""
    for subentry in config_entry.get_subentries_of_type("stt"):
        async_add_entities(
            [OVHcloudAIEndpointsSTTEntity(config_entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class OVHcloudAIEndpointsSTTEntity(OVHcloudAIEndpointsEntity, stt.SpeechToTextEntity):
    """OVHcloud AI Endpoints speech-to-text entity."""

    _attr_name = None

    @property
    @override
    def supported_languages(self) -> list[str]:
        """Return a list of supported languages."""
        return SUPPORTED_LANGUAGES

    @property
    @override
    def supported_formats(self) -> list[stt.AudioFormats]:
        """Return a list of supported formats."""
        return [stt.AudioFormats.WAV]

    @property
    @override
    def supported_codecs(self) -> list[stt.AudioCodecs]:
        """Return a list of supported codecs."""
        return [stt.AudioCodecs.PCM]

    # The endpoint takes audio files, and the PCM is sent in a WAV container
    # that describes its layout, so no bit rate, sample rate or channel count
    # is singled out.
    @property
    @override
    def supported_bit_rates(self) -> list[stt.AudioBitRates]:
        """Return a list of supported bit rates."""
        return list(stt.AudioBitRates)

    @property
    @override
    def supported_sample_rates(self) -> list[stt.AudioSampleRates]:
        """Return a list of supported sample rates."""
        return list(stt.AudioSampleRates)

    @property
    @override
    def supported_channels(self) -> list[stt.AudioChannels]:
        """Return a list of supported channels."""
        return list(stt.AudioChannels)

    @override
    async def async_process_audio_stream(
        self, metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        """Process an audio stream to STT service."""
        audio = bytearray()
        async for chunk in stream:
            audio.extend(chunk)

        if not audio:
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)

        # The stream carries headerless PCM, which the endpoint cannot decode
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(metadata.channel.value)
            wav_file.setsampwidth(metadata.bit_rate.value // 8)
            wav_file.setframerate(metadata.sample_rate.value)
            wav_file.writeframes(audio)

        try:
            transcription = await self.entry.runtime_data.audio.transcriptions.create(
                model=self.model,
                file=("audio.wav", wav_buffer.getvalue(), "audio/wav"),
                language=_whisper_language(metadata.language),
                prompt=self.subentry.data.get(CONF_PROMPT) or omit,
                response_format="json",
            )
        except OpenAIError as err:
            LOGGER.error("Error during speech-to-text: %s", err)
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)

        # The client does not validate the response, so the text may be None.
        # An empty text is a success: the pipeline reports no text recognized.
        text = (transcription.text or "").strip()
        return stt.SpeechResult(text, stt.SpeechResultState.SUCCESS)
