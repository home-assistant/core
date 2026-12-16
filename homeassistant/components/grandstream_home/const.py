"""Constants for the Grandstream Home integration."""

DOMAIN = "grandstream_home"

CONF_SW_VERSION = "sw_version"

COORDINATOR_UPDATE_INTERVAL = 10

# HA bus events fired by the webhook receiver
ALARM_EVENT_NAME = "grandstream_alarm"
BIZ_EVENT_NAME = "grandstream_biz"

# Config entry key holding the per-entry webhook id for device notifications
CONF_WEBHOOK_ID = "webhook_id"
