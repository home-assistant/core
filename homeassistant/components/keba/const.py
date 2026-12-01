"""Constants for the KEBA charging station integration."""

from enum import StrEnum

DOMAIN = "keba"
INTEGRATION_TITLE = "Keba Charging Station"

CONF_ENTRY = "entry"
CONF_RFID = "rfid"
CONF_FS = "failsafe"
CONF_FS_TIMEOUT = "failsafe_timeout"
CONF_FS_FALLBACK = "failsafe_fallback"
CONF_FS_PERSIST = "failsafe_persist"
CONF_FS_INTERVAL = "refresh_interval"

DEFAULT_RFID = "00845500"
DEFAULT_FS = False
DEFAULT_FS_TIMEOUT = 30
DEFAULT_FS_FALLBACK = 6
DEFAULT_FS_PERSIST = 0
DEFAULT_FS_INTERVAL = 5


class KebaService(StrEnum):
    """Store keys for KEBA services."""

    REQUEST_DATA = "request_data"
    AUTHORIZE = "authorize"
    DEAUTHORIZE = "deauthorize"
    SET_ENERGY = "set_energy"
    SET_CURRENT = "set_current"
    ENABLE = "enable"
    DISABLE = "disable"
    SET_FAILSAFE = "set_failsafe"


class KebaServiceArgument(StrEnum):
    """Store keys for KEBA service arguments."""

    ENERGY = "energy"
    CURRENT = "current"
    FAILSAFE_TIMEOUT = "failsafe_timeout"
    FAILSAFE_FALLBACK = "failsafe_fallback"
    FAILSAFE_PERSIST = "failsafe_persist"
