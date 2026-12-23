"""Constants for the Nintendo Switch parental controls integration."""

DOMAIN = "nintendo_parental_controls"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_SESSION_TOKEN = "session_token"

# Nintendo's app fails to load a console whose playtime limit is off this step
PLAYTIME_STEP = 15

BEDTIME_ALARM_MIN = "16:00"
BEDTIME_ALARM_MAX = "23:00"
BEDTIME_ALARM_DISABLE = "00:00"

BEDTIME_END_TIME_MIN = "05:00"
BEDTIME_END_TIME_MAX = "09:00"

APP_SETUP_URL = (
    "https://www.nintendo.com/my/support/switch/parentalcontrols/app/setup.html"
)
