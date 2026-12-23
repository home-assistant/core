"""Constants for the Intesis Modbus integration."""

from typing import Final

DOMAIN: Final = "intesis_modbus"

CONF_UNIT_ID: Final = "unit_id"
CONF_BAUDRATE: Final = "baudrate"
CONF_MODEL: Final = "model"
CONF_TEMPERATURE_FORMAT: Final = "temperature_format"
CONF_HAS_VANE: Final = "has_vane"

TYPE_SERIAL: Final = "serial"
TYPE_TCP: Final = "tcp"

# Repair issues that continue in the reconfigure flow of the entry
ISSUE_DEVICE_IN_USE: Final = "device_in_use"
ISSUE_WRONG_MODEL: Final = "wrong_model"
