"""Constants for the Axis component."""

import logging

from homeassistant.const import Platform

LOGGER = logging.getLogger(__package__)

DOMAIN = "axis"

ATTR_MANUFACTURER = "Axis Communications AB"
ATTR_PORT = "port"

CONF_COMPANION = "companion"
CONF_STREAM_PROFILE = "stream_profile"
CONF_VIDEO_SOURCE = "video_source"

DEFAULT_EVENTS = True
DEFAULT_STREAM_PROFILE = "No stream profile"
DEFAULT_TRIGGER_TIME = 0
DEFAULT_VIDEO_SOURCE = "No video source"

SERVICE_ACTIVATE_VIRTUAL_INPUT = "activate_virtual_input"
SERVICE_DEACTIVATE_VIRTUAL_INPUT = "deactivate_virtual_input"

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.SWITCH,
]
