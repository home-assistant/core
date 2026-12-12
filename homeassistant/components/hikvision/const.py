"""Constants for the Hikvision integration."""

from dataclasses import dataclass

DOMAIN = "hikvision"

# The registry IDs of the earlier copies a repair offered, and the user did not
# keep: a setup does not ask about them again.
CONF_DECLINED = "declined_copies"
# Whether pyHik made up the entry's unique ID, a random one, because the device's
# own ID is too short. Not known for entries created before it was recorded.
CONF_RANDOM_ID = "random_id"
# Whether only the user confirmed it, not the device: an ID the device gives as its
# own is still checked against the entry's. The stable ID pyHik derived when the
# user confirmed the device, if it was one, checked at the next reauthentication.
CONF_CONFIRMED_ID = "confirmed_id"
# The IDs other devices at the entry's address gave as their own: the copies under
# them are not those of made-up IDs, even with the form of one.
CONF_OWN_IDS = "own_ids"

# Default values
DEFAULT_PORT = 80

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
