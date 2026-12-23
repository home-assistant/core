"""The Assist pipeline integration."""

from collections.abc import AsyncIterable
from datetime import timedelta
from typing import Any

import probatio

from homeassistant.components import stt
from homeassistant.const import CONF_ENABLED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.helpers import chat_session, config_validation as cv, instance_id
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DEBUG_RECORDING,
    CONF_DEBUG_RECORDING_DIR,
    CONF_DIR,
    CONF_MAX_AGE,
    CONF_MAX_SIZE_MB,
    DATA_CONFIG,
    DATA_LAST_WAKE_UP,
    DOMAIN,
    EVENT_RECORDING,
    OPTION_PREFERRED,
    SAMPLE_CHANNELS,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    SAMPLES_PER_CHUNK,
    SATELLITE_ABORT,
)
from .debug_recording import (
    KEY_DEBUG_RECORDING,
    DebugRecording,
    prepare_default_directory,
)
from .error import PipelineNotFound
from .models import (
    AudioSettings,
    Pipeline,
    PipelineEvent,
    PipelineEventCallback,
    PipelineEventType,
    PipelineStage,
    WakeWordSettings,
)
from .pipeline import (
    async_create_default_pipeline,
    async_get_pipeline,
    async_get_pipelines,
    async_setup_pipeline_store,
    async_update_pipeline,
)
from .run import PipelineInput, PipelineRun
from .select import (
    AssistPipelineSelect,
    VadSensitivitySelect,
    async_get_selected_pipeline_id,
    indexed_select_key,
)
from .vad import VadSensitivity
from .websocket_api import async_register_websocket_api

__all__ = (
    "DOMAIN",
    "EVENT_RECORDING",
    "OPTION_PREFERRED",
    "SAMPLES_PER_CHUNK",
    "SAMPLE_CHANNELS",
    "SAMPLE_RATE",
    "SAMPLE_WIDTH",
    "SATELLITE_ABORT",
    "AssistPipelineSelect",
    "AudioSettings",
    "Pipeline",
    "PipelineEvent",
    "PipelineEventType",
    "PipelineNotFound",
    "PipelineStage",
    "VadSensitivity",
    "VadSensitivitySelect",
    "WakeWordSettings",
    "async_create_default_pipeline",
    "async_get_pipeline",
    "async_get_pipelines",
    "async_get_selected_pipeline_id",
    "async_pipeline_from_audio_stream",
    "async_setup_pipeline_store",
    "async_update_pipeline",
    "indexed_select_key",
)


def _migrate_debug_recording_dir(config: dict[str, Any]) -> dict[str, Any]:
    """Move the deprecated debug_recording_dir to debug_recording."""
    if (directory := config.pop(CONF_DEBUG_RECORDING_DIR, None)) is not None:
        debug_recording = config.setdefault(CONF_DEBUG_RECORDING, {})
        debug_recording.setdefault(CONF_ENABLED, True)
        debug_recording.setdefault(CONF_DIR, directory)
    return config


def _limits_need_temporary_directory(options: dict[str, Any]) -> dict[str, Any]:
    """Reject limits for a directory that is never cleaned up."""
    if CONF_DIR in options and (CONF_MAX_SIZE_MB in options or CONF_MAX_AGE in options):
        raise probatio.Invalid(
            "max_size_mb and max_age only apply to the temporary directory, "
            "remove dir to use them"
        )
    return options


CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.All(
            cv.deprecated(CONF_DEBUG_RECORDING_DIR),
            _migrate_debug_recording_dir,
            probatio.Schema(
                {
                    probatio.Optional(CONF_DEBUG_RECORDING): probatio.All(
                        probatio.Schema(
                            {
                                probatio.Optional(CONF_ENABLED): bool,
                                probatio.Optional(CONF_DIR): str,
                                probatio.Optional(CONF_MAX_SIZE_MB): probatio.All(
                                    probatio.Coerce(int), probatio.Range(min=1)
                                ),
                                probatio.Optional(
                                    CONF_MAX_AGE
                                ): cv.positive_time_period_dict,
                            }
                        ),
                        _limits_need_temporary_directory,
                    ),
                }
            ),
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Assist pipeline integration."""
    hass.data[DATA_CONFIG] = config.get(DOMAIN, {})
    default_directory = await hass.async_add_executor_job(
        prepare_default_directory, await instance_id.async_get(hass)
    )
    debug_recording = hass.data[KEY_DEBUG_RECORDING] = DebugRecording(
        hass, default_directory
    )
    cancel_prune = async_track_time_interval(
        hass, debug_recording.async_prune, timedelta(hours=1)
    )

    @callback
    def _async_stop(_: Event) -> None:
        cancel_prune()
        debug_recording.disable_all()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)

    # wake_word_id -> timestamp of last detection (monotonic_ns)
    hass.data[DATA_LAST_WAKE_UP] = {}

    await async_setup_pipeline_store(hass)
    async_register_websocket_api(hass)

    return True


async def async_pipeline_from_audio_stream(
    hass: HomeAssistant,
    *,
    context: Context,
    event_callback: PipelineEventCallback,
    stt_metadata: stt.SpeechMetadata,
    stt_stream: AsyncIterable[bytes],
    wake_word_phrase: str | None = None,
    wake_word_audio_ms: int | None = None,
    pipeline_id: str | None = None,
    conversation_id: str | None = None,
    tts_audio_output: str | dict[str, Any] | None = None,
    wake_word_settings: WakeWordSettings | None = None,
    audio_settings: AudioSettings | None = None,
    device_id: str | None = None,
    satellite_id: str | None = None,
    start_stage: PipelineStage = PipelineStage.STT,
    end_stage: PipelineStage = PipelineStage.TTS,
    conversation_extra_system_prompt: str | None = None,
) -> None:
    """Create an audio pipeline from an audio stream.

    Raises PipelineNotFound if no pipeline is found.
    """
    # The intent stage checks the owner with the input of the user.
    with chat_session.async_get_chat_session(
        hass, conversation_id, context=None
    ) as session:
        pipeline_input = PipelineInput(
            session=session,
            device_id=device_id,
            satellite_id=satellite_id,
            stt_metadata=stt_metadata,
            stt_stream=stt_stream,
            wake_word_phrase=wake_word_phrase,
            wake_word_audio_ms=wake_word_audio_ms,
            conversation_extra_system_prompt=conversation_extra_system_prompt,
            run=PipelineRun(
                hass,
                context=context,
                pipeline=async_get_pipeline(hass, pipeline_id=pipeline_id),
                start_stage=start_stage,
                end_stage=end_stage,
                event_callback=event_callback,
                tts_audio_output=tts_audio_output,
                wake_word_settings=wake_word_settings,
                audio_settings=audio_settings or AudioSettings(),
            ),
        )
        await pipeline_input.execute(validate=True)
