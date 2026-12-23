"""Assist pipeline Websocket API."""

import asyncio
import base64
from collections.abc import AsyncGenerator, Callable
import contextlib
from datetime import timedelta
from http import HTTPStatus
import logging
import math
from typing import Any, Final

from aiohttp import web
import audioop  # pylint: disable=deprecated-module
import probatio

from homeassistant.components import conversation, stt, tts, websocket_api
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.const import ATTR_DEVICE_ID, ATTR_SECONDS, MATCH_ALL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import chat_session, entity_registry as er
from homeassistant.util import language as language_util

from .const import (
    DEFAULT_PIPELINE_TIMEOUT,
    DEFAULT_WAKE_WORD_TIMEOUT,
    EVENT_RECORDING,
    SAMPLE_CHANNELS,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
)
from .debug_recording import DEFAULT_RECORDING_MINUTES, KEY_DEBUG_RECORDING
from .error import PipelineError, PipelineNotFound
from .models import (
    AudioSettings,
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
    WakeWordSettings,
)
from .pipeline import async_get_pipeline
from .run import PipelineInput, PipelineRun
from .runtime import KEY_ASSIST_PIPELINE, DeviceAudioQueue

_LOGGER = logging.getLogger(__name__)

CAPTURE_RATE: Final = 16000
CAPTURE_WIDTH: Final = 2
CAPTURE_CHANNELS: Final = 1
MAX_CAPTURE_TIMEOUT: Final = 60.0
RECORDING_URL_EXPIRATION: Final = timedelta(minutes=5)


class DebugRecordingView(HomeAssistantView):
    """Serve the debug WAV recordings of a pipeline run to admins."""

    url = "/api/assist_pipeline/debug/{pipeline_id}/{pipeline_run_id}/{name}.wav"
    name = "api:assist_pipeline:debug_recording"

    async def get(
        self,
        request: web.Request,
        pipeline_id: str,
        pipeline_run_id: str,
        name: str,
    ) -> web.StreamResponse:
        """Return a recorded WAV file."""
        if not request[KEY_HASS_USER].is_admin:
            raise Unauthorized

        hass = request.app[KEY_HASS]
        pipeline_runs = hass.data[KEY_ASSIST_PIPELINE].pipeline_debug.get(pipeline_id)
        run_debug = pipeline_runs.get(pipeline_run_id) if pipeline_runs else None
        if (
            run_debug is None
            or run_debug.recording_dir is None
            or name not in run_debug.recordings
        ):
            return web.Response(status=HTTPStatus.NOT_FOUND)

        path = run_debug.recording_dir / f"{name}.wav"
        if not await hass.async_add_executor_job(path.is_file):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})


MAX_RECORDING_MINUTES: Final = 7 * 24 * 60


@callback
def async_register_websocket_api(hass: HomeAssistant) -> None:
    """Register the websocket API."""
    websocket_api.async_register_command(hass, websocket_run)
    websocket_api.async_register_command(hass, websocket_list_languages)
    websocket_api.async_register_command(hass, websocket_list_runs)
    websocket_api.async_register_command(hass, websocket_list_devices)
    websocket_api.async_register_command(hass, websocket_get_run)
    websocket_api.async_register_command(hass, websocket_get_debug_recording)
    websocket_api.async_register_command(hass, websocket_set_debug_recording)
    websocket_api.async_register_command(hass, websocket_device_capture)
    hass.http.register_view(DebugRecordingView())


