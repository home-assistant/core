"""Constants for Bravia TV integration."""

from enum import StrEnum
from typing import Final

ATTR_CID: Final = "cid"
ATTR_MAC: Final = "macAddr"
ATTR_MANUFACTURER: Final = "Sony"

CONF_NICKNAME: Final = "nickname"
CONF_USE_PSK: Final = "use_psk"
CONF_USE_SSL: Final = "use_ssl"

DOMAIN: Final = "braviatv"
LEGACY_CLIENT_ID: Final = "HomeAssistant"
NICKNAME_PREFIX: Final = "Home Assistant"

POWER_SAVING_MODE: Final = "power_saving_mode"
# State keys must be snake_case, the TV API uses camelCase
POWER_SAVING_MODES: Final = {
    "off": "off",
    "low": "low",
    "high": "high",
    "picture_off": "pictureOff",
}


class SourceType(StrEnum):
    """Source type for Sony TV Integration."""

    APP = "app"
    CHANNEL = "channel"
    INPUT = "input"
