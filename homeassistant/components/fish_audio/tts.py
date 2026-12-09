"""TTS platform for the Fish Audio integration."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from enum import StrEnum
import logging
import re
from typing import Any, override

from fishaudio import FlushEvent
from fishaudio.exceptions import (
    APIError,
    AuthenticationError,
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

# Once speech has started, give up on a message that stops arriving (for
# example when the conversation fails mid-answer), releasing the request slot.
MESSAGE_IDLE_TIMEOUT = 60

# Not a user-facing option: part of default_options only, so that changing the
# voice's model invalidates cached audio.
_CONFIGURED_BACKEND = "configured_backend"

# Fish Audio advises sending complete words, 5 to 10 at a time.
WORDS_PER_CHUNK = 5
# Send text without spaces (Chinese, Japanese) once this much is buffered.
MAX_BUFFER_CHARS = 100

# Whitespace, or the point after CJK end punctuation, which has no space.
_BOUNDARY = re.compile(r"\s+|(?<=[。！？])")
# A word ending a sentence, allowing closing quotes or brackets.
_SENTENCE_END = re.compile(r"[.!?。！？][\"'”’)\]]*$")
# Initials and dotted abbreviations such as "J." or "U.S.".
_INITIALS = re.compile(r"(?:\w\.)+")
# Common abbreviations whose period does not end a sentence.
_ABBREVIATIONS = frozenset(
    {"mr.", "mrs.", "ms.", "dr.", "prof.", "st.", "jr.", "sr.", "vs.", "no.", "approx."}
)


_UPGRADE_ERRORS = {
    401: "Invalid Fish Audio API key",
    402: "Fish Audio account has insufficient credits",
    403: "Fish Audio API key is not allowed to use this voice or model",
    429: "Rate limited by Fish Audio",
}


def _upgrade_status(err: Exception) -> int | None:
    """Return the HTTP status if Fish Audio refused the WebSocket upgrade."""
    # httpx-ws raises WebSocketUpgradeError with the refused httpx response.
    return getattr(getattr(err, "response", None), "status_code", None)


async def _close_stream(stream: AsyncGenerator[bytes]) -> None:
    """Close the SDK stream in the task that consumed it."""
    # Left to garbage collection, httpx-ws closes the WebSocket from another
    # task and cancels the task that opened it.
    try:
        await stream.aclose()
    except BaseExceptionGroup as group:
        # httpx-ws wraps the GeneratorExit of our own close in a group.
        _, rest = group.split(GeneratorExit)
        if rest is not None:
            raise rest from None


def _ends_sentence(word: str) -> bool:
    """Return whether a complete word ends a sentence."""
    if _SENTENCE_END.search(word) is None:
        return False
    core = word.lstrip("\"'“‘([").rstrip("\"'”’)]").lower()
    return not (
        core.endswith(".")
        and (core in _ABBREVIATIONS or _INITIALS.fullmatch(core) is not None)
    )


def _ends_sentence_now(tail: str) -> bool:
    """Return whether text with no space after it yet already ends a sentence.

    Stricter than _ends_sentence: "3." may continue as "3.5".
    """
    core = tail.rsplit(maxsplit=1)[-1].rstrip("\"'”’)]")
    if len(core) > 1 and core[-1] == "." and core[-2].isdigit():
        return False
    return _ends_sentence(core)


def _next_chunk(buffer: str) -> tuple[str, str, bool] | None:
    """Split the next chunk off the buffer, or return None to wait for more.

    Returns (chunk, rest, ends_sentence). A chunk ends at the first sentence
    end or after WORDS_PER_CHUNK whole words.
    """
    words = 0
    start = 0
    for match in _BOUNDARY.finditer(buffer):
        segment = buffer[start : match.start()]
        start = match.end()
        if not segment.strip():
            continue
        words += 1
        ends_sentence = "\n" in match.group() or _ends_sentence(segment)
        if ends_sentence or words >= WORDS_PER_CHUNK:
            return buffer[: match.end()], buffer[match.end() :], ends_sentence
    # Don't hold back a finished sentence while the source pauses, for example
    # while a conversation agent calls a tool.
    if buffer[start:].strip() and _ends_sentence_now(buffer[start:]):
        return buffer, "", True
    if len(buffer) >= MAX_BUFFER_CHARS:
        return buffer, "", False
    return None


async def _buffered_text(
    source: AsyncIterator[str],
) -> AsyncGenerator[str | FlushEvent]:
    """Regroup streamed text into whole words, flushing at sentence ends."""
    buffer = ""
    async for text in source:
        buffer += text
        while (split := _next_chunk(buffer)) is not None:
            chunk, buffer, ends_sentence = split
            yield chunk
            if ends_sentence:
                yield FlushEvent()
    if buffer.strip():
        yield buffer


async def _end_on_error(
    message_gen: AsyncIterator[str], errors: list[Exception]
) -> AsyncGenerator[str]:
    """Yield the message, ending normally if it fails and recording the error.

    The SDK reads the message in its own task: an error there would never
    reach us, and the SDK would not send "stop", leaving the WebSocket open.
    After the first text, a message that stops arriving for
    MESSAGE_IDLE_TIMEOUT seconds ends with a TimeoutError.
    """
    iterator = aiter(message_gen)
    started = False
    try:
        while True:
            try:
                if started:
                    async with asyncio.timeout(MESSAGE_IDLE_TIMEOUT):
                        text = await anext(iterator)
                else:
                    text = await anext(iterator)
            except StopAsyncIteration:
                return
            started = True
            yield text
    except Exception as err:  # noqa: BLE001
        errors.append(err)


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
        backend = options.get(
            FishAudioTextToSpeechOption.BACKEND, self.sub_entry.data.get(CONF_BACKEND)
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
        except AuthenticationError as err:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(_UPGRADE_ERRORS[401]) from err
        except RateLimitError as err:
            raise HomeAssistantError(f"Rate limited: {err}") from err
        except APIError as err:
            raise HomeAssistantError(f"TTS request failed: {err}") from err
        except Exception as err:
            raise UnexpectedError(err) from err

        return "mp3", audio

    def _stream_error(self, err: Exception) -> HomeAssistantError:
        """Translate a streaming error, starting reauth for a rejected key."""
        if isinstance(err, RateLimitError):
            return HomeAssistantError(f"Rate limited: {err}")
        if isinstance(err, APIError):
            return HomeAssistantError(f"TTS request failed: {err}")
        if isinstance(err, WebSocketError):
            return HomeAssistantError(
                f"Websocket connection closed unexpectedly: {err}"
            )
        if (status := _upgrade_status(err)) is None:
            return UnexpectedError(err)
        if status == 401:
            self._entry.async_start_reauth(self.hass)
        return HomeAssistantError(
            _UPGRADE_ERRORS.get(
                status, f"Fish Audio refused the connection (HTTP {status})"
            )
        )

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
        latency: str,
        speed: float,
    ) -> AsyncGenerator[bytes]:
        """Stream the message over the WebSocket."""
        message_errors: list[Exception] = []
        text = _buffered_text(_end_on_error(message_gen, message_errors))
        # Wait for the first words before taking a request slot, so a slow or
        # failed conversation doesn't hold one.
        first = await anext(text, None)
        if first is None:
            if message_errors:
                raise self._message_error(message_errors[0])
            return
        async with self._semaphore:
            stream = self.client.tts.stream_websocket(
                _prepend(first, text),
                reference_id=voice_id,
                latency=latency,
                speed=speed,
                model=backend,
                format="mp3",
            )
            try:
                try:
                    async for chunk in stream:
                        yield chunk
                finally:
                    await _close_stream(stream)
            except Exception as err:
                raise self._stream_error(err) from err
            if message_errors:
                raise self._message_error(message_errors[0])

    @staticmethod
    def _message_error(err: Exception) -> Exception:
        """Return the error to raise for a failed message stream."""
        if isinstance(err, TimeoutError):
            return HomeAssistantError(
                f"No more text received for {MESSAGE_IDLE_TIMEOUT} seconds"
            )
        return err
