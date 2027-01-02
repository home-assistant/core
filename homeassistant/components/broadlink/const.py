"""Constants."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.const import Platform
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .device import BroadlinkDevice
    from .heartbeat import BroadlinkHeartbeat

DOMAIN = "broadlink"

DOMAINS_AND_TYPES = {
    Platform.BINARY_SENSOR: {"HYS", "LIFAAIR"},
    Platform.BUTTON: {"HYS"},
    Platform.CLIMATE: {"HYS"},
    Platform.FAN: {"LIFAAIR"},
    Platform.INFRARED: {"RM4MINI", "RM4PRO", "RM5PLUS", "RMMINI", "RMMINIB", "RMPRO"},
    Platform.LIGHT: {"LB1", "LB2"},
    Platform.NUMBER: {"HYS", "RM4PRO"},
    Platform.RADIO_FREQUENCY: {"RM4PRO", "RMPRO"},
    Platform.REMOTE: {"RM4MINI", "RM4PRO", "RM5PLUS", "RMMINI", "RMMINIB", "RMPRO"},
    Platform.SELECT: {"HYS", "RM4PRO"},
    Platform.SENSOR: {
        "A1",
        "A2",
        "LIFAAIR",
        "MP1S",
        "RM4MINI",
        "RM4PRO",
        "RMPRO",
        "SP2S",
        "SP3S",
        "SP4",
        "SP4B",
    },
    Platform.SWITCH: {
        "BG1",
        "MP1",
        "MP1S",
        "RM4MINI",
        "RM4PRO",
        "RM5PLUS",
        "RMMINI",
        "RMMINIB",
        "RMPRO",
        "SP1",
        "SP2",
        "SP2S",
        "SP3",
        "SP3S",
        "SP4",
        "SP4B",
    },
    Platform.TIME: {"HYS"},
}
DEVICE_TYPES = set.union(*DOMAINS_AND_TYPES.values())

CONF_AUTO_SYNC_TIME = "auto_sync_time"

# Day of the week as Hysen thermostats number it.
DAY_ID_TO_NAME = {
    1: "monday",
    2: "tuesday",
    3: "wednesday",
    4: "thursday",
    5: "friday",
    6: "saturday",
    7: "sunday",
}

DEFAULT_PORT = 80
DEFAULT_TIMEOUT = 5


@dataclass
class BroadlinkData:
    """Class for sharing data within the Broadlink integration."""

    devices: dict[str, BroadlinkDevice] = field(default_factory=dict)
    platforms: dict = field(default_factory=dict)
    heartbeat: BroadlinkHeartbeat | None = None


BROADLINK_DATA: HassKey[BroadlinkData] = HassKey(DOMAIN)

# What RF learning listens on. Sweep lets the device search for the carrier
# while the remote's button is held, which many remotes don't support.
RF_LEARN_SWEEP = "sweep"
RF_LEARN_CUSTOM = "custom"
RF_LEARN_PRESETS: dict[str, float] = {"433_92": 433.92, "315": 315.0}
RF_LEARN_OPTIONS = [RF_LEARN_SWEEP, *RF_LEARN_PRESETS, RF_LEARN_CUSTOM]
RF_LEARN_DEFAULT_CUSTOM_MHZ = 433.92
