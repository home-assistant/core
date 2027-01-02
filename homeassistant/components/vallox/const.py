"""Constants for the Vallox integration."""

from vallox_websocket_api import Profile as VALLOX_PROFILE

DOMAIN = "vallox"
DEFAULT_NAME = "Vallox"

PRESET_MODE_TO_VALLOX_PROFILE = {
    "home": VALLOX_PROFILE.HOME,
    "away": VALLOX_PROFILE.AWAY,
    "boost": VALLOX_PROFILE.BOOST,
    "fireplace": VALLOX_PROFILE.FIREPLACE,
    "extra": VALLOX_PROFILE.EXTRA,
    "auto": VALLOX_PROFILE.AUTO,
}

VALLOX_PROFILE_TO_PRESET_MODE = {
    value: key for (key, value) in PRESET_MODE_TO_VALLOX_PROFILE.items()
}

# The vallox_websocket_api client uses a hardcoded value of 65535 to
# represent an indefinite duration.
PROFILE_DURATION_INDEFINITE = 65535
