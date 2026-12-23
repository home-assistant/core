"""Text-to-speech constants."""

from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from . import SpeechManager, TextToSpeechEntity

CONF_CACHE = "cache"
CONF_CACHE_DIR = "cache_dir"
CONF_FIELDS = "fields"
CONF_TIME_MEMORY = "time_memory"

DEFAULT_CACHE = True
DEFAULT_CACHE_DIR = "tts"
DEFAULT_PREGENERATE = False
DEFAULT_TIME_MEMORY = 300

DOMAIN: Final = "tts"
DATA_COMPONENT: HassKey[EntityComponent[TextToSpeechEntity]] = HassKey(DOMAIN)

DATA_TTS_MANAGER: HassKey[SpeechManager] = HassKey("tts_manager")

MEDIA_SOURCE_STREAM_PATH = "-stream-"

type TtsAudioType = tuple[str | None, bytes | None]


class TextToSpeechCommonOption(StrEnum):
    """Store keys for the text-to-speech options common to all engines."""

    AUDIO_OUTPUT = "audio_output"
    PREFERRED_BITRATE = "preferred_bitrate"
    PREFERRED_FORMAT = "preferred_format"
    PREFERRED_GAIN = "preferred_gain"
    PREFERRED_SAMPLE_BYTES = "preferred_sample_bytes"
    PREFERRED_SAMPLE_CHANNELS = "preferred_sample_channels"
    PREFERRED_SAMPLE_RATE = "preferred_sample_rate"
    VOICE = "voice"


class TextToSpeechService(StrEnum):
    """Store keys for text-to-speech services."""

    CLEAR_CACHE = "clear_cache"
    SPEAK = "speak"


class TextToSpeechServiceArgument(StrEnum):
    """Store keys for text-to-speech service arguments."""

    CACHE = "cache"
    DAYS = "days"
    LANGUAGE = "language"
    MEDIA_PLAYER_ENTITY_ID = "media_player_entity_id"
    MESSAGE = "message"
    OPTIONS = "options"
    PREGENERATE = "pregenerate"


_DEPRECATED_ATTR_CACHE = DeprecatedConstantEnum(
    TextToSpeechServiceArgument.CACHE, "2028.2.0"
)
_DEPRECATED_ATTR_LANGUAGE = DeprecatedConstantEnum(
    TextToSpeechServiceArgument.LANGUAGE, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_PLAYER_ENTITY_ID = DeprecatedConstantEnum(
    TextToSpeechServiceArgument.MEDIA_PLAYER_ENTITY_ID, "2028.2.0"
)
_DEPRECATED_ATTR_MESSAGE = DeprecatedConstantEnum(
    TextToSpeechServiceArgument.MESSAGE, "2028.2.0"
)
_DEPRECATED_ATTR_OPTIONS = DeprecatedConstantEnum(
    TextToSpeechServiceArgument.OPTIONS, "2028.2.0"
)
_DEPRECATED_SERVICE_CLEAR_CACHE = DeprecatedConstantEnum(
    TextToSpeechService.CLEAR_CACHE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
