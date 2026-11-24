"""Constants for the Hikvision integration."""

from dataclasses import dataclass

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)

DOMAIN = "hikvision"

# The registry IDs of the earlier copies a repair offered, and the user did not
# keep: a setup does not ask about them again.
CONF_DECLINED = "declined_copies"
# True if pyHik made up the entry's unique ID at random; absent if not known.
CONF_RANDOM_ID = "random_id"
# Set by the user's confirmation: True, or the derived ID the device then gave.
CONF_CONFIRMED_ID = "confirmed_id"

# The stable ID pyHik 0.5.1 derives from the serial number or MAC address of a device
# whose entry keeps an ID made up at random, or its own: what tells the device apart
# since. Learned by a setup, not confirmed by the user: unlike a confirmed one, it
# does not make a reauthentication check an ID the device gives as its own.
CONF_STABLE_ID = "stable_id"
# The IDs other devices at the entry's address gave as their own.
CONF_OWN_IDS = "own_ids"
# The entities a setup disabled itself, rather than their disabled device, as they
# were about to move to an enabled one, with the device they were on.
CONF_DISABLED_FOR_A_MOVE = "disabled_for_a_move"
# The entities a move took off their disabled device, still disabled, by registry
# ID, with that device: enabled once it is.
CONF_DISABLED_WITH = "disabled_with"

# Set once a device that reports the type of a camera is found to be a recorder:
# it is then set up as an NVR, its cameras each on a device of their own.
CONF_RECORDER = "recorder"
# The ID the recorder gave then, unless a made-up one: a device that gives another
# is found out again.
CONF_RECORDER_ID = "recorder_id"
# The ID the device gave when its camera endpoints answered, True if a made-up one:
# a device that worked as a camera is not taken for a recorder.
CONF_CAMERA_ENDPOINTS = "camera_endpoints"

# Default values
DEFAULT_PORT = 80

# The key of the data of the repair issues for the entry they are about.
ISSUE_ENTRY_ID = "entry_id"
# The keys of the data of the repair issue of ambiguous identities.
ISSUE_DEVICES = "devices"
ISSUE_ENTITIES = "entities"
ISSUE_STREAM_IDS = "stream_ids"

# Sent, with the entry ID, once the device rejected the credentials of the entry.
SIGNAL_CREDENTIALS_REJECTED = f"{DOMAIN}_credentials_rejected_{{}}"


@dataclass(frozen=True, kw_only=True)
class ImageSwitchSetting:
    """An on/off image setting that the integration knows."""

    key: str
    # Matched case-insensitively: some firmware spells the same path differently.
    path: str
    enabled_by_default: bool = False


# The detections that get a switch, by their pyHik names, with their keys: the
# camera's "Enable" checkbox of each. The regions or lines inside keep their own.
DETECTION_KEYS: dict[str, str] = {
    "motionDetection": "motion_detection",
    "lineDetection": "line_crossing_detection",
    "fieldDetection": "intrusion_detection",
    "regionEntrance": "region_entrance_detection",
    "regionExiting": "region_exiting_detection",
    "tamperDetection": "video_tampering_detection",
    "sceneChangeDetection": "scene_change_detection",
    "videoLoss": "video_loss_detection",
}

# The switch platform makes a switch of each of these, and the sensor platform a
# read-only sensor when the camera offers only one of the two values. The
# translation key is the key.
IMAGE_SWITCH_SETTINGS: tuple[ImageSwitchSetting, ...] = (
    # Only a camera that has the flag without a mode to go with it gets this one: pyHik
    # folds the flag into the mode, which is then a select.
    ImageSwitchSetting(key="backlight_compensation", path="BLC/enabled"),
    ImageSwitchSetting(
        key="highlight_compensation", path="HLC/enabled", enabled_by_default=True
    ),
    ImageSwitchSetting(
        key="smart_supplement_light",
        path="Exposure/OverexposeSuppress/enabled",
        enabled_by_default=True,
    ),
    # Like the backlight compensation switch: pyHik leaves the flag out for a camera
    # with a flip direction, whose select turns flip off with its "off" option.
    ImageSwitchSetting(key="image_flip", path="ImageFlip/enabled"),
    # Called corridor mode by ISAPI: the picture is turned a quarter turn.
    ImageSwitchSetting(key="rotate", path="corridor/enabled"),
    ImageSwitchSetting(
        key="lens_distortion_correction", path="LensDistortionCorrection/enabled"
    ),
    ImageSwitchSetting(key="image_stabilization", path="EIS/enabled"),
    ImageSwitchSetting(key="digital_slow_shutter", path="DSS/enabled"),
    ImageSwitchSetting(key="image_freeze", path="ImageFreeze/enabled"),
    ImageSwitchSetting(key="lens_initialization", path="LensInitialization/enabled"),
    ImageSwitchSetting(key="proportional_pan", path="proportionalpan/enabled"),
    ImageSwitchSetting(key="image_loss_detection", path="enableImageLossDetection"),
)

# How long a rejection or a removal waits for what else got the stream source.
SOURCE_USERS_TIMEOUT = 10

# The settings of an entry that a setup connects with: new ones replace the
# connection, and its checks compare these.
CONNECTION_KEYS = (
    CONF_HOST,
    CONF_PORT,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_VERIFY_SSL,
)