@websocket_api.websocket_command(
    probatio.All(
        websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend(
            {
                probatio.Required("type"): "assist_pipeline/run",
                # pylint: disable-next=unnecessary-lambda
                probatio.Required("start_stage"): lambda val: PipelineStage(val),
                # pylint: disable-next=unnecessary-lambda
                probatio.Required("end_stage"): lambda val: PipelineStage(val),
                probatio.Optional("input"): dict,
                probatio.Optional("pipeline"): str,
                probatio.Optional("conversation_id"): probatio.Any(str, None),
                probatio.Optional("device_id"): probatio.Any(str, None),
                probatio.Optional("timeout"): probatio.Any(int, float),
            },
        ),
        probatio.TaggedUnion(
            "start_stage",
            {
                PipelineStage.WAKE_WORD.value: probatio.Schema(
                    {
                        probatio.Required("input"): {
                            probatio.Required("sample_rate"): int,
                            probatio.Optional("timeout"): probatio.Any(int, float),
                            probatio.Optional("audio_seconds_to_buffer"): probatio.Any(
                                int, float
                            ),
                            # Audio enhancement
                            probatio.Optional("noise_suppression_level"): int,
                            probatio.Optional("auto_gain_dbfs"): int,
                            probatio.Optional("volume_multiplier"): float,
                            # Advanced use cases/testing
                            probatio.Optional("no_vad"): bool,
                        }
                    },
                    extra=probatio.ALLOW_EXTRA,
                ),
                PipelineStage.STT.value: probatio.Schema(
                    {
                        probatio.Required("input"): {
                            probatio.Required("sample_rate"): int,
                            probatio.Optional("wake_word_phrase"): str,
                        }
                    },
                    extra=probatio.ALLOW_EXTRA,
                ),
                PipelineStage.INTENT.value: probatio.Schema(
                    {probatio.Required("input"): {"text": str}},
                    extra=probatio.ALLOW_EXTRA,
                ),
                PipelineStage.TTS.value: probatio.Schema(
                    {probatio.Required("input"): {"text": str}},
                    extra=probatio.ALLOW_EXTRA,
                ),
            },
        ),
    ),
)
@websocket_api.async_response
async def websocket_run(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Run a pipeline."""
    pipeline_id = msg.get("pipeline")
    try:
        pipeline = async_get_pipeline(hass, pipeline_id=pipeline_id)
    except PipelineNotFound:
        connection.send_error(
            msg["id"],
            "pipeline-not-found",
            f"Pipeline not found: id={pipeline_id}",
        )
        return

    timeout = msg.get("timeout", DEFAULT_PIPELINE_TIMEOUT)
    start_stage = PipelineStage(msg["start_stage"])
    end_stage = PipelineStage(msg["end_stage"])
    handler_id: int | None = None
    unregister_handler: Callable[[], None] | None = None
    wake_word_settings: WakeWordSettings | None = None
    audio_settings: AudioSettings | None = None

    # Arguments to PipelineInput
    input_args: dict[str, Any] = {
        "device_id": msg.get("device_id"),
    }

    if start_stage in (PipelineStage.WAKE_WORD, PipelineStage.STT):
        # Audio pipeline that will receive audio as binary websocket messages
        msg_input = msg["input"]
        audio_queue: asyncio.Queue[bytes] = asyncio.Queue()
        incoming_sample_rate = msg_input["sample_rate"]
        wake_word_phrase: str | None = None

        if start_stage == PipelineStage.WAKE_WORD:
            wake_word_settings = WakeWordSettings(
                timeout=msg["input"].get("timeout", DEFAULT_WAKE_WORD_TIMEOUT),
                audio_seconds_to_buffer=msg_input.get("audio_seconds_to_buffer", 0),
            )
        elif start_stage == PipelineStage.STT:
            wake_word_phrase = msg["input"].get("wake_word_phrase")

        async def stt_stream() -> AsyncGenerator[bytes]:
            state = None

            # Yield until we receive an empty chunk
            while chunk := await audio_queue.get():
                if incoming_sample_rate != SAMPLE_RATE:
                    chunk, state = audioop.ratecv(
                        chunk,
                        SAMPLE_WIDTH,
                        SAMPLE_CHANNELS,
                        incoming_sample_rate,
                        SAMPLE_RATE,
                        state,
                    )
                yield chunk

        def handle_binary(
            _hass: HomeAssistant,
            _connection: websocket_api.ActiveConnection,
            data: bytes,
        ) -> None:
            # Forward to STT audio stream
            audio_queue.put_nowait(data)

        handler_id, unregister_handler = connection.async_register_binary_handler(
            handle_binary
        )

        # Audio input must be raw PCM at 16Khz with 16-bit mono samples
        input_args["stt_metadata"] = stt.SpeechMetadata(
            language=pipeline.stt_language or pipeline.language,
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        )
        input_args["stt_stream"] = stt_stream()
        input_args["wake_word_phrase"] = wake_word_phrase

        # Audio settings
        audio_settings = AudioSettings(
            noise_suppression_level=msg_input.get("noise_suppression_level", 0),
            auto_gain_dbfs=msg_input.get("auto_gain_dbfs", 0),
            volume_multiplier=msg_input.get("volume_multiplier", 1.0),
            is_vad_enabled=not msg_input.get("no_vad", False),
        )
    elif start_stage == PipelineStage.INTENT:
        # Input to conversation agent
        input_args["intent_input"] = msg["input"]["text"]
    elif start_stage == PipelineStage.TTS:
        # Input to text-to-speech system
        input_args["tts_input"] = msg["input"]["text"]

    @callback
    def send_validation_error(error: PipelineError) -> None:
        """Report an invalid run, which does not use its binary handler."""
        if unregister_handler is not None:
            unregister_handler()
        # Report more specific error when possible
        connection.send_error(msg["id"], error.code, error.message)

    try:
        input_args["run"] = PipelineRun(
            hass,
            context=connection.context(msg),
            pipeline=pipeline,
            start_stage=start_stage,
            end_stage=end_stage,
            event_callback=lambda event: connection.send_event(msg["id"], event),
            runner_data={
                "stt_binary_handler_id": handler_id,
                "timeout": timeout,
            },
            wake_word_settings=wake_word_settings,
            audio_settings=audio_settings or AudioSettings(),
        )
    except PipelineError as error:
        send_validation_error(error)
        return

    # The intent stage checks the owner with the input of the user.
    with chat_session.async_get_chat_session(
        hass, msg.get("conversation_id"), context=None
    ) as session:
        input_args["session"] = session
        pipeline_input = PipelineInput(**input_args)

        try:
            await pipeline_input.validate()
        except PipelineError as error:
            send_validation_error(error)
            return

        # Confirm subscription
        connection.send_result(msg["id"])

        run_task = hass.async_create_task(pipeline_input.execute())

        # Cancel pipeline if user unsubscribes
        connection.subscriptions[msg["id"]] = run_task.cancel

        try:
            # Task contains a timeout
            async with asyncio.timeout(timeout):
                await run_task
        except TimeoutError:
            pipeline_input.run.process_event(
                PipelineEvent(
                    PipelineEventType.ERROR,
                    {"code": "timeout", "message": "Timeout running pipeline"},
                )
            )
        finally:
            if unregister_handler is not None:
                # Unregister binary handler
                unregister_handler()


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "assist_pipeline/pipeline_debug/list",
        probatio.Required("pipeline_id"): str,
    }
)
def websocket_list_runs(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List pipeline runs for which debug data is available."""
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id = msg["pipeline_id"]

    if pipeline_id not in pipeline_data.pipeline_debug:
        connection.send_result(msg["id"], {"pipeline_runs": []})
        return

    pipeline_debug = pipeline_data.pipeline_debug[pipeline_id]

    connection.send_result(
        msg["id"],
        {
            "pipeline_runs": [
                {
                    "pipeline_run_id": pipeline_run_id,
                    "timestamp": pipeline_run.timestamp,
                }
                for pipeline_run_id, pipeline_run in pipeline_debug.items()
            ]
        },
    )


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "assist_pipeline/device/list",
    }
)
def websocket_list_devices(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List assist devices."""
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    ent_reg = er.async_get(hass)
    connection.send_result(
        msg["id"],
        [
            {
                "device_id": device_id,
                "pipeline_entity": ent_reg.async_get_entity_id(
                    "select", info.domain, f"{info.unique_id_prefix}-pipeline"
                ),
            }
            for device_id, info in pipeline_data.pipeline_devices.items()
        ],
    )


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "assist_pipeline/pipeline_debug/get",
        probatio.Required("pipeline_id"): str,
        probatio.Required("pipeline_run_id"): str,
    }
)
def websocket_get_run(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Get debug data for a pipeline run."""
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    pipeline_id = msg["pipeline_id"]
    pipeline_run_id = msg["pipeline_run_id"]

    if pipeline_id not in pipeline_data.pipeline_debug:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            f"pipeline_id {pipeline_id} not found",
        )
        return

    pipeline_debug = pipeline_data.pipeline_debug[pipeline_id]

    if pipeline_run_id not in pipeline_debug:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            f"pipeline_run_id {pipeline_run_id} not found",
        )
        return

    run_debug = pipeline_debug[pipeline_run_id]
    connection.send_result(
        msg["id"],
        {
            "events": run_debug.events,
            "recordings": [
                {
                    "name": name,
                    "stage": stage,
                    "url": async_sign_path(
                        hass,
                        DebugRecordingView.url.format(
                            pipeline_id=pipeline_id,
                            pipeline_run_id=pipeline_run_id,
                            name=name,
                        ),
                        RECORDING_URL_EXPIRATION,
                    ),
                }
                for name, stage in run_debug.recordings.items()
            ],
        },
    )


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "assist_pipeline/debug_recording/get"}
)
def websocket_get_debug_recording(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Get the state of debug recording."""
    connection.send_result(msg["id"], _debug_recording_state(hass))


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "assist_pipeline/debug_recording/set",
        probatio.Required("pipeline_id"): str,
        probatio.Required("enabled"): bool,
        probatio.Optional("minutes", default=DEFAULT_RECORDING_MINUTES): probatio.All(
            int, probatio.Range(min=1, max=MAX_RECORDING_MINUTES)
        ),
    }
)
def websocket_set_debug_recording(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Switch debug recording of a pipeline on for a limited time, or off."""
    debug_recording = hass.data[KEY_DEBUG_RECORDING]
    if debug_recording.yaml_directory:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_ALLOWED,
            "debug_recording_dir is set in configuration.yaml",
        )
        return

    pipeline_id = msg["pipeline_id"]
    if not msg["enabled"]:
        debug_recording.disable(pipeline_id)
    else:
        try:
            async_get_pipeline(hass, pipeline_id)
        except PipelineNotFound, ValueError:
            connection.send_error(
                msg["id"],
                websocket_api.ERR_NOT_FOUND,
                f"pipeline_id {pipeline_id} not found",
            )
            return
        debug_recording.enable(pipeline_id, timedelta(minutes=msg["minutes"]))
    connection.send_result(msg["id"], _debug_recording_state(hass))


