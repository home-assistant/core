"""Constants for the Sony Infrared integration."""

from enum import StrEnum

DOMAIN = "sony_infrared"
CONF_DEVICE_TYPE = "device_type"
CONF_INFRARED_ENTITY_ID = "infrared_entity_id"

# A key press on a Sony remote sends at least three identical frames, and some
# devices ignore a single frame.
DEFAULT_SIRC_REPEAT_COUNT = 2


class SonyDeviceType(StrEnum):
    """Sony device types."""

    TV = "tv"
    BLURAY = "bluray"
