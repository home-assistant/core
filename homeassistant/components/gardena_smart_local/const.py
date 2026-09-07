"""Constants for the GARDENA smart local integration."""

from gardena_smart_local_api.devices.irrigation import (
    Gen1IrrigationControl,
    Gen1WaterControl,
    Gen2IrrigationControl,
    Gen2WaterControl,
)

DOMAIN = "gardena_smart_local"

DEFAULT_PORT = 8443

CONF_FINGERPRINT = "fingerprint"
CONF_KNOWN_DEVICES = "known_devices"
CONF_PENDING_EXCLUSIONS = "pending_exclusions"

DEFAULT_VALVE_DURATION_MINUTES = 30

COMMAND_REPLY_TIMEOUT = 10

# Device classes this valve-only integration exposes entities for. Discovery
# and inclusion also return sensors, mowers and other classes; those must not
# get a config subentry (it would be empty, and removing it would still run a
# factory reset on the device).
type SupportedDevice = (
    Gen1IrrigationControl | Gen1WaterControl | Gen2IrrigationControl | Gen2WaterControl
)
SUPPORTED_DEVICE_CLASSES: tuple[type[SupportedDevice], ...] = (
    Gen1IrrigationControl,
    Gen1WaterControl,
    Gen2IrrigationControl,
    Gen2WaterControl,
)
