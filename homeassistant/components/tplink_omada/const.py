"""Constants for the TP-Link Omada integration."""

from enum import StrEnum

DOMAIN = "tplink_omada"
CONF_ENABLE_DEVICE_TRACKERS = "enable_device_trackers"


class OmadaDeviceStatus(StrEnum):
    """Possible composite status values for Omada devices."""

    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    PENDING = "pending"
    HEARTBEAT_MISSED = "heartbeat_missed"
    ISOLATED = "isolated"
    ADOPT_FAILED = "adopt_failed"
    MANAGED_EXTERNALLY = "managed_externally"
