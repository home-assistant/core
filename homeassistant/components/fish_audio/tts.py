"""TTS platform for the Fish Audio integration."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from enum import StrEnum
import logging
from typing import Any, override

from fishaudio.exceptions import (
    APIConnectionError,
    APIError,
    AuthenticationError,
    PaymentRequiredError,
    PermissionError as FishAudioPermissionError,
    RateLimitError,
    WebSocketError,
)
from fishaudio.types import LatencyMode

from homeassistant.components.tts import (
    TextToSpeechEntity,
    TTSAudioRequest,
    TTSAudioResponse,
    TtsAudioType,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.hass_dict import HassKey

from .const import (
    BACKEND_MODELS,
    CONF_BACKEND,
    CONF_LATENCY,
    CONF_SPEED,
    CONF_VOICE_ID,
    DEFAULT_SPEED,
    DOMAIN,
    MAX_SPEED,
    MIN_SPEED,
    TTS_SUPPORTED_LANGUAGES,
)
from .error import UnexpectedError
from .types import FishAudioConfigEntry

PARALLEL_UPDATES = 1
_LOGGER = logging.getLogger(__name__)

# Fish Audio limits concurrent requests per account (5 on the entry tier),
# shared with its other API calls; an open WebSocket holds a slot.
MAX_CONCURRENT_REQUESTS = 3
# Per config entry, kept across reloads: entities from before a reload can
# still be streaming.
_REQUEST_LIMITS: HassKey[dict[str, asyncio.Semaphore]] = HassKey(
    f"{DOMAIN}_request_limits"
)

# A safety net, not a normal limit: once speech has started, give up on a
# message whose producer stalls, releasing the request slot. The assist
# pipeline ends the message even when the agent fails, so this only matters
# for a producer that hangs. Long enough for any tool call a voice answer
# waits on.
MESSAGE_IDLE_TIMEOUT = 300

# Not a user-facing option: part of default_options only, so that changing the
# voice's model invalidates cached audio.
_CONFIGURED_BACKEND = "configured_backend"

_API_ERRORS: dict[type[APIError], str] = {
    AuthenticationError: "Invalid Fish Audio API key",
    PaymentRequiredError: "Fish Audio account has insufficient credits",
    FishAudioPermissionError: (
        "Fish Audio API key is not allowed to use this voice or model"
    ),
    RateLimitError: "Rate limited by Fish Audio",
}


async def _rest_of_message(
    iterator: AsyncIterator[str], errors: list[Exception]
) -> AsyncGenerator[str]:
    """Yield the rest of a message, ending early if it fails or stops arriving.

    Deliberately not left to the SDK: it re-raises a failure at once, which
    drops the text already sent. Ending normally lets Fish Audio speak that
    text; the error is recorded for the caller to raise once the audio is done.
    """
    while True:
        timeout = asyncio.timeout(MESSAGE_IDLE_TIMEOUT)
        try:
            async with timeout:
                text = await anext(iterator)
        except StopAsyncIteration:
            return
        except Exception as err:  # noqa: BLE001
            if isinstance(err, TimeoutError) and timeout.expired():
                idle = HomeAssistantError(
                    f"No more text received for {MESSAGE_IDLE_TIMEOUT} seconds"
                )
                idle.__cause__ = err
                err = idle
            errors.append(err)
            return
        yield text


async def _prepend[T](first: T, rest: AsyncIterator[T]) -> AsyncGenerator[T]:
    """Yield first, then the rest."""
    yield first
    async for item in rest:
        yield item


class FishAudioTextToSpeechOption(StrEnum):
    """Store keys for the Fish Audio text-to-speech options."""

    BACKEND = "backend"
    LATENCY = "latency"
    SPEED = "speed"
    VOICE_ID = "voice_id"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FishAudioConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Fish Audio TTS platform."""
    _LOGGER.debug("Setting up Fish Audio TTS platform")
    semaphore = hass.data.setdefault(_REQUEST_LIMITS, {}).setdefault(
        entry.entry_id, asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    )

    _LOGGER.debug("Entry: %s", entry)
    # Iterate over values
    for subentry in entry.subentries.values():
        _LOGGER.debug("Subentry: %s", subentry)
        if subentry.subentry_type != "tts":
            continue
        async_add_entities(
            [FishAudioTTSEntity(entry, subentry, semaphore)],
            config_subentry_id=subentry.subentry_id,
        )


