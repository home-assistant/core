"""Constants for the eGauge integration."""

import logging

DOMAIN = "egauge"
LOGGER = logging.getLogger(__package__)

MANUFACTURER = "eGauge Systems"
MODEL = "eGauge Energy Monitor"
COORDINATOR_UPDATE_INTERVAL_SECONDS = 30

CONF_INVERT_REGISTERS = "invert_registers"
CONF_INVERT_BASELINES = "invert_baselines"
INVERT_BASELINE_COUNTER = "counter"
INVERT_BASELINE_SINCE = "since"
