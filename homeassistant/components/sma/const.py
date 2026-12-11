"""Constants for the sma integration."""

DOMAIN = "sma"

CONF_GROUP = "group"
CONF_DEVICE_TYPE = "device_type"
CONF_SERIAL = "serial"

DEVICE_TYPE_WEBCONNECT = "webconnect"
DEVICE_TYPE_HOMEMANAGER = "homemanager"

DEFAULT_SCAN_INTERVAL = 5

# Home Manager 2.0 telegrams arrive about once per second.
HOMEMANAGER_TIMEOUT = 60
HOMEMANAGER_DISCOVERY_TIMEOUT = 6

PHASES = ("L1", "L2", "L3")

GROUPS = ["user", "installer"]
