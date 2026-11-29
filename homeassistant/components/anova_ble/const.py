"""Constants for the Anova BLE integration."""

from datetime import timedelta

DOMAIN = "anova_ble"

# Connect briefly this often while stopped, to notice a start at the cooker.
IDLE_UPDATE_INTERVAL = timedelta(minutes=5)
# Keep the connection open and poll this often while cooking.
RUNNING_UPDATE_INTERVAL = timedelta(seconds=30)
