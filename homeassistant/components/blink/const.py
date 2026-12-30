"""Constants for Blink."""

from homeassistant.const import Platform

DOMAIN = "blink"
# Legacy globally-shared OAuth identifier every install used to send. Blink's
# authorize endpoint now rejects it (HTTP 406); kept only to detect and drop
# it on migration/reauth so blinkpy can mint a per-install UUID instead.
LEGACY_HARDWARE_ID = "Home Assistant"

DEFAULT_BRAND = "Blink"
DEFAULT_ATTRIBUTION = "Data provided by immedia-semi.com"
DEFAULT_SCAN_INTERVAL = 300

TYPE_CAMERA_ARMED = "motion_enabled"
TYPE_MOTION_DETECTED = "motion_detected"
TYPE_TEMPERATURE = "temperature"
TYPE_BATTERY = "battery"
TYPE_WIFI_STRENGTH = "wifi_strength"


PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.SENSOR,
    Platform.SWITCH,
]
