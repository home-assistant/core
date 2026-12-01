"""Constants for the Bring! integration."""

from datetime import timedelta

from bring_api import BringUserNotificationMessage

from homeassistant.util.signal_type import SignalTypeFormat

DOMAIN = "bring"

CONF_INSTALLATION_ID = "installation_id"

POLLING_INTERVAL = timedelta(seconds=90)
ACTIVITY_POLLING_INTERVAL = timedelta(minutes=10)
PUSH_SAFETY_POLLING_INTERVAL = timedelta(minutes=60)

SIGNAL_NOTIFICATION: SignalTypeFormat[BringUserNotificationMessage] = SignalTypeFormat(
    "bring_notification_{}"
)
