"""Constant definitions for UniFi Protect Integration."""

from typing import Final

from uiprotect.data import ModelType, Version

from homeassistant.const import Platform

DOMAIN = "unifiprotect"
# If rate limit for 4.x or later a 429 is returned
# so we can use a lower value
AUTH_RETRIES = 2

ATTR_EVENT_SCORE = "event_score"
ATTR_EVENT_ID = "event_id"
ATTR_EVENT_SOURCE = "event_source"
ATTR_SMART_DETECT_TYPES = "smart_detect_types"
ATTR_WIDTH = "width"
ATTR_HEIGHT = "height"
ATTR_FPS = "fps"
ATTR_BITRATE = "bitrate"
ATTR_CHANNEL_ID = "channel_id"
ATTR_DURATION = "duration"

CONF_DISABLE_RTSP = "disable_rtsp"
CONF_ALL_UPDATES = "all_updates"
CONF_OVERRIDE_CHOST = "override_connection_host"
CONF_MAX_MEDIA = "max_media"
CONF_ALLOW_EA = "allow_ea_channel"

DEFAULT_PORT = 443
DEFAULT_ATTRIBUTION = "Powered by UniFi Protect Server"
DEFAULT_BRAND = "Ubiquiti"
DEFAULT_VERIFY_SSL = False
DEFAULT_MAX_MEDIA = 1000

DEVICES_THAT_ADOPT = {
    ModelType.CAMERA,
    ModelType.LIGHT,
    ModelType.VIEWPORT,
    ModelType.SENSOR,
    ModelType.CHIME,
}
DEVICES_WITH_ENTITIES = DEVICES_THAT_ADOPT | {ModelType.NVR}
DEVICES_FOR_SUBSCRIBE = DEVICES_WITH_ENTITIES | {ModelType.EVENT}

# Empty set = no client-side filter, i.e. subscribe to all device models on
# the public API devices WebSocket.
DEVICES_WS_SUBSCRIBED_MODELS: set[ModelType] = set()

# Seconds an adopted device waits for the public API before it is set up without.
PUBLIC_DEVICE_TIMEOUT = 30

MIN_REQUIRED_PROTECT_V = Version("7.2.105")
OUTDATED_LOG_MESSAGE = (
    "You are running v%s of UniFi Protect. Minimum required version is v%s. Please"
    " upgrade UniFi Protect and then retry"
)

TYPE_EMPTY_VALUE = ""

PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.TEXT,
]

# Platforms forwarded in public-API-only (API-key) mode. Only entities that are
# fully backed by the public Integration API work without a local user; the
# rest enumerate from the private bootstrap, which is absent in this mode.
PUBLIC_ONLY_PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
]

# Stored local-user credentials do not imply the mode: they are kept on a
# switch to API-key-only so switching back is lossless.
CONF_CONNECTION_MODE = "connection_mode"
CONNECTION_MODE_API_KEY_ONLY = "api_key_only"

DISPATCH_ADD = "add_device"
DISPATCH_ADOPT = "adopt_device"
DISPATCH_CHANNELS = "new_camera_channels"
DISPATCH_CHIMES = "new_chime_ring_settings"
DISPATCH_EXTERNAL_ARM = "external_arm_profiles"
DISPATCH_RELAYS = "new_relay_channels"
DISPATCH_PUBLIC_ADD = "public_add_device"

EVENT_TYPE_FINGERPRINT_IDENTIFIED: Final = "identified"
EVENT_TYPE_FINGERPRINT_NOT_IDENTIFIED: Final = "not_identified"
EVENT_TYPE_NFC_SCANNED: Final = "scanned"
EVENT_TYPE_VEHICLE_DETECTED: Final = "detected"
EVENT_TYPE_PACKAGE_DETECTED: Final = "detected"

# Delay in seconds before firing vehicle event after last thumbnail
VEHICLE_EVENT_DELAY_SECONDS: Final = 3

KEYRINGS_ULP_ID: Final = "ulp_id"
KEYRINGS_USER_STATUS: Final = "user_status"
KEYRINGS_USER_FULL_NAME: Final = "full_name"
KEYRINGS_KEY_TYPE: Final = "key_type"
KEYRINGS_KEY_TYPE_ID_FINGERPRINT: Final = "fingerprint_id"
KEYRINGS_KEY_TYPE_ID_NFC: Final = "nfc_id"