def _debug_recording_state(hass: HomeAssistant) -> dict[str, Any]:
    """Return the debug recording state for the websocket API."""
    debug_recording = hass.data[KEY_DEBUG_RECORDING]
    return {
        "configured_in_yaml": debug_recording.yaml_directory is not None,
        "directory": debug_recording.directory,
        "pipelines": {
            pipeline_id: expires_at.isoformat()
            for pipeline_id, expires_at in debug_recording.expires_at.items()
        },
    }


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "assist_pipeline/language/list",
    }
)
@callback
def websocket_list_languages(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List languages which are supported by a complete pipeline.

    This will return a list of languages which are supported by at least one stt, tts
    and conversation engine respectively.
    """
    conv_language_tags = conversation.async_get_conversation_languages(hass)
    stt_language_tags = stt.async_get_speech_to_text_languages(hass)
    tts_language_tags = tts.async_get_text_to_speech_languages(hass)
    pipeline_languages: set[str] | None = None

    if conv_language_tags and conv_language_tags != MATCH_ALL:
        languages = set()
        for language_tag in conv_language_tags:
            dialect = language_util.Dialect.parse(language_tag)
            languages.add(dialect.language)
        pipeline_languages = languages

    if stt_language_tags:
        languages = set()
        for language_tag in stt_language_tags:
            dialect = language_util.Dialect.parse(language_tag)
            languages.add(dialect.language)
        if pipeline_languages is not None:
            pipeline_languages = language_util.intersect(pipeline_languages, languages)
        else:
            pipeline_languages = languages

    if tts_language_tags:
        languages = set()
        for language_tag in tts_language_tags:
            dialect = language_util.Dialect.parse(language_tag)
            languages.add(dialect.language)
        if pipeline_languages is not None:
            pipeline_languages = language_util.intersect(pipeline_languages, languages)
        else:
            pipeline_languages = languages

    connection.send_result(
        msg["id"],
        {
            "languages": (
                sorted(pipeline_languages) if pipeline_languages else pipeline_languages
            )
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "assist_pipeline/device/capture",
        probatio.Required("device_id"): str,
        probatio.Required("timeout"): probatio.All(
            # 0 < timeout <= MAX_CAPTURE_TIMEOUT
            probatio.Coerce(float),
            probatio.Range(min=0, min_included=False, max=MAX_CAPTURE_TIMEOUT),
        ),
    }
)
@websocket_api.async_response
async def websocket_device_capture(
    hass: HomeAssistant,
    connection: websocket_api.connection.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Capture raw audio from a satellite device and forward to client."""
    pipeline_data = hass.data[KEY_ASSIST_PIPELINE]
    device_id = msg["device_id"]

    # Number of seconds to record audio in wall clock time
    timeout_seconds = msg["timeout"]

    # We don't know the chunk size, so the upper bound is calculated assuming a
    # single sample (16 bits) per queue item.
    max_queue_items = (
        # +1 for None to signal end
        math.ceil(timeout_seconds * CAPTURE_RATE) + 1
    )

    audio_queue = DeviceAudioQueue(queue=asyncio.Queue(maxsize=max_queue_items))

    # Running simultaneous captures for a single device will not work by design.
    # The new capture will cause the old capture to stop.
    if (
        old_audio_queue := pipeline_data.device_audio_queues.pop(device_id, None)
    ) is not None:
        with contextlib.suppress(asyncio.QueueFull):
            # Signal other websocket command that we're taking over
            old_audio_queue.queue.put_nowait(None)

    # Only one client can be capturing audio at a time
    pipeline_data.device_audio_queues[device_id] = audio_queue

    def clean_up_queue() -> None:
        # Clean up our audio queue
        maybe_audio_queue = pipeline_data.device_audio_queues.get(device_id)
        if (maybe_audio_queue is not None) and (maybe_audio_queue.id == audio_queue.id):
            # Only pop if this is our queue
            pipeline_data.device_audio_queues.pop(device_id)

    # Unsubscribe cleans up queue
    connection.subscriptions[msg["id"]] = clean_up_queue

    # Audio will follow as events
    connection.send_result(msg["id"])

    # Record to logbook
    hass.bus.async_fire(
        EVENT_RECORDING,
        {
            ATTR_DEVICE_ID: device_id,
            ATTR_SECONDS: timeout_seconds,
        },
    )

    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout_seconds):
                while True:
                    # Send audio chunks encoded as base64
                    audio_bytes = await audio_queue.queue.get()
                    if audio_bytes is None:
                        # Signal to stop
                        break

                    connection.send_event(
                        msg["id"],
                        {
                            "type": "audio",
                            "rate": CAPTURE_RATE,  # hertz
                            "width": CAPTURE_WIDTH,  # bytes
                            "channels": CAPTURE_CHANNELS,
                            "audio": base64.b64encode(audio_bytes).decode("ascii"),
                        },
                    )

        # Capture has ended
        connection.send_event(
            msg["id"], {"type": "end", "overflow": audio_queue.overflow}
        )
    finally:
        clean_up_queue()
