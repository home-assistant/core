"""Support for assist satellites in ESPHome."""

import asyncio
from collections.abc import AsyncIterable, Callable
from datetime import datetime
from functools import partial
import hashlib
from itertools import chain
import json
import logging
from pathlib import Path
import socket
from typing import Any, cast, override

from aioesphomeapi import (
    MediaPlayerFormatPurpose,
    MediaPlayerSupportedFormat,
    VoiceAssistantAnnounceFinished,
    VoiceAssistantAudioSettings,
    VoiceAssistantCommandFlag,
    VoiceAssistantEventType,
    VoiceAssistantExternalWakeWord,
    VoiceAssistantFeature,
    VoiceAssistantWakeWordAudio,
)
import probatio
from probatio.humanize import humanize_error

from homeassistant.components import assist_satellite, stt, tts, voice_support
from homeassistant.components.assist_pipeline import (
    SATELLITE_ABORT,
    AudioSettings,
    PipelineEvent,
    PipelineEventType,
    PipelineNotFound,
    PipelineStage,
    async_get_pipeline,
    indexed_select_key,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.network import get_url
from homeassistant.helpers.singleton import singleton
from homeassistant.util.hass_dict import HassKey

from .const import (
    ASSIST_SATELLITE_KEY,
    DOMAIN,
    TIMER_LIST_KEY,
    WAKE_WORD_SELECT_KEY,
    WAKE_WORDS_API_PATH,
    WAKE_WORDS_DIR_NAME,
)
from .entity import EsphomeAssistEntity, convert_api_error_ha_error
from .entry_data import ESPHomeConfigEntry
from .enum_mapper import EsphomeEnumMapper
from .ffmpeg_proxy import async_create_proxy_url
from .wav_parser import stream_wav

PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)

