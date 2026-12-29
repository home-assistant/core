"""Provides the constants needed for component."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

import probatio

from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .entity import MediaPlayerEntity

DOMAIN: Final = "media_player"

DATA_COMPONENT: HassKey[EntityComponent[MediaPlayerEntity]] = HassKey(DOMAIN)

CACHE_IMAGES: Final = "images"
CACHE_MAXSIZE: Final = "maxsize"
CACHE_LOCK: Final = "lock"
CACHE_URL: Final = "url"
CACHE_CONTENT: Final = "content"

# How long our auth signature on the content should be valid for
CONTENT_AUTH_EXPIRY_TIME = 3600 * 24


INTENT_MEDIA_PAUSE = "HassMediaPause"
INTENT_MEDIA_UNPAUSE = "HassMediaUnpause"
INTENT_MEDIA_NEXT = "HassMediaNext"
INTENT_MEDIA_PREVIOUS = "HassMediaPrevious"
INTENT_PLAYER_MUTE = "HassMediaPlayerMute"
INTENT_PLAYER_UNMUTE = "HassMediaPlayerUnmute"
INTENT_SET_VOLUME = "HassSetVolume"
INTENT_SET_VOLUME_RELATIVE = "HassSetVolumeRelative"
INTENT_MEDIA_SEARCH_AND_PLAY = "HassMediaSearchAndPlay"


class MediaPlayerState(StrEnum):
    """State of media player entities."""

    OFF = "off"
    ON = "on"
    IDLE = "idle"
    PLAYING = "playing"
    PAUSED = "paused"
    BUFFERING = "buffering"


class MediaClass(StrEnum):
    """Media class for media player entities."""

    ALBUM = "album"
    APP = "app"
    ARTIST = "artist"
    CHANNEL = "channel"
    COMPOSER = "composer"
    CONTRIBUTING_ARTIST = "contributing_artist"
    DIRECTORY = "directory"
    EPISODE = "episode"
    GAME = "game"
    GENRE = "genre"
    IMAGE = "image"
    MOVIE = "movie"
    MUSIC = "music"
    PLAYLIST = "playlist"
    PODCAST = "podcast"
    SEASON = "season"
    TRACK = "track"
    TV_SHOW = "tv_show"
    URL = "url"
    VIDEO = "video"


class MediaType(StrEnum):
    """Media type for media player entities."""

    ALBUM = "album"
    APP = "app"
    APPS = "apps"
    ARTIST = "artist"
    CHANNEL = "channel"
    CHANNELS = "channels"
    COMPOSER = "composer"
    CONTRIBUTING_ARTIST = "contributing_artist"
    EPISODE = "episode"
    GAME = "game"
    GENRE = "genre"
    IMAGE = "image"
    MOVIE = "movie"
    MUSIC = "music"
    PLAYLIST = "playlist"
    PODCAST = "podcast"
    SEASON = "season"
    TRACK = "track"
    TVSHOW = "tvshow"
    URL = "url"
    VIDEO = "video"


class RepeatMode(StrEnum):
    """Repeat mode for media player entities."""

    ALL = "all"
    OFF = "off"
    ONE = "one"


REPEAT_MODES = [cls.value for cls in RepeatMode]


class MediaPlayerEntityCapabilityAttribute(StrEnum):
    """Capability attributes for media player entities."""

    INPUT_SOURCE_LIST = "source_list"
    SOUND_MODE_LIST = "sound_mode_list"


class MediaPlayerEntityStateAttribute(StrEnum):
    """State attributes for media player entities."""

    MEDIA_VOLUME_LEVEL = "volume_level"
    MEDIA_VOLUME_MUTED = "is_volume_muted"
    MEDIA_CONTENT_ID = "media_content_id"
    MEDIA_CONTENT_TYPE = "media_content_type"
    MEDIA_DURATION = "media_duration"
    MEDIA_POSITION = "media_position"
    MEDIA_POSITION_UPDATED_AT = "media_position_updated_at"
    MEDIA_TITLE = "media_title"
    MEDIA_ARTIST = "media_artist"
    MEDIA_ALBUM_NAME = "media_album_name"
    MEDIA_ALBUM_ARTIST = "media_album_artist"
    MEDIA_TRACK = "media_track"
    MEDIA_SERIES_TITLE = "media_series_title"
    MEDIA_SEASON = "media_season"
    MEDIA_EPISODE = "media_episode"
    MEDIA_CHANNEL = "media_channel"
    MEDIA_PLAYLIST = "media_playlist"
    APP_ID = "app_id"
    APP_NAME = "app_name"
    INPUT_SOURCE = "source"
    SOUND_MODE = "sound_mode"
    MEDIA_SHUFFLE = "shuffle"
    MEDIA_REPEAT = "repeat"
    GROUP_MEMBERS = "group_members"
    ENTITY_PICTURE_LOCAL = "entity_picture_local"


class MediaPlayerEntityFeature(IntFlag):
    """Supported features of the media player entity."""

    PAUSE = 1
    SEEK = 2
    VOLUME_SET = 4
    VOLUME_MUTE = 8
    PREVIOUS_TRACK = 16
    NEXT_TRACK = 32

    TURN_ON = 128
    TURN_OFF = 256
    PLAY_MEDIA = 512
    VOLUME_STEP = 1024
    SELECT_SOURCE = 2048
    STOP = 4096
    CLEAR_PLAYLIST = 8192
    PLAY = 16384
    SHUFFLE_SET = 32768
    SELECT_SOUND_MODE = 65536
    BROWSE_MEDIA = 131072
    REPEAT_SET = 262144
    GROUPING = 524288
    MEDIA_ANNOUNCE = 1048576
    MEDIA_ENQUEUE = 2097152
    SEARCH_MEDIA = 4194304
    PLAY_PAUSE = 8388608


class MediaPlayerDeviceClass(StrEnum):
    """Device class for media players."""

    TV = "tv"
    SPEAKER = "speaker"
    RECEIVER = "receiver"
    PROJECTOR = "projector"


DEVICE_CLASSES_SCHEMA = probatio.All(
    probatio.Lower, probatio.Coerce(MediaPlayerDeviceClass)
)


class MediaPlayerEnqueue(StrEnum):
    """Enqueue types for playing media."""

    # add given media item to end of the queue
    ADD = "add"
    # play the given media item next, keep queue
    NEXT = "next"
    # play the given media item now, keep queue
    PLAY = "play"
    # play the given media item now, clear queue
    REPLACE = "replace"


class MediaPlayerService(StrEnum):
    """Store keys for media player services."""

    BROWSE_MEDIA = "browse_media"
    CLEAR_PLAYLIST = "clear_playlist"
    JOIN = "join"
    MEDIA_NEXT_TRACK = "media_next_track"
    MEDIA_PAUSE = "media_pause"
    MEDIA_PLAY = "media_play"
    MEDIA_PLAY_PAUSE = "media_play_pause"
    MEDIA_PREVIOUS_TRACK = "media_previous_track"
    MEDIA_SEEK = "media_seek"
    MEDIA_STOP = "media_stop"
    PLAY_MEDIA = "play_media"
    REPEAT_SET = "repeat_set"
    SEARCH_MEDIA = "search_media"
    SELECT_SOUND_MODE = "select_sound_mode"
    SELECT_SOURCE = "select_source"
    SHUFFLE_SET = "shuffle_set"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"
    UNJOIN = "unjoin"
    VOLUME_DOWN = "volume_down"
    VOLUME_MUTE = "volume_mute"
    VOLUME_SET = "volume_set"
    VOLUME_UP = "volume_up"


class MediaPlayerServiceArgument(StrEnum):
    """Store keys for media player service arguments."""

    ANNOUNCE = "announce"
    ENQUEUE = "enqueue"
    EXTRA = "extra"
    GROUP_MEMBERS = "group_members"
    IS_VOLUME_MUTED = "is_volume_muted"
    MEDIA = "media"
    MEDIA_CONTENT_ID = "media_content_id"
    MEDIA_CONTENT_TYPE = "media_content_type"
    MEDIA_FILTER_CLASSES = "media_filter_classes"
    REPEAT = "repeat"
    SEARCH_QUERY = "search_query"
    SEEK_POSITION = "seek_position"
    SHUFFLE = "shuffle"
    SOUND_MODE = "sound_mode"
    SOURCE = "source"
    VOLUME_LEVEL = "volume_level"


MEDIA_PLAYER_PLAY_MEDIA_SCHEMA = {
    probatio.Required(MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE): cv.string,
    probatio.Required(MediaPlayerServiceArgument.MEDIA_CONTENT_ID): cv.string,
    probatio.Exclusive(
        MediaPlayerServiceArgument.ENQUEUE, "enqueue_announce"
    ): probatio.Any(cv.boolean, probatio.Coerce(MediaPlayerEnqueue)),
    probatio.Exclusive(
        MediaPlayerServiceArgument.ANNOUNCE, "enqueue_announce"
    ): cv.boolean,
    probatio.Optional(MediaPlayerServiceArgument.EXTRA, default={}): dict,
}

_DEPRECATED_ATTR_APP_ID = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.APP_ID, "2028.2.0"
)
_DEPRECATED_ATTR_APP_NAME = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.APP_NAME, "2028.2.0"
)
_DEPRECATED_ATTR_ENTITY_PICTURE_LOCAL = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.ENTITY_PICTURE_LOCAL, "2028.2.0"
)
_DEPRECATED_ATTR_GROUP_MEMBERS = DeprecatedConstant(
    MediaPlayerEntityStateAttribute.GROUP_MEMBERS,
    "MediaPlayerEntityStateAttribute.GROUP_MEMBERS or MediaPlayerServiceArgument.GROUP_MEMBERS",
    "2028.2.0",
)
_DEPRECATED_ATTR_INPUT_SOURCE = DeprecatedConstant(
    MediaPlayerEntityStateAttribute.INPUT_SOURCE,
    "MediaPlayerEntityStateAttribute.INPUT_SOURCE or MediaPlayerServiceArgument.SOURCE",
    "2028.2.0",
)
_DEPRECATED_ATTR_INPUT_SOURCE_LIST = DeprecatedConstantEnum(
    MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.MEDIA, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_ALBUM_ARTIST = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_ALBUM_ARTIST, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_ALBUM_NAME = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_ANNOUNCE = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.ANNOUNCE, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_ARTIST = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_ARTIST, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_CHANNEL = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_CHANNEL, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_CONTENT_ID = DeprecatedConstant(
    MediaPlayerServiceArgument.MEDIA_CONTENT_ID,
    "MediaPlayerServiceArgument.MEDIA_CONTENT_ID or MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID",
    "2028.2.0",
)
_DEPRECATED_ATTR_MEDIA_CONTENT_TYPE = DeprecatedConstant(
    MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE,
    "MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE or MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE",
    "2028.2.0",
)
_DEPRECATED_ATTR_MEDIA_DURATION = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_DURATION, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_ENQUEUE = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.ENQUEUE, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_EPISODE = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_EPISODE, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_EXTRA = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.EXTRA, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_FILTER_CLASSES = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.MEDIA_FILTER_CLASSES, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_PLAYLIST = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_PLAYLIST, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_POSITION = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_POSITION, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_POSITION_UPDATED_AT = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_REPEAT = DeprecatedConstant(
    MediaPlayerServiceArgument.REPEAT,
    "MediaPlayerServiceArgument.REPEAT or MediaPlayerEntityStateAttribute.MEDIA_REPEAT",
    "2028.2.0",
)
_DEPRECATED_ATTR_MEDIA_SEARCH_QUERY = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.SEARCH_QUERY, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_SEASON = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_SEASON, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_SEEK_POSITION = DeprecatedConstantEnum(
    MediaPlayerServiceArgument.SEEK_POSITION, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_SERIES_TITLE = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_SERIES_TITLE, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_SHUFFLE = DeprecatedConstant(
    MediaPlayerServiceArgument.SHUFFLE,
    "MediaPlayerServiceArgument.SHUFFLE or MediaPlayerEntityStateAttribute.MEDIA_SHUFFLE",
    "2028.2.0",
)
_DEPRECATED_ATTR_MEDIA_TITLE = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_TITLE, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_TRACK = DeprecatedConstantEnum(
    MediaPlayerEntityStateAttribute.MEDIA_TRACK, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_VOLUME_LEVEL = DeprecatedConstant(
    MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL,
    "MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL or MediaPlayerServiceArgument.VOLUME_LEVEL",
    "2028.2.0",
)
_DEPRECATED_ATTR_MEDIA_VOLUME_MUTED = DeprecatedConstant(
    MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED,
    "MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED or MediaPlayerServiceArgument.IS_VOLUME_MUTED",
    "2028.2.0",
)
_DEPRECATED_ATTR_SOUND_MODE = DeprecatedConstant(
    MediaPlayerEntityStateAttribute.SOUND_MODE,
    "MediaPlayerEntityStateAttribute.SOUND_MODE or MediaPlayerServiceArgument.SOUND_MODE",
    "2028.2.0",
)
_DEPRECATED_ATTR_SOUND_MODE_LIST = DeprecatedConstantEnum(
    MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST, "2028.2.0"
)
_DEPRECATED_SERVICE_BROWSE_MEDIA = DeprecatedConstantEnum(
    MediaPlayerService.BROWSE_MEDIA, "2028.2.0"
)
_DEPRECATED_SERVICE_CLEAR_PLAYLIST = DeprecatedConstantEnum(
    MediaPlayerService.CLEAR_PLAYLIST, "2028.2.0"
)
_DEPRECATED_SERVICE_JOIN = DeprecatedConstantEnum(MediaPlayerService.JOIN, "2028.2.0")
_DEPRECATED_SERVICE_PLAY_MEDIA = DeprecatedConstantEnum(
    MediaPlayerService.PLAY_MEDIA, "2028.2.0"
)
_DEPRECATED_SERVICE_SEARCH_MEDIA = DeprecatedConstantEnum(
    MediaPlayerService.SEARCH_MEDIA, "2028.2.0"
)
_DEPRECATED_SERVICE_SELECT_SOUND_MODE = DeprecatedConstantEnum(
    MediaPlayerService.SELECT_SOUND_MODE, "2028.2.0"
)
_DEPRECATED_SERVICE_SELECT_SOURCE = DeprecatedConstantEnum(
    MediaPlayerService.SELECT_SOURCE, "2028.2.0"
)
_DEPRECATED_SERVICE_UNJOIN = DeprecatedConstantEnum(
    MediaPlayerService.UNJOIN, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
