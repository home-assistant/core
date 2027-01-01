"""Core constants for the Greencell EVSE Home Assistant integration."""

from typing import Final

# Greencell constants

DOMAIN = "greencell"
MANUFACTURER: Final = "Greencell"

# Topics

GREENCELL_BROADCAST_TOPIC = "/greencell/broadcast"
GREENCELL_DISC_TOPIC = "/greencell/broadcast/device"

# Device names

GREENCELL_HABU_DEN = "Habu Den"
GREENCELL_OTHER_DEVICE = "Greencell Device"

# Other constants

DISCOVERY_TIMEOUT = 30.0
CONF_SERIAL_NUMBER = "serial_number"
SIGNAL_ACCESS_CHANGED = "greencell_access_changed_{}"
