"""Constants for the Anova BLE integration."""

from datetime import timedelta

DOMAIN = "anova_ble"

# Connect briefly this often while stopped, to notice a start at the cooker.
IDLE_UPDATE_INTERVAL = timedelta(minutes=5)
# Keep the connection open and poll this often while cooking.
RUNNING_UPDATE_INTERVAL = timedelta(seconds=30)

# The cooker cannot report a timer that has not been started, so the duration
# to start it with is kept in Home Assistant.
DEFAULT_TIMER_MINUTES = 60
