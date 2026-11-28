"""Constants for the Anova BLE integration."""

from datetime import timedelta

DOMAIN = "anova_ble"

# Connect briefly this often while stopped, to notice a start at the cooker.
IDLE_UPDATE_INTERVAL = timedelta(minutes=5)
# Keep the connection open and poll this often while cooking.
RUNNING_UPDATE_INTERVAL = timedelta(seconds=30)

# What the cooker accepts; the °C maximum is lower than 211.8 °F converted.
MIN_TEMP_C = 0.0
MAX_TEMP_C = 99.5
MIN_TEMP_F = 32.0
MAX_TEMP_F = 211.8
