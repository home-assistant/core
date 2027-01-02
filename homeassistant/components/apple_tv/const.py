"""Constants for the Apple TV integration."""

from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from . import AppleTVManager

DOMAIN = "apple_tv"

# The manager of each loaded config entry, by the unique ID of the entry
DATA_MANAGERS: HassKey[dict[str, AppleTVManager]] = HassKey(DOMAIN)

CONF_CREDENTIALS = "credentials"
CONF_IDENTIFIERS = "identifiers"

CONF_START_OFF = "start_off"

SIGNAL_CONNECTED = "apple_tv_connected"
SIGNAL_DISCONNECTED = "apple_tv_disconnected"
SIGNAL_GROUP_CHANGED = "apple_tv_group_changed"