_VOICE_ASSISTANT_EVENT_TYPES: EsphomeEnumMapper[
    VoiceAssistantEventType, PipelineEventType
] = EsphomeEnumMapper(
    {
        VoiceAssistantEventType.VOICE_ASSISTANT_ERROR: PipelineEventType.ERROR,
        VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START: PipelineEventType.RUN_START,
        VoiceAssistantEventType.VOICE_ASSISTANT_RUN_END: PipelineEventType.RUN_END,
        VoiceAssistantEventType.VOICE_ASSISTANT_STT_START: PipelineEventType.STT_START,
        VoiceAssistantEventType.VOICE_ASSISTANT_STT_END: PipelineEventType.STT_END,
        VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_START: (
            PipelineEventType.INTENT_START
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_PROGRESS: (
            PipelineEventType.INTENT_PROGRESS
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_END: (
            PipelineEventType.INTENT_END
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_TTS_START: (
            PipelineEventType.TTS_START
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_TTS_END: (PipelineEventType.TTS_END),
        VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_START: (
            PipelineEventType.WAKE_WORD_START
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_END: (
            PipelineEventType.WAKE_WORD_END
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_REJECTED: (
            PipelineEventType.WAKE_WORD_REJECTED
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_STT_VAD_START: (
            PipelineEventType.STT_VAD_START
        ),
        VoiceAssistantEventType.VOICE_ASSISTANT_STT_VAD_END: (
            PipelineEventType.STT_VAD_END
        ),
    }
)

_ANNOUNCEMENT_TIMEOUT_SEC = 5 * 60  # 5 minutes
_AUDIO_BYTES_PER_MS = 32  # 16Khz 16-bit mono
# Buffered speaker audio and a follow-up run both come within this after idle
_RESUBSCRIBE_DELAY_SEC = 5.0
_CONFIG_TIMEOUT_SEC = 5
_WAKE_WORD_CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Required("type"): str,
        probatio.Required("wake_word"): str,
    },
    extra=probatio.ALLOW_EXTRA,
)
_DATA_WAKE_WORDS: HassKey[dict[str, VoiceAssistantExternalWakeWord]] = HassKey(
    "wake_word_cache"
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ESPHomeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Assist satellite entity."""
    entry_data = entry.runtime_data
    assert entry_data.device_info is not None
    if entry_data.device_info.voice_assistant_feature_flags_compat(
        entry_data.api_version
    ):
        async_add_entities([EsphomeAssistSatellite(entry)])


class EsphomeAssistSatellite(
    EsphomeAssistEntity, assist_satellite.AssistSatelliteEntity
):
    """Satellite running ESPHome."""

    entity_description = assist_satellite.AssistSatelliteEntityDescription(
        key=ASSIST_SATELLITE_KEY, translation_key=ASSIST_SATELLITE_KEY
    )

    _device_can_send_wake_word_audio = False
    _wake_word_audio_subscribed = False
    _unsubscribe_voice_assistant: Callable[[], None] | None = None

    def __init__(self, entry: ESPHomeConfigEntry) -> None:
        """Initialize satellite."""
        super().__init__(entry.runtime_data)

        self.config_entry = entry
        self.cli = self._entry_data.client

        self._is_running: bool = True
        self._run_pipeline_task: asyncio.Task[None] | None = None
        self._active_request_task: asyncio.Task[None] | None = None
        self._pipeline_lock = asyncio.Lock()
        self._forward_pipeline_events = True
        self._audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._tts_streaming_task: asyncio.Task | None = None
        self._udp_server: VoiceAssistantUDPServer | None = None
        self._udp_start_generation = 0

        # Empty config. Updated when added to HA.
        self._satellite_config = assist_satellite.AssistSatelliteConfiguration(
            available_wake_words=[], active_wake_words=[], max_active_wake_words=1
        )

        self._active_pipeline_index = 0
        self._active_audio_channel = 0
        self._audio_channel_fixed = False
        self._has_multi_channel_audio = False
        self._continues_conversation = False
        self._run_in_progress = False
        self._resubscribe_timer: CALLBACK_TYPE | None = None

    def _get_entity_id(
        self, suffix: str, platform: Platform = Platform.SELECT
    ) -> str | None:
        """Return the entity id for pipeline select, etc."""
        if self._entry_data.device_info is None:
            return None

        ent_reg = er.async_get(self.hass)
        return ent_reg.async_get_entity_id(
            platform,
            DOMAIN,
            f"{self._entry_data.device_info.mac_address}-{suffix}",
        )

    @property
    def _feature_flags(self) -> int:
        """Return the voice assistant features of the device."""
        assert self._entry_data.device_info is not None
        return self._entry_data.device_info.voice_assistant_feature_flags_compat(
            self._entry_data.api_version
        )

    @property
    def _announcement_format(self) -> MediaPlayerSupportedFormat | None:
        """Return the first announcement format of the media players."""
        return next(
            (
                supported_format
                for supported_format in chain(
                    *self._entry_data.media_player_formats.values()
                )
                if supported_format.purpose == MediaPlayerFormatPurpose.ANNOUNCEMENT
            ),
            None,
        )

    @property
    @override
    def pipeline_entity_id(self) -> str | None:
        """Return the entity ID of the pipeline to use for the next conversation."""
        return self.get_pipeline_entity(self._active_pipeline_index)

    def get_pipeline_entity(self, index: int) -> str | None:
        """Return the entity ID of a pipeline by index."""
        return self._get_entity_id(indexed_select_key("pipeline", index))

    def get_wake_word_entity(self, index: int) -> str | None:
        """Return the entity ID of a wake word by index."""
        return self._get_entity_id(indexed_select_key(WAKE_WORD_SELECT_KEY, index))

    @property
    @override
    def vad_sensitivity_entity_id(self) -> str | None:
        """Return the entity ID of the VAD sensitivity for the next conversation."""
        return self._get_entity_id("vad_sensitivity")

    @property
    @override
    def timer_list_entity_id(self) -> str | None:
        """Return the entity ID of the timer list that holds the device's timers."""
        return self._get_entity_id(TIMER_LIST_KEY, Platform.TIMER_LIST)

    @callback
    @override
    def async_get_configuration(
        self,
    ) -> assist_satellite.AssistSatelliteConfiguration:
        """Get the current satellite configuration."""
        return self._satellite_config

    @override
    async def async_set_configuration(
        self, config: assist_satellite.AssistSatelliteConfiguration
    ) -> None:
        """Set the current satellite configuration."""
        await self.cli.set_voice_assistant_configuration(
            active_wake_words=config.active_wake_words
        )
        _LOGGER.debug("Set active wake words: %s", config.active_wake_words)

        # Ensure configuration is updated
        await self._update_satellite_config()

    async def _update_satellite_config(self) -> None:
        """Get the latest satellite configuration from the device."""
        wake_words = await async_get_custom_wake_words(self.hass)
        if wake_words:
            _LOGGER.debug("Found custom wake words: %s", sorted(wake_words.keys()))

        try:
            config = await self.cli.get_voice_assistant_configuration(
                _CONFIG_TIMEOUT_SEC,
                external_wake_words=list(wake_words.values()),
            )
        except TimeoutError:
            # Placeholder config will be used
            return

        # Update available/active wake words
        self._satellite_config.available_wake_words = [
            assist_satellite.AssistSatelliteWakeWord(
                id=model.id,
                wake_word=model.wake_word,
                trained_languages=list(model.trained_languages),
            )
            for model in config.available_wake_words
        ]
        self._satellite_config.active_wake_words = list(config.active_wake_words)
        self._satellite_config.max_active_wake_words = config.max_active_wake_words
        _LOGGER.debug("Received satellite configuration: %s", self._satellite_config)

        # Inform listeners that config has been updated
        self._entry_data.async_assist_satellite_config_updated(self._satellite_config)

        # Which wake words are active is half of whether the audio is wanted,
        # and a device is subscribed before its configuration arrives.
        self._async_wake_word_audio_wanted_changed()

    @property
    def _wake_word_audio_wanted(self) -> bool:
        """Whether every active wake word supports verification."""
        config = self._satellite_config
        wake_word_phrases = {
            wake_word.id: wake_word.wake_word
            for wake_word in config.available_wake_words
        }
        return bool(config.active_wake_words) and all(
            voice_support.async_verifies_wake_word(
                self.hass, wake_word_phrases.get(wake_word, wake_word)
            )
            for wake_word in config.active_wake_words
        )

    @callback
    def _async_subscribe_voice_assistant(self) -> None:
        """Tell the device how to talk to us, and whether to send pre-roll."""
        self._wake_word_audio_subscribed = (
            self._device_can_send_wake_word_audio and self._wake_word_audio_wanted
        )
        self._unsubscribe_voice_assistant = self.cli.subscribe_voice_assistant(
            handle_start=self.handle_pipeline_start,
            handle_stop=self.handle_pipeline_stop,
            handle_audio=self.handle_audio,
            handle_announcement_finished=self.handle_announcement_finished,
            wake_word_audio=self._wake_word_audio_subscribed,
        )

    @callback
    def _async_unsubscribe_voice_assistant(self) -> None:
        if self._unsubscribe_voice_assistant is not None:
            self._unsubscribe_voice_assistant()
            self._unsubscribe_voice_assistant = None

    @property
    def _wake_word_audio_subscription_outdated(self) -> bool:
        """Whether the subscription asks for the wrong wake word audio."""
        if self._unsubscribe_voice_assistant is None:
            return False
        wanted = self._device_can_send_wake_word_audio and self._wake_word_audio_wanted
        return wanted != self._wake_word_audio_subscribed

    @property
    def _device_is_idle(self) -> bool:
        """Whether the device has no run open and plays nothing."""
        return (not self._run_in_progress) and (
            self.state == assist_satellite.AssistSatelliteState.IDLE
        )

    @callback
    def _async_cancel_resubscribe(self) -> None:
        if self._resubscribe_timer is not None:
            self._resubscribe_timer()
            self._resubscribe_timer = None

    @callback
    def _async_wake_word_audio_wanted_changed(self) -> None:
        """Subscribe again, now that the answer is different.

        The device is told once, in the handshake, so a person who turns
        verification on would otherwise wait for the device to reconnect
        before anything changed. Unsubscribing ends the run the device has
        open, so this waits until the device has been idle for a while.
        """
        self._async_cancel_resubscribe()
        if not self._wake_word_audio_subscription_outdated:
            return
        if not self._device_is_idle:
            _LOGGER.debug("Subscribing again once the device is idle")
            return
        self._resubscribe_timer = async_call_later(
            self.hass, _RESUBSCRIBE_DELAY_SEC, self._async_resubscribe
        )

    @callback
    def _async_resubscribe(self, _now: datetime) -> None:
        self._resubscribe_timer = None
        if not (self._wake_word_audio_subscription_outdated and self._device_is_idle):
            return
        _LOGGER.debug(
            "Wake word audio %s",
            "no longer wanted" if self._wake_word_audio_subscribed else "wanted now",
        )
        self._async_unsubscribe_voice_assistant()
        self._async_subscribe_voice_assistant()

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            voice_support.async_on_wake_words_changed(
                self.hass, self._async_wake_word_audio_wanted_changed
            )
        )

        feature_flags = self._feature_flags
        if feature_flags & VoiceAssistantFeature.API_AUDIO:
            # TCP audio
            self._device_can_send_wake_word_audio = bool(
                feature_flags & VoiceAssistantFeature.WAKE_WORD_AUDIO
            )
            self._async_subscribe_voice_assistant()
            self.async_on_remove(self._async_unsubscribe_voice_assistant)
            self.async_on_remove(self._async_cancel_resubscribe)
        else:
            # UDP audio
            self.async_on_remove(
                self.cli.subscribe_voice_assistant(
                    handle_start=self.handle_pipeline_start,
                    handle_stop=self.handle_pipeline_stop,
                    handle_announcement_finished=self.handle_announcement_finished,
                )
            )

        assert self._attr_supported_features is not None
        if feature_flags & VoiceAssistantFeature.ANNOUNCE:
            # Device supports announcements
            self._attr_supported_features |= (
                assist_satellite.AssistSatelliteEntityFeature.ANNOUNCE
            )

            # Block until config is retrieved.
            # If the device supports announcements, it will return a config.
            _LOGGER.debug("Waiting for satellite configuration")
            await self._update_satellite_config()

        if not (feature_flags & VoiceAssistantFeature.SPEAKER):
            # Will use media player for TTS/announcements
            self._update_tts_format()

        if feature_flags & VoiceAssistantFeature.START_CONVERSATION:
            self._attr_supported_features |= (
                assist_satellite.AssistSatelliteEntityFeature.START_CONVERSATION
            )

        if feature_flags & VoiceAssistantFeature.MULTI_CHANNEL_AUDIO:
            self._has_multi_channel_audio = True

        # Update wake word select when config is updated
        self.async_on_remove(
            self._entry_data.async_register_assist_satellite_set_wake_words_callback(
                self.async_set_wake_words
            )
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        await super().async_will_remove_from_hass()

        self._is_running = False
        self._stop_pipeline()

    @override
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Handle pipeline events."""
        # ESPHome applies events to the microphone stream it has open now.
        if not self._forward_pipeline_events:
            return

        try:
            event_type = _VOICE_ASSISTANT_EVENT_TYPES.from_hass(event.type)
        except KeyError:
            _LOGGER.debug("Received unknown pipeline event type: %s", event.type)
            return

        data_to_send: dict[str, Any] = {}
        if event_type == VoiceAssistantEventType.VOICE_ASSISTANT_STT_START:
            if (
                (not self._audio_channel_fixed)
                and self._has_multi_channel_audio
                and event.data
                and (audio_processing := event.data.get("audio_processing"))
            ):
                # Settings come from stt SpeechAudioProcessing
                if (audio_processing.get("prefers_auto_gain_enabled") is False) and (
                    audio_processing.get("prefers_noise_reduction_enabled") is False
                ):
                    # Use non-enhanced audio
                    self._active_audio_channel = 1

        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_STT_END:
            assert event.data is not None
            data_to_send = {"text": event.data["stt_output"]["text"]}
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_PROGRESS:
            if (
                not event.data
                or ("tts_start_streaming" not in event.data)
                or (not event.data["tts_start_streaming"])
            ):
                # ESPHome only needs to know if early TTS streaming is available
                return

            data_to_send = {"tts_start_streaming": "1"}
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_INTENT_END:
            assert event.data is not None
            intent_output = event.data["intent_output"]
            self._continues_conversation = bool(intent_output["continue_conversation"])
            data_to_send = {
                "conversation_id": intent_output["conversation_id"],
                "continue_conversation": str(
                    int(intent_output["continue_conversation"])
                ),
                "speech": intent_output["response"]["speech"]
                .get("plain", {})
                .get("speech", ""),
            }
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_TTS_START:
            assert event.data is not None
            data_to_send = {"text": event.data["tts_input"]}
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_TTS_END:
            assert event.data is not None
            if tts_output := event.data["tts_output"]:
                path = tts_output["url"]
                url = async_process_play_media_url(self.hass, path)
                data_to_send = {"url": url}

                if self._feature_flags & VoiceAssistantFeature.SPEAKER and (
                    stream := tts.async_get_stream(self.hass, tts_output["token"])
                ):
                    self._tts_streaming_task = (
                        self.config_entry.async_create_background_task(
                            self.hass,
                            self._stream_tts_audio(stream),
                            "esphome_voice_assistant_tts",
                        )
                    )
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_WAKE_WORD_END:
            assert event.data is not None
            if not event.data["wake_word_output"]:
                event_type = VoiceAssistantEventType.VOICE_ASSISTANT_ERROR
                data_to_send = {
                    "code": "no_wake_word",
                    "message": "No wake word detected",
                }
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_ERROR:
            assert event.data is not None
            # A reply that failed is not followed up
            self._continues_conversation = False
            data_to_send = {
                "code": event.data["code"],
                "message": event.data["message"],
            }
        elif event_type == VoiceAssistantEventType.VOICE_ASSISTANT_RUN_START:
            assert event.data is not None
            if tts_output := event.data.get("tts_output"):
                path = tts_output["url"]
                url = async_process_play_media_url(self.hass, path)
                data_to_send = {"url": url}

        self.cli.send_voice_assistant_event(event_type, data_to_send)

    @convert_api_error_ha_error
    @override
    async def async_announce(
        self, announcement: assist_satellite.AssistSatelliteAnnouncement
    ) -> None:
        """Announce media on the satellite.

        Should block until the announcement is done playing.
        """
        await self._do_announce(announcement, run_pipeline_after=False)

    @convert_api_error_ha_error
    @override
    async def async_start_conversation(
        self, start_announcement: assist_satellite.AssistSatelliteAnnouncement
    ) -> None:
        """Start a conversation from the satellite."""
        await self._do_announce(start_announcement, run_pipeline_after=True)

    async def _do_announce(
        self,
        announcement: assist_satellite.AssistSatelliteAnnouncement,
        run_pipeline_after: bool,
    ) -> None:
        """Announce media on the satellite.

        Optionally run a voice pipeline after the announcement has finished.
        """
        _LOGGER.debug(
            "Waiting for announcement to finished (message=%s, media_id=%s)",
            announcement.message,
            announcement.media_id,
        )
        media_id = announcement.media_id
        is_media_tts = announcement.media_id_source == "tts"
        preannounce_media_id = announcement.preannounce_media_id
        if (not is_media_tts) or preannounce_media_id:
            # Route media through the proxy
            if (format_to_use := self._announcement_format) is not None:
                assert (self.registry_entry is not None) and (
                    self.registry_entry.device_id is not None
                )

                make_proxy_url = partial(
                    async_create_proxy_url,
                    hass=self.hass,
                    device_id=self.registry_entry.device_id,
                    media_format=format_to_use.format,
                    rate=format_to_use.sample_rate or None,
                    channels=format_to_use.num_channels or None,
                    width=format_to_use.sample_bytes or None,
                )

                if not is_media_tts:
                    media_id = async_process_play_media_url(
                        self.hass, make_proxy_url(media_url=media_id)
                    )

                if preannounce_media_id:
                    preannounce_media_id = async_process_play_media_url(
                        self.hass, make_proxy_url(media_url=preannounce_media_id)
                    )

        await self.cli.send_voice_assistant_announcement_await_response(
            media_id,
            _ANNOUNCEMENT_TIMEOUT_SEC,
            announcement.message,
            start_conversation=run_pipeline_after,
            preannounce_media_id=preannounce_media_id or "",
        )

    async def handle_pipeline_start(
        self,
        conversation_id: str,
        flags: int,
        audio_settings: VoiceAssistantAudioSettings,
        wake_word_phrase: str | None,
        wake_word_audio: VoiceAssistantWakeWordAudio | None = None,
    ) -> int | None:
        """Handle pipeline run request."""
        self._run_in_progress = True
        self._async_cancel_resubscribe()
        self._forward_pipeline_events = False
        self._cancel_pipeline_request()
        self._stop_udp_server()
        audio_queue = self._audio_queue = asyncio.Queue()

        if self._tts_streaming_task is not None:
            # Cancel current TTS response
            self._tts_streaming_task.cancel()
            self._tts_streaming_task = None

        # API or UDP output audio
        port: int = 0
        feature_flags = self._feature_flags
        if (feature_flags & VoiceAssistantFeature.SPEAKER) and not (
            feature_flags & VoiceAssistantFeature.API_AUDIO
        ):
            port = await self._start_udp_server(audio_queue)
            _LOGGER.debug("Started UDP server on port %s", port)

        # Device triggered pipeline (wake word, etc.)
        if flags & VoiceAssistantCommandFlag.USE_WAKE_WORD:
            start_stage = PipelineStage.WAKE_WORD
        else:
            start_stage = PipelineStage.STT

        end_stage = PipelineStage.TTS

        if feature_flags & VoiceAssistantFeature.SPEAKER:
            # Stream WAV audio
            self._attr_tts_options = {
                TextToSpeechCommonOption.PREFERRED_FORMAT: "wav",
                TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 16000,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 1,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
            }
        else:
            # ANNOUNCEMENT format from media player
            self._update_tts_format()

        if not wake_word_phrase and wake_word_audio is not None:
            # The wake word selects hold phrases, not model IDs
            wake_word_phrase = next(
                (
                    wake_word.wake_word
                    for wake_word in self._satellite_config.available_wake_words
                    if wake_word.id == wake_word_audio.wake_word_id
                ),
                wake_word_audio.wake_word_id,
            )

        # Run the appropriate pipeline.
        self._active_pipeline_index = 0

        maybe_pipeline_index = 0
        while ww_entity_id := self.get_wake_word_entity(maybe_pipeline_index):
            if (
                ww_state := self.hass.states.get(ww_entity_id)
            ) and ww_state.state == wake_word_phrase:
                # First match
                self._active_pipeline_index = maybe_pipeline_index
                break

            # Try next wake word select
            maybe_pipeline_index += 1

        # A run that answers the satellite's question repeats the wake word
        # of the conversation. It keeps that wake word's pipeline, but nobody
        # said it again, so it is no wake-up of its own: one within the
        # duplicate wake-up cooldown would be refused. Only a satellite that
        # sends the audio of its wake-ups tells such a run from a wake-up.
        if (
            self._continues_conversation
            and self._wake_word_audio_subscribed
            and (start_stage == PipelineStage.STT)
            and (wake_word_audio is None)
        ):
            wake_word_phrase = None
        self._continues_conversation = False

        # A run starting at speech-to-text streams before STT_START, so it
        # picks its channel now; after a wake word stage, STT_START picks.
        self._active_audio_channel = 0
        self._audio_channel_fixed = start_stage == PipelineStage.STT
        if (
            self._audio_channel_fixed
            and self._has_multi_channel_audio
            and self._stt_prefers_unprocessed_audio()
        ):
            self._active_audio_channel = 1

        wake_word_audio_ms: int | None = None
        if wake_word_audio is not None:
            audio_bytes = (
                wake_word_audio.audio_bytes2
                if self._active_audio_channel == 1
                else wake_word_audio.audio_bytes
            )
            wake_word_audio_ms = audio_bytes // _AUDIO_BYTES_PER_MS

        _LOGGER.debug(
            "Running pipeline %s from %s to %s on audio channel %s",
            self._active_pipeline_index + 1,
            start_stage,
            end_stage,
            self._active_audio_channel,
        )

        # Satellites that leave out audio settings send 0, which would silence them
        volume_multiplier = (
            audio_settings.volume_multiplier
            if audio_settings.volume_multiplier > 0
            else 1.0
        )

        async def run_pipeline() -> None:
            task = asyncio.current_task()
            try:
                async with self._pipeline_lock:
                    self._active_request_task = task
                    self._forward_pipeline_events = True
                    await self.async_accept_pipeline_from_satellite(
                        audio_stream=self._wrap_audio_stream(audio_queue),
                        start_stage=start_stage,
                        end_stage=end_stage,
                        wake_word_phrase=wake_word_phrase,
                        wake_word_audio_ms=wake_word_audio_ms,
                        audio_settings=AudioSettings(
                            noise_suppression_level=audio_settings.noise_suppression_level,
                            auto_gain_dbfs=audio_settings.auto_gain,
                            volume_multiplier=volume_multiplier,
                        ),
                    )
                    # A legacy speaker receives the reply on the microphone's UDP socket.
                    if (
                        self._udp_server is not None
                        and self._tts_streaming_task is not None
                    ):
                        await self._tts_streaming_task
            finally:
                if self._active_request_task is task:
                    self._active_request_task = None
                    if audio_queue is not self._audio_queue:
                        # Playback from the replaced run can no longer report completion.
                        self.tts_response_finished()
                if audio_queue is self._audio_queue:
                    self.handle_pipeline_finished()

        self._run_pipeline_task = self.config_entry.async_create_background_task(
            self.hass, run_pipeline(), "esphome_assist_satellite_pipeline"
        )

        return port

    def _stt_prefers_unprocessed_audio(self) -> bool:
        """Return True if the pipeline's speech-to-text prefers unprocessed audio."""
        try:
            pipeline = async_get_pipeline(self.hass, self._resolve_pipeline())
        except PipelineNotFound:
            return False

        if (pipeline.stt_engine is None) or (
            (
                stt_engine := stt.async_get_speech_to_text_engine(
                    self.hass, pipeline.stt_engine
                )
            )
            is None
        ):
            return False

        # As the pipeline will ask at STT_START, which may depend on the language
        audio_processing = stt_engine.async_get_audio_processing(
            stt.SpeechMetadata(
                language=pipeline.stt_language
                or pipeline.language
                or self.hass.config.language,
                format=stt.AudioFormats.WAV,
                codec=stt.AudioCodecs.PCM,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            )
        )
        return (audio_processing.prefers_auto_gain_enabled is False) and (
            audio_processing.prefers_noise_reduction_enabled is False
        )

    async def handle_audio(self, data: bytes, data2: bytes | None = None) -> None:
        """Handle incoming audio chunk from API."""
        # Default to enhanced audio (channel 0)
        active_data = data

        if (
            self._has_multi_channel_audio
            and (data2 is not None)
            and (self._active_audio_channel == 1)
        ):
            # Non-enhanced audio (channel 1)
            active_data = data2

        self._audio_queue.put_nowait(active_data)

    async def handle_pipeline_stop(self, abort: bool) -> None:
        """Handle request for pipeline to stop."""
        if abort:
            # A conversation the satellite stopped is not followed up
            self._continues_conversation = False
            self._abort_pipeline()
        else:
            self._stop_pipeline()

    def handle_pipeline_finished(self) -> None:
        """Handle when pipeline has finished running."""
        self._stop_udp_server()
        self._active_pipeline_index = 0
        self._run_in_progress = False
        _LOGGER.debug("Pipeline finished")
        self._async_wake_word_audio_wanted_changed()

    @callback
    @override
    def _set_state(self, state: assist_satellite.AssistSatelliteState) -> None:
        super()._set_state(state)
        if state is assist_satellite.AssistSatelliteState.IDLE:
            self._async_wake_word_audio_wanted_changed()

    async def handle_announcement_finished(
        self, announce_finished: VoiceAssistantAnnounceFinished
    ) -> None:
        """Handle announcement finished message (also sent for TTS)."""
        self.tts_response_finished()

    @callback
    def async_set_wake_words(self, wake_word_ids: list[str]) -> None:
        """Set active wake words and update config on satellite."""
        self._satellite_config.active_wake_words = wake_word_ids
        self.config_entry.async_create_background_task(
            self.hass,
            self.async_set_configuration(self._satellite_config),
            "esphome_voice_assistant_set_config",
        )
        _LOGGER.debug("Setting active wake word(s): %s", wake_word_ids)

    def _update_tts_format(self) -> None:
        """Update the TTS format from the first media player."""
        if (supported_format := self._announcement_format) is None:
            return

        self._attr_tts_options = {
            TextToSpeechCommonOption.PREFERRED_FORMAT: supported_format.format,
        }

        if supported_format.sample_rate > 0:
            self._attr_tts_options[TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE] = (
                supported_format.sample_rate
            )

        if supported_format.num_channels > 0:
            self._attr_tts_options[
                TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS
            ] = supported_format.num_channels

        if supported_format.sample_bytes > 0:
            self._attr_tts_options[TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES] = (
                supported_format.sample_bytes
            )

    async def _stream_tts_audio(
        self,
        tts_result: tts.ResultStream,
        sample_rate: int = 16000,
        sample_width: int = 2,
        sample_channels: int = 1,
        samples_per_chunk: int = 512,
    ) -> None:
        """Stream TTS audio chunks to device via API or UDP."""
        self.cli.send_voice_assistant_event(
            VoiceAssistantEventType.VOICE_ASSISTANT_TTS_STREAM_START, {}
        )

        try:
            if not self._is_running:
                return

            if tts_result.extension != "wav":
                _LOGGER.error(
                    "Only WAV audio can be streamed, got %s", tts_result.extension
                )
                return

            seconds_in_chunk = samples_per_chunk / sample_rate
            start_time: float | None = None
            audio_duration_sent = 0.0

            async for chunk, is_last in stream_wav(
                tts_result.async_stream_result(),
                expected_format="pcm",
                expected_channels=sample_channels,
                expected_width=sample_width,
                expected_sample_rate=sample_rate,
                samples_per_chunk=samples_per_chunk,
            ):
                if not self._is_running:
                    break  # type: ignore[unreachable]

                if start_time is None:
                    start_time = asyncio.get_running_loop().time()

                self._send_tts_audio(chunk)

                audio_duration_sent += seconds_in_chunk

                if is_last:
                    break

                # The ring buffer in the remote device is fixed at 512ms.
                # We want to keep it at around 384ms (75% full) to prevent
                # the buffer from overflowing or underflowing.
                assert start_time is not None
                elapsed = asyncio.get_running_loop().time() - start_time
                if (wait_time := (audio_duration_sent - 0.384) - elapsed) > 0:
                    await asyncio.sleep(wait_time)

        except ValueError as err:
            _LOGGER.error("Error streaming WAV: %s", err)
        except asyncio.CancelledError:
            # A replacement request owns the satellite state once it starts.
            if self._tts_streaming_task is not asyncio.current_task():
                return
        finally:
            self.cli.send_voice_assistant_event(
                VoiceAssistantEventType.VOICE_ASSISTANT_TTS_STREAM_END, {}
            )

        # State change
        self.tts_response_finished()

    def _send_tts_audio(self, payload: bytes) -> None:
        """Send TTS audio via API or UDP."""
        if self._udp_server is not None:
            self._udp_server.send_audio_bytes(payload)
        else:
            self.cli.send_voice_assistant_audio(payload)

    @staticmethod
    async def _wrap_audio_stream(
        queue: asyncio.Queue[bytes | None],
    ) -> AsyncIterable[bytes]:
        """Yield audio chunks from the queue until None."""
        while True:
            chunk = await queue.get()
            if chunk is None:
                break

            # The device can send an empty frame in the middle of the audio
            if not chunk:
                continue

            yield chunk

    def _stop_pipeline(self) -> None:
        """Request pipeline to be stopped by ending the audio stream."""
        self._audio_queue.put_nowait(None)
        _LOGGER.debug("Requested pipeline stop")

    def _cancel_pipeline_request(self, reason: str | None = None) -> None:
        """Invalidate pending UDP setup and cancel the pipeline request once."""
        self._udp_start_generation += 1
        if (task := self._run_pipeline_task) is not None and not task.cancelling():
            task.cancel(reason)

    @override
    async def _cancel_running_pipeline(self) -> None:
        """Finish outstanding requests before starting a satellite action."""
        request = self._run_pipeline_task
        # Accepting a pipeline also calls this hook from inside the request task.
        accepting = self._active_request_task is asyncio.current_task()
        if request is None or accepting:
            await super()._cancel_running_pipeline()
        else:
            self._cancel_pipeline_request()
            # A queued request can finish before the active request releases its playback state.
            pending = [
                task
                for task in (request, self._active_request_task)
                if task is not None and not task.done()
            ]
            if pending:
                await asyncio.wait(pending)

        if not accepting:
            # The action replaces any conversation the satellite would follow
            # up, including one the cancelled run asked for
            self._continues_conversation = False

    def _abort_pipeline(self) -> None:
        """Request pipeline to be aborted (no further processing)."""
        _LOGGER.debug("Requested pipeline abort")
        self._audio_queue.put_nowait(None)
        self._cancel_pipeline_request(SATELLITE_ABORT)

    async def _start_udp_server(self, audio_queue: asyncio.Queue[bytes | None]) -> int:
        """Start a UDP server on a random free port."""
        generation = self._udp_start_generation
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        sock.bind(("", 0))  # random free port

        (
            _transport,
            protocol,
        ) = await asyncio.get_running_loop().create_datagram_endpoint(
            partial(VoiceAssistantUDPServer, audio_queue), sock=sock
        )

        assert isinstance(protocol, VoiceAssistantUDPServer)
        if generation != self._udp_start_generation:
            protocol.close()
            raise asyncio.CancelledError
        self._udp_server = protocol

        # Return port
        return cast(int, sock.getsockname()[1])

    def _stop_udp_server(self) -> None:
        """Stop the UDP server if it's running."""
        if self._udp_server is None:
            return

        try:
            self._udp_server.close()
        finally:
            self._udp_server = None

        _LOGGER.debug("Stopped UDP server")


class VoiceAssistantUDPServer(asyncio.DatagramProtocol):
    """Receive UDP packets and forward them to the audio queue."""

    transport: asyncio.DatagramTransport | None = None
    remote_addr: tuple[str, int] | None = None

    def __init__(
        self, audio_queue: asyncio.Queue[bytes | None], *args: Any, **kwargs: Any
    ) -> None:
        """Initialize protocol."""
        super().__init__(*args, **kwargs)
        self._audio_queue = audio_queue

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Store transport for later use."""
        self.transport = cast(asyncio.DatagramTransport, transport)

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Handle incoming UDP packet."""
        if self.remote_addr is None:
            self.remote_addr = addr

        self._audio_queue.put_nowait(data)

    @override
    def error_received(self, exc: Exception) -> None:
        """Handle when a send or receive operation raises an OSError.

        (Other than BlockingIOError or InterruptedError.)
        """
        _LOGGER.error("ESPHome Voice Assistant UDP server error received: %s", exc)

        # Stop pipeline
        self._audio_queue.put_nowait(None)

    def close(self) -> None:
        """Close the receiver."""
        if self.transport is not None:
            self.transport.close()

        self.remote_addr = None

    def send_audio_bytes(self, data: bytes) -> None:
        """Send bytes to the device via UDP."""
        if self.transport is None:
            _LOGGER.error("No transport to send audio to")
            return

        if self.remote_addr is None:
            _LOGGER.error("No address to send audio to")
            return

        self.transport.sendto(data, self.remote_addr)


async def async_get_custom_wake_words(
    hass: HomeAssistant,
) -> dict[str, VoiceAssistantExternalWakeWord]:
    """Get available custom wake words."""
    return await hass.async_add_executor_job(_get_custom_wake_words, hass)


@singleton(_DATA_WAKE_WORDS)
def _get_custom_wake_words(
    hass: HomeAssistant,
) -> dict[str, VoiceAssistantExternalWakeWord]:
    """Get available custom wake words (singleton)."""
    wake_words_dir = Path(hass.config.path(WAKE_WORDS_DIR_NAME))
    wake_words: dict[str, VoiceAssistantExternalWakeWord] = {}

    # Look for config/model files
    for config_path in wake_words_dir.glob("*.json"):
        wake_word_id = config_path.stem
        model_path = config_path.with_suffix(".tflite")
        if not model_path.exists():
            # Missing model file
            continue

        with open(config_path, encoding="utf-8") as config_file:
            try:
                config_dict = json.load(config_file)
            except ValueError as err:
                _LOGGER.debug(
                    "Invalid wake word config: path=%s, error=%s", config_path, err
                )
                continue

            try:
                config = _WAKE_WORD_CONFIG_SCHEMA(config_dict)
            except probatio.Invalid as err:
                # Invalid config
                _LOGGER.debug(
                    "Invalid wake word config: path=%s, error=%s",
                    config_path,
                    humanize_error(config_dict, err),
                )
                continue

            with open(model_path, "rb") as model_file:
                model_hash = hashlib.sha256(model_file.read()).hexdigest()

            model_size = model_path.stat().st_size
            config_rel_path = config_path.relative_to(wake_words_dir)

            # Only intended for the internal network
            base_url = get_url(hass, prefer_external=False, allow_cloud=False)

            wake_words[wake_word_id] = VoiceAssistantExternalWakeWord.from_dict(
                {
                    "id": wake_word_id,
                    "wake_word": config["wake_word"],
                    "trained_languages": config_dict.get("trained_languages", []),
                    "model_type": config["type"],
                    "model_size": model_size,
                    "model_hash": model_hash,
                    "url": f"{base_url}{WAKE_WORDS_API_PATH}/{config_rel_path}",
                }
            )

    return wake_words


async def async_setup(hass: HomeAssistant) -> None:
    """Set up the satellite."""
    wake_words_dir = Path(hass.config.path(WAKE_WORDS_DIR_NAME))

    # Satellites will pull model files over HTTP
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                url_path=WAKE_WORDS_API_PATH,
                path=str(wake_words_dir),
            )
        ]
    )
