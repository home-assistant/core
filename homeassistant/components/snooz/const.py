"""Constants for the Snooz component."""

from pysnooz import SnoozDeviceModel

from homeassistant.const import Platform

DOMAIN = "snooz"
PLATFORMS: list[Platform] = [Platform.FAN]

CONF_FIRMWARE_VERSION = "firmware_version"

MANUFACTURER = "SNOOZ"
MODEL_NAMES: dict[SnoozDeviceModel, str] = {
    SnoozDeviceModel.ORIGINAL: "Original",
    SnoozDeviceModel.PRO: "Pro",
    SnoozDeviceModel.BREEZ: "Breez",
}

DEFAULT_TRANSITION_DURATION = 20