@dataclass(frozen=True, kw_only=True)
class ImageSelectSetting:
    """An image setting with a list of choices that the integration knows."""

    key: str
    # Matched case-insensitively: some firmware spells the same path differently.
    path: str
    enabled_by_default: bool = True
    # Options are shown by their lowercase key (the camera's value, lowercased
    # and with other characters turned into underscores) so that they can be
    # translated. Values such as shutter speeds are used as the camera reports
    # them instead.
    translate_options: bool = True


# The select platform makes a select of each of these and the sensor platform a
# read-only sensor when the camera offers only one choice. The translation key is the key.
IMAGE_SELECT_SETTINGS: tuple[ImageSelectSetting, ...] = (
    ImageSelectSetting(key="wdr", path="WDR/mode"),
    ImageSelectSetting(key="backlight_compensation_mode", path="BLC/BLCMode"),
    ImageSelectSetting(key="backlight_compensation", path="BLC/enabled"),
    ImageSelectSetting(key="highlight_compensation_mode", path="HLC/HLCMode"),
    ImageSelectSetting(key="day_night_mode", path="IrcutFilter/IrcutFilterType"),
    ImageSelectSetting(
        key="day_night_schedule_type",
        path="IrcutFilter/Schedule/scheduleType",
        enabled_by_default=False,
    ),
    ImageSelectSetting(
        key="night_to_day_sensitivity",
        path="IrcutFilter/nightToDayFilterLevel",
        enabled_by_default=False,
        translate_options=False,
    ),
    ImageSelectSetting(
        key="exposure_mode", path="Exposure/ExposureType", enabled_by_default=False
    ),
    ImageSelectSetting(
        key="p_iris_mode", path="Exposure/pIris/pIrisType", enabled_by_default=False
    ),
    ImageSelectSetting(
        key="smart_supplement_light_mode",
        path="Exposure/OverexposeSuppress/Type",
        enabled_by_default=False,
    ),
    ImageSelectSetting(
        key="shutter_speed", path="Shutter/ShutterLevel", translate_options=False
    ),
    ImageSelectSetting(
        key="max_shutter_speed",
        path="Shutter/maxShutterLevelLimit",
        enabled_by_default=False,
        translate_options=False,
    ),
    ImageSelectSetting(
        key="min_shutter_speed",
        path="Shutter/minShutterLevelLimit",
        enabled_by_default=False,
        translate_options=False,
    ),
    ImageSelectSetting(
        key="iris_level",
        path="Iris/IrisLevel",
        enabled_by_default=False,
        translate_options=False,
    ),
    ImageSelectSetting(
        key="color_mode", path="Color/grayScale/grayScaleMode", enabled_by_default=False
    ),
    ImageSelectSetting(key="noise_reduction", path="NoiseReduce/mode"),
    ImageSelectSetting(key="defog", path="Dehaze/DehazeMode", enabled_by_default=False),
    ImageSelectSetting(key="white_balance", path="WhiteBalance/WhiteBalanceStyle"),
    ImageSelectSetting(
        key="flip_direction", path="ImageFlip/ImageFlipStyle", enabled_by_default=False
    ),
    ImageSelectSetting(
        # The camera UI's video standard: PAL at 50 Hz, NTSC at 60 Hz.
        key="video_standard",
        path="powerLineFrequency/powerLineFrequencyMode",
        enabled_by_default=False,
    ),
    ImageSelectSetting(
        key="supplement_light", path="SupplementLight/supplementLightMode"
    ),
    ImageSelectSetting(
        key="supplement_light_mode",
        path="SupplementLight/mode",
        enabled_by_default=False,
    ),
    ImageSelectSetting(
        key="light_brightness_mode",
        path="SupplementLight/mixedLightBrightnessRegulatMode",
    ),
    ImageSelectSetting(
        key="event_intelligence_brightness_mode",
        path="SupplementLight/EventIntelligenceModeCfg/brightnessRegulatMode",
        enabled_by_default=False,
    ),
    ImageSelectSetting(
        key="ir_light_mode", path="IrLight/mode", enabled_by_default=False
    ),
    ImageSelectSetting(key="scene_mode", path="Scene/mode", enabled_by_default=False),
    ImageSelectSetting(
        key="focus_mode", path="FocusConfiguration/focusStyle", enabled_by_default=False
    ),
    ImageSelectSetting(
        key="focus_distance_mode",
        path="FocusConfiguration/focusDistanceMode",
        enabled_by_default=False,
    ),
    ImageSelectSetting(
        key="focus_limit_mode",
        path="FocusConfiguration/focusLimited",
        enabled_by_default=False,
        translate_options=False,
    ),
    ImageSelectSetting(
        key="digital_slow_shutter_level", path="DSS/DSSLevel", enabled_by_default=False
    ),
    ImageSelectSetting(
        key="zoom_limit_ratio",
        path="ZoomLimit/ZoomLimitRatio",
        enabled_by_default=False,
        translate_options=False,
    ),
    ImageSelectSetting(
        key="capture_mode", path="CaptureMode/mode", enabled_by_default=False
    ),
)

# Fired when the camera changed a setting on its own, or only applies one once it
# restarts: the logbook describes it.
EVENT_IMAGE_SETTING_CHANGED = f"{DOMAIN}_image_setting_changed"
ATTR_MESSAGE = "message"

# Sent once the device's controls are found: the binary sensors of its alarm inputs
# are added then. Formatted with the entry ID.
SIGNAL_DEVICE_CONTROLS = f"{DOMAIN}_device_controls_{{}}"
