"""Constants for Camera component."""

from enum import IntFlag, StrEnum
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

    from .entity import Camera
    from .prefs import CameraPreferences

DOMAIN: Final = "camera"
DATA_COMPONENT: HassKey[EntityComponent[Camera]] = HassKey(DOMAIN)

DEFAULT_CONTENT_TYPE: Final = "image/jpeg"
ENTITY_IMAGE_URL: Final = "/api/camera_proxy/{0}?token={1}"

MIN_STREAM_INTERVAL: Final = 0.5  # seconds

DATA_CAMERA_PREFS: HassKey[CameraPreferences] = HassKey("camera_prefs")

PREF_PRELOAD_STREAM: Final = "preload_stream"
PREF_ORIENTATION: Final = "orientation"

CAMERA_STREAM_SOURCE_TIMEOUT: Final = 10
CAMERA_IMAGE_TIMEOUT: Final = 10

PREVIEW_FEATURE_TWO_WAY_AUDIO: Final = "two_way_audio"


class CameraEntityStateAttribute(StrEnum):
    """State attributes for camera entities."""

    ACCESS_TOKEN = "access_token"
    MODEL_NAME = "model_name"
    BRAND = "brand"
    MOTION_DETECTION = "motion_detection"


class CameraState(StrEnum):
    """Camera entity states."""

    RECORDING = "recording"
    STREAMING = "streaming"
    IDLE = "idle"


class StreamType(StrEnum):
    """Camera stream type.

    A camera that supports CAMERA_SUPPORT_STREAM may have a single stream
    type which is used to inform the frontend which player to use.
    Streams with RTSP sources typically use the stream component which uses
    HLS for display. WebRTC streams use the home assistant core for a signal
    path to initiate a stream, but the stream itself is between the client and
    device.
    """

    HLS = "hls"
    WEB_RTC = "web_rtc"


class CameraEntityFeature(IntFlag):
    """Supported features of the camera entity."""

    ON_OFF = 1
    STREAM = 2


class CameraService(StrEnum):
    """Store keys for camera services."""

    DISABLE_MOTION_DETECTION = "disable_motion_detection"
    ENABLE_MOTION_DETECTION = "enable_motion_detection"
    PLAY_STREAM = "play_stream"
    RECORD = "record"
    SNAPSHOT = "snapshot"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class CameraServiceArgument(StrEnum):
    """Store keys for camera service arguments."""

    DURATION = "duration"
    FILENAME = "filename"
    FORMAT = "format"
    LOOKBACK = "lookback"
    MEDIA_PLAYER = "media_player"


_DEPRECATED_CONF_DURATION = DeprecatedConstantEnum(
    CameraServiceArgument.DURATION, "2028.2.0"
)
_DEPRECATED_CONF_LOOKBACK = DeprecatedConstantEnum(
    CameraServiceArgument.LOOKBACK, "2028.2.0"
)
_DEPRECATED_ATTR_FILENAME = DeprecatedConstantEnum(
    CameraServiceArgument.FILENAME, "2028.2.0"
)
_DEPRECATED_ATTR_FORMAT = DeprecatedConstantEnum(
    CameraServiceArgument.FORMAT, "2028.2.0"
)
_DEPRECATED_ATTR_MEDIA_PLAYER = DeprecatedConstantEnum(
    CameraServiceArgument.MEDIA_PLAYER, "2028.2.0"
)
_DEPRECATED_SERVICE_DISABLE_MOTION = DeprecatedConstantEnum(
    CameraService.DISABLE_MOTION_DETECTION, "2028.2.0"
)
_DEPRECATED_SERVICE_ENABLE_MOTION = DeprecatedConstantEnum(
    CameraService.ENABLE_MOTION_DETECTION, "2028.2.0"
)
_DEPRECATED_SERVICE_PLAY_STREAM = DeprecatedConstantEnum(
    CameraService.PLAY_STREAM, "2028.2.0"
)
_DEPRECATED_SERVICE_RECORD = DeprecatedConstantEnum(CameraService.RECORD, "2028.2.0")
_DEPRECATED_SERVICE_SNAPSHOT = DeprecatedConstantEnum(
    CameraService.SNAPSHOT, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
