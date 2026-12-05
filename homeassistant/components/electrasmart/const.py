"""Constants for the Electra Air Conditioner integration."""

DOMAIN = "electrasmart"

CONF_PHONE_NUMBER = "phone_number"
CONF_OTP = "one_time_password"
CONF_IMEI = "imei"
SCAN_INTERVAL_SEC = 30
API_DELAY = 5
UNAVAILABLE_THRESH_SEC = 120
PRESET_NONE = "None"
PRESET_SHABAT = "Shabat"

# What the integration knows about the write of a single AC lives on
# ``hass.data`` under this key rather than on the coordinator, so an entry
# reloaded while a command is still in flight keeps the lock that command
# holds, the AC counting as busy, the pause it opened and the write whose
# answer never came.
WRITE_STATES = f"{DOMAIN}_write_states"
