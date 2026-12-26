"""Response audio streams and text-to-speech for Assist pipelines."""

import logging
from pathlib import Path
from typing import Any

from homeassistant.components import tts
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import language as language_util

from .const import SAMPLE_CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from .controller import PipelineController
from .error import TextToSpeechError
from .models import PipelineEvent, PipelineEventType

_LOGGER = logging.getLogger(__name__)


@callback
def async_resolve_tts_engine_language_voice(
    hass: HomeAssistant, language: str, engine_id: str | None = None
) -> tuple[str, str, str | None] | None:
    """Return a TTS engine, the default one if not given, its language and voice."""
    if engine_id is None and (engine_id := tts.async_default_engine(hass)) is None:
        return None
    if (engine := tts.get_engine_instance(hass, engine_id)) is None:
        return None

    if languages := language_util.matches(
        language, engine.supported_languages, country=hass.config.country
    ):
        voices = engine.async_get_supported_voices(languages[0])
        return (engine_id, languages[0], voices[0].voice_id if voices else None)

    _LOGGER.debug(
        "Text-to-speech engine '%s' does not support language '%s'",
        engine_id,
        language,
    )
    return None


@callback
def tts_options(host: PipelineController, voice: str | None) -> dict[str, Any]:
    """Return the options of the response audio."""
    options: dict[str, Any] = {}
    if voice is not None:
        options[TextToSpeechCommonOption.VOICE] = voice

    if isinstance(host.tts_audio_output, dict):
        options.update(host.tts_audio_output)
    elif isinstance(host.tts_audio_output, str):
        options[TextToSpeechCommonOption.PREFERRED_FORMAT] = host.tts_audio_output
        if host.tts_audio_output == "wav":
            # 16 Khz, 16-bit mono
            options[TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE] = SAMPLE_RATE
            options[TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS] = (
                SAMPLE_CHANNELS
            )
            options[TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES] = SAMPLE_WIDTH
    return options


@callback
def async_create_tts_stream(
    host: PipelineController, engine: str, language: str | None, voice: str | None
) -> tts.ResultStream:
    """Create the stream of the response audio of a text-to-speech engine."""
    options = tts_options(host, voice)
    try:
        return tts.async_create_stream(
            hass=host.hass,
            engine=engine,
            language=language,
            options=options,
        )
    except HomeAssistantError as err:
        raise TextToSpeechError(
            code="tts-not-supported",
            message=(
                f"Text-to-speech engine {engine} "
                f"does not support language {language}"
                f" or options {options}:"
                f" {err}"
            ),
        ) from err


@callback
def async_text_to_speech(
    host: PipelineController,
    tts_stream: tts.ResultStream,
    tts_input: str,
    *,
    engine: str | None,
    streamed: bool,
    override_media_path: Path | None = None,
) -> None:
    """Speak the response, unless it already streams into the response audio."""
    host.process_event(
        PipelineEvent(
            PipelineEventType.TTS_START,
            {
                "engine": engine,
                "language": host.pipeline.tts_language,
                "voice": host.pipeline.tts_voice,
                "tts_input": tts_input,
                "acknowledge_override": override_media_path is not None,
            },
        )
    )

    if override_media_path:
        tts_stream.async_override_result(override_media_path)
    elif not streamed:
        tts_stream.async_set_message(tts_input)

    tts_output = {
        "media_id": tts_stream.media_source_id,
        "token": tts_stream.token,
        "url": tts_stream.url,
        "mime_type": tts_stream.content_type,
    }

    host.process_event(
        PipelineEvent(PipelineEventType.TTS_END, {"tts_output": tts_output})
    )
