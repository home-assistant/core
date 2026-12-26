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
# The first derived ID a setup saw, for an entry with a random ID.
CONF_DERIVED_ID = "stable_id"

# Default values
DEFAULT_PORT = 80

# The key of the data of the repair issues for the entry they are about.
ISSUE_ENTRY_ID = "entry_id"

# Sent, with the entry ID, once the device rejected the credentials of the entry.
SIGNAL_CREDENTIALS_REJECTED = f"{DOMAIN}_credentials_rejected_{{}}"


@dataclass(frozen=True, kw_only=True)
class ImageSwitchSetting:
    """An on/off image setting that the integration knows."""

    key: str
    # Matched case-insensitively: some firmware spells the same path differently.
    path: str
    enabled_by_default: bool = False


# The switch platform makes a switch of each of these. The translation key is
# the key.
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