class FishAudioTTSEntity(TextToSpeechEntity):
    """Fish Audio TTS entity."""

    _attr_has_entity_name = True
    _attr_supported_options = [
        FishAudioTextToSpeechOption.VOICE_ID,
        FishAudioTextToSpeechOption.BACKEND,
        FishAudioTextToSpeechOption.LATENCY,
        FishAudioTextToSpeechOption.SPEED,
    ]

    def __init__(
        self,
        entry: FishAudioConfigEntry,
        sub_entry: ConfigSubentry,
        semaphore: asyncio.Semaphore,
    ) -> None:
        """Initialize the TTS entity."""
        self._entry = entry
        self._semaphore = semaphore
        self.client = entry.runtime_data
        self.sub_entry = sub_entry
        self._attr_unique_id = sub_entry.subentry_id
        # The configured settings are default options so they are part of the
        # TTS cache key, and changing them invalidates cached audio. The model
        # goes in a private option: a per-call model option is validated.
        self._attr_default_options = {
            FishAudioTextToSpeechOption.VOICE_ID: sub_entry.data.get(CONF_VOICE_ID),
            FishAudioTextToSpeechOption.LATENCY: sub_entry.data.get(
                CONF_LATENCY, "balanced"
            ),
            FishAudioTextToSpeechOption.SPEED: sub_entry.data.get(
                CONF_SPEED, DEFAULT_SPEED
            ),
            _CONFIGURED_BACKEND: sub_entry.data.get(CONF_BACKEND),
        }
        title = sub_entry.title
        backend = sub_entry.data[CONF_BACKEND]
        self._attr_name = title

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sub_entry.subentry_id)},
            manufacturer="Fish Audio",
            model=backend,
            model_id=sub_entry.data.get(CONF_VOICE_ID),
            name=title,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def default_language(self) -> str:
        """Return the default language."""
        return "en"

    @property
    @override
    def supported_languages(self) -> list[str]:
        """Return a list of supported languages."""
        return TTS_SUPPORTED_LANGUAGES

    def _get_options(
        self, options: dict[str, Any]
    ) -> tuple[str, str, LatencyMode, float]:
        voice_id = options.get(
            FishAudioTextToSpeechOption.VOICE_ID, self.sub_entry.data.get(CONF_VOICE_ID)
        )
        # The configured model as it was when the request was made (it is part
        # of the cache key), unless the call overrides it.
        backend = options.get(
            FishAudioTextToSpeechOption.BACKEND,
            options.get(_CONFIGURED_BACKEND, self.sub_entry.data.get(CONF_BACKEND)),
        )
        latency: LatencyMode = options.get(
            FishAudioTextToSpeechOption.LATENCY,
            self.sub_entry.data.get(CONF_LATENCY, "balanced"),
        )
        speed = options.get(
            FishAudioTextToSpeechOption.SPEED,
            self.sub_entry.data.get(CONF_SPEED, DEFAULT_SPEED),
        )

        if voice_id is None:
            raise ServiceValidationError("Voice ID not configured")
        if backend is None:
            raise ServiceValidationError("Backend model not configured")
        # Fish Audio would silently use another model for a mistyped one.
        # Stored values are not checked, so existing voices keep working.
        if (
            FishAudioTextToSpeechOption.BACKEND in options
            and backend not in BACKEND_MODELS
        ):
            raise ServiceValidationError(
                f"Unknown Fish Audio model '{backend}'. "
                f"Valid models: {', '.join(BACKEND_MODELS)}"
            )
        if not MIN_SPEED <= speed <= MAX_SPEED:
            raise ServiceValidationError(
                f"Speed must be between {MIN_SPEED} and {MAX_SPEED}"
            )

        return voice_id, backend, latency, speed

    @override
    async def async_get_tts_audio(
        self,
        message: str,
        language: str,
        options: dict[str, Any],
    ) -> TtsAudioType:
        """Load tts audio file from engine."""

        _LOGGER.debug("Getting TTS audio for %s", message)

        voice_id, backend, latency, speed = self._get_options(options)

        try:
            async with self._semaphore:
                audio = await self.client.tts.convert(
                    text=message,
                    reference_id=voice_id,
                    latency=latency,
                    speed=speed,
                    model=backend,
                    format="mp3",
                )
        except Exception as err:
            raise self._request_error(err) from err

        return "mp3", audio

    def _current_client(self) -> bool:
        """Return whether this entity's client is the account's current one."""
        return getattr(self._entry, "runtime_data", None) is self.client

    def _request_error(self, err: Exception) -> HomeAssistantError:
        """Translate an SDK error, starting reauth for a rejected key."""
        # A request queued before a reload can still use the old key.
        if isinstance(err, AuthenticationError) and self._current_client():
            self._entry.async_start_reauth(self.hass)
        for error_type, message in _API_ERRORS.items():
            if isinstance(err, error_type):
                return HomeAssistantError(message)
        if isinstance(err, APIError):
            return HomeAssistantError(f"TTS request failed: {err}")
        if isinstance(err, WebSocketError):
            return HomeAssistantError(
                f"Websocket connection closed unexpectedly: {err}"
            )
        if isinstance(err, APIConnectionError):
            return HomeAssistantError(f"Cannot connect to Fish Audio: {err}")
        return UnexpectedError(err)

    @override
    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        """Stream TTS audio from engine."""

        voice_id, backend, latency, speed = self._get_options(request.options)

        return TTSAudioResponse(
            "mp3",
            self._stream_audio(request.message_gen, voice_id, backend, latency, speed),
        )

    async def _stream_audio(
        self,
        message_gen: AsyncIterator[str],
        voice_id: str,
        backend: str,
        latency: LatencyMode,
        speed: float,
    ) -> AsyncGenerator[bytes]:
        """Stream the message over the WebSocket."""
        iterator = aiter(message_gen)
        # Wait for the first text before taking a request slot, so a slow or
        # failed conversation doesn't hold one.
        first = await anext(iterator, None)
        if first is None:
            return
        message_errors: list[Exception] = []
        async with self._semaphore:
            stream = self.client.tts.stream_websocket(
                _prepend(first, _rest_of_message(iterator, message_errors)),
                reference_id=voice_id,
                latency=latency,
                speed=speed,
                model=backend,
                format="mp3",
            )
            try:
                async with aclosing(stream):
                    async for chunk in stream:
                        yield chunk
            except Exception as err:
                raise self._request_error(err) from err
        if message_errors:
            raise message_errors[0]
