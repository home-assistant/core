"""Text to speech support for Google Generative AI."""

from collections.abc import AsyncGenerator, Mapping
from enum import StrEnum
from typing import Any, override

from google.genai import types
from google.genai.errors import APIError, ClientError
from propcache.api import cached_property
from sentence_stream import SentenceBoundaryDetector

from homeassistant.components.tts import (
    TextToSpeechCommonOption,
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
    TtsAudioType,
    Voice,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoogleGenerativeAIConfigEntry
from .const import (
    CONF_CHAT_MODEL,
    CONF_TEMPERATURE,
    LOGGER,
    RECOMMENDED_TEMPERATURE,
    RECOMMENDED_TTS_MODEL,
)
from .entity import (
    GoogleGenerativeAILLMBaseEntity,
    supports_custom_sampling,
    supports_speech_metadata,
    supports_voice_library,
)
from .helpers import convert_to_wav, streaming_wav_header


class GoogleGenerativeAITextToSpeechOption(StrEnum):
    """Store keys for the Google Generative AI text-to-speech options."""

    STYLE = "style"


VOICES_PAGE_SIZE = 1000
VOICES_MAX_PAGES = 10


def _extract_audio_parts(
    response: types.GenerateContentResponse,
    expected_mime_type: str | None = None,
) -> tuple[bytes, str] | None:
    """Return the audio payload of a response, if it carries one."""
    if (
        not response.candidates
        or not response.candidates[0].content
        or not response.candidates[0].content.parts
    ):
        return None

    chunks: list[bytes] = []
    mime_type: str | None = None

    for part in response.candidates[0].content.parts:
        if not part.inline_data:
            continue

        data = part.inline_data.data
        part_mime_type = part.inline_data.mime_type

        if not isinstance(data, bytes):
            raise TypeError(f"Expected bytes for audio data, got {type(data).__name__}")
        if not data:
            continue
        if not isinstance(part_mime_type, str):
            raise TypeError(
                f"Expected str for mime_type, got {type(part_mime_type).__name__}"
            )
        expected = mime_type if mime_type is not None else expected_mime_type
        if expected is not None and part_mime_type != expected:
            raise ValueError(
                f"Audio format changed mid-stream: {expected} -> {part_mime_type}"
            )

        mime_type = part_mime_type
        chunks.append(data)

    if mime_type is None:
        return None

    return b"".join(chunks), mime_type


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GoogleGenerativeAIConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up TTS entities."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type != "tts":
            continue

        async_add_entities(
            [GoogleGenerativeAITextToSpeechEntity(config_entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class GoogleGenerativeAITextToSpeechEntity(
    TextToSpeechEntity, GoogleGenerativeAILLMBaseEntity
):
    """Google Generative AI text-to-speech entity."""

    # See https://ai.google.dev/gemini-api/docs/speech-generation#languages
    # Note the documentation might not be up to date, e.g. el-GR is not listed
    # there but is supported. The docs only name the languages, so regions are
    # the CLDR likely region, or the locale of the voices API for regional variants.
    _attr_supported_languages = [
        "ace-ID",
        "af-ZA",
        "ak-GH",
        "am-ET",
        "ar-001",
        "ar-EG",
        "as-IN",
        "awa-IN",
        "az-AZ",
        "azb-IR",
        "ba-RU",
        "ban-ID",
        "be-BY",
        "bem-ZM",
        "bg-BG",
        "bho-IN",
        "bjn-ID",
        "bn-BD",
        "bs-BA",
        "bug-ID",
        "ca-ES",
        "ceb-PH",
        "ckb-IQ",
        "cmn-CN",
        "crh-UA",
        "cs-CZ",
        "da-DK",
        "de-DE",
        "dyu-BF",
        "dz-BT",
        "el-GR",
        "en-AU",
        "en-CA",
        "en-GB",
        "en-IE",
        "en-IN",
        "en-NZ",
        "en-US",
        "en-ZA",
        "es-419",
        "es-ES",
        "es-US",
        "et-EE",
        "eu-ES",
        "fa-IR",
        "fi-FI",
        "fil-PH",
        "fr-CA",
        "fr-FR",
        "fuv-NG",
        "gl-ES",
        "gn-PY",
        "gu-IN",
        "ha-NG",
        "he-IL",
        "hi-IN",
        "hne-IN",
        "hr-HR",
        "ht-HT",
        "hu-HU",
        "hy-AM",
        "id-ID",
        "ig-NG",
        "ilo-PH",
        "is-IS",
        "it-IT",
        "ja-JP",
        "jv-ID",
        "ka-GE",
        "kab-DZ",
        "kam-KE",
        "kg-CD",
        "ki-KE",
        "kk-KZ",
        "km-KH",
        "kn-IN",
        "ko-KR",
        "kok-IN",
        "ks-IN",
        "ky-KG",
        "la-VA",
        "lb-LU",
        "lg-UG",
        "ln-CD",
        "lo-LA",
        "lt-LT",
        "ltg-LV",
        "lus-IN",
        "lv-LV",
        "mag-IN",
        "mai-IN",
        "mg-MG",
        "min-ID",
        "mk-MK",
        "ml-IN",
        "mn-MN",
        "mni-IN",
        "mr-IN",
        "ms-MY",
        "mt-MT",
        "my-MM",
        "nb-NO",
        "ne-NP",
        "nl-NL",
        "nn-NO",
        "nso-ZA",
        "ny-MW",
        "oc-FR",
        "or-IN",
        "pa-IN",
        "pag-PH",
        "pl-PL",
        "ps-AF",
        "pt-BR",
        "pt-PT",
        "ro-RO",
        "ru-RU",
        "rw-RW",
        "sat-IN",
        "sd-PK",
        "si-LK",
        "sk-SK",
        "sl-SI",
        "so-SO",
        "sq-AL",
        "sr-RS",
        "ss-ZA",
        "st-ZA",
        "sv-SE",
        "sw-KE",
        "ta-IN",
        "te-IN",
        "tg-TJ",
        "th-TH",
        "ti-ET",
        "tr-TR",
        "ug-CN",
        "uk-UA",
        "ur-PK",
        "uz-UZ",
        "vi-VN",
        "yue-HK",
        "zh-CN",
        "zh-TW",
    ]
    # Unused, but required by base class.
    # The Gemini TTS models detect the input language automatically.
    _attr_default_language = "en-US"
    # See https://ai.google.dev/gemini-api/docs/speech-generation#voices
    _supported_voices = [
        Voice(voice.split(" ", 1)[0].lower(), voice)
        for voice in (
            "Zephyr (Bright)",
            "Puck (Upbeat)",
            "Charon (Informative)",
            "Kore (Firm)",
            "Fenrir (Excitable)",
            "Leda (Youthful)",
            "Orus (Firm)",
            "Aoede (Breezy)",
            "Callirrhoe (Easy-going)",
            "Autonoe (Bright)",
            "Enceladus (Breathy)",
            "Iapetus (Clear)",
            "Umbriel (Easy-going)",
            "Algieba (Smooth)",
            "Despina (Smooth)",
            "Erinome (Clear)",
            "Algenib (Gravelly)",
            "Rasalgethi (Informative)",
            "Laomedeia (Upbeat)",
            "Achernar (Soft)",
            "Alnilam (Firm)",
            "Schedar (Even)",
            "Gacrux (Mature)",
            "Pulcherrima (Forward)",
            "Achird (Friendly)",
            "Zubenelgenubi (Casual)",
            "Vindemiatrix (Gentle)",
            "Sadachbia (Lively)",
            "Sadaltager (Knowledgeable)",
            "Sulafat (Warm)",
        )
    ]

    def __init__(
        self, config_entry: GoogleGenerativeAIConfigEntry, subentry: ConfigSubentry
    ) -> None:
        """Initialize the TTS entity."""
        super().__init__(config_entry, subentry, RECOMMENDED_TTS_MODEL)
        self._library_voices: dict[str, list[Voice]] = {}

    @override
    async def async_added_to_hass(self) -> None:
        """Load the voice library in the background."""
        await super().async_added_to_hass()
        model = self.subentry.data.get(CONF_CHAT_MODEL, RECOMMENDED_TTS_MODEL)
        if supports_voice_library(model):
            self.entry.async_create_background_task(
                self.hass, self._async_load_voice_library(), "google_ai_tts_voices"
            )

    async def _async_load_voice_library(self) -> None:
        """Load the voices that are not part of the default prebuilt voices."""
        try:
            # The sync client blocks and lazily imports SDK modules, so keep it off the loop.
            library_voices = await self.hass.async_add_executor_job(
                self._fetch_voice_library
            )
        except Exception as err:  # noqa: BLE001
            # The voices API raises SDK-internal errors with no public base class.
            LOGGER.warning("Could not load the Google AI voice library: %s", err)
            return
        self._library_voices = library_voices

    def _fetch_voice_library(self) -> dict[str, list[Voice]]:
        """Fetch the voice library grouped by language."""
        known_voice_ids = {voice.voice_id for voice in self._supported_voices}
        library_voices: dict[str, list[Voice]] = {}
        page_token = None
        for _ in range(VOICES_MAX_PAGES):
            response = self._genai_client.voices.list(
                page_size=VOICES_PAGE_SIZE, page_token=page_token, type_=["prebuilt"]
            )
            for voice in response.voices or []:
                if not voice.id or not voice.language_code:
                    continue
                if voice.id in known_voice_ids:
                    continue
                name = voice.display_name or voice.id
                if voice.gender:
                    name = f"{name} ({voice.gender})"
                library_voices.setdefault(voice.language_code, []).append(
                    Voice(voice.id, name)
                )
            if not (page_token := response.next_page_token):
                break
        else:
            LOGGER.warning(
                "Stopped loading the Google AI voice library after %s pages",
                VOICES_MAX_PAGES,
            )
        return library_voices

    @cached_property
    @override
    def supported_options(self) -> list[str]:
        """Return the options supported by the configured model."""
        model = self.subentry.data.get(CONF_CHAT_MODEL, RECOMMENDED_TTS_MODEL)
        if supports_speech_metadata(model):
            return [
                TextToSpeechCommonOption.VOICE,
                GoogleGenerativeAITextToSpeechOption.STYLE,
            ]
        return [TextToSpeechCommonOption.VOICE]

    @callback
    @override
    def async_get_supported_voices(self, language: str) -> list[Voice]:
        """Return a list of supported voices for a language."""
        return [*self._supported_voices, *self._library_voices.get(language, [])]

    @cached_property
    @override
    def default_options(self) -> Mapping[str, Any]:
        """Return a mapping with the default options."""
        return {
            TextToSpeechCommonOption.VOICE: self._supported_voices[0].voice_id,
        }

    def _build_request(
        self, message: str, options: dict[str, Any]
    ) -> tuple[str, str | types.Part, types.GenerateContentConfig]:
        """Build the model, contents and config for a speech request."""
        model = self.subentry.data.get(CONF_CHAT_MODEL, RECOMMENDED_TTS_MODEL)
        config = types.GenerateContentConfig()
        if supports_custom_sampling(model):
            config.temperature = self.subentry.data.get(
                CONF_TEMPERATURE, RECOMMENDED_TEMPERATURE
            )
        config.response_modalities = ["AUDIO"]
        config.speech_config = types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=options[TextToSpeechCommonOption.VOICE]
                )
            )
        )

        contents: str | types.Part = message
        if style := options.get(GoogleGenerativeAITextToSpeechOption.STYLE):
            contents = types.Part(
                text=message,
                speech_metadata=types.SpeechMetadata(style=style),
            )

        return model, contents, config

    @override
    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        """Load tts audio file from the engine."""
        model, contents, config = self._build_request(message, options)

        try:
            response = await self._genai_client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )

            audio_parts = _extract_audio_parts(response)
        except (APIError, ClientError, ValueError, TypeError) as exc:
            # pylint: disable-next=home-assistant-log-and-raise
            LOGGER.error("Error during TTS: %s", exc, exc_info=True)
            raise HomeAssistantError(exc) from exc

        if audio_parts is None:
            raise HomeAssistantError("No content returned from TTS generation")

        data, mime_type = audio_parts
        if mime_type == "audio/wav":
            return "wav", data
        return "wav", convert_to_wav(data, mime_type)

    @override
    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        """Generate speech from an incoming message."""
        return TTSAudioResponse("wav", self._async_stream_audio(request))

    async def _async_stream_audio(
        self, request: TTSAudioRequest
    ) -> AsyncGenerator[bytes]:
        """Synthesize the message sentence by sentence as it arrives."""
        boundary_detector = SentenceBoundaryDetector()
        first_mime_type: str | None = None
        unspoken: str | None = None

        async def sentences() -> AsyncGenerator[str]:
            """Yield the sentences of the incoming message."""
            async for chunk in request.message_gen:
                for sentence in boundary_detector.add_chunk(chunk):
                    yield sentence
            if last_sentence := boundary_detector.finish():
                yield last_sentence

        try:
            async for sentence in sentences():
                model, contents, config = self._build_request(sentence, request.options)
                stream = await self._genai_client.aio.models.generate_content_stream(
                    model=model,
                    contents=contents,
                    config=config,
                )

                spoken = False
                async for response in stream:
                    if (
                        audio_parts := _extract_audio_parts(response, first_mime_type)
                    ) is None:
                        continue
                    data, mime_type = audio_parts

                    if first_mime_type is None:
                        first_mime_type = mime_type
                        yield streaming_wav_header(mime_type)

                    spoken = True
                    yield data

                if not spoken:
                    unspoken = sentence
                    break
        except (APIError, ClientError, ValueError, TypeError) as exc:
            raise HomeAssistantError(exc) from exc

        if unspoken is not None:
            raise HomeAssistantError(f"No audio returned for: {unspoken}")
        if first_mime_type is None:
            raise HomeAssistantError("No content returned from TTS generation")
