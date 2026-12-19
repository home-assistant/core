"""Constants for the Volvo integration."""

from homeassistant.const import Platform
from homeassistant.util.hass_dict import HassKey

DOMAIN = "volvo"
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.LOCK,
    Platform.SENSOR,
]

API_NONE_VALUE = "UNSPECIFIED"
CONF_VIN = "vin"
DATA_BATTERY_CAPACITY = "battery_capacity_kwh"
MANUFACTURER = "Volvo"
VOLVO_DEV_PORTAL_URL = "https://developer.volvocars.com/account/#your-api-applications"

# Per entry, the forbidden refresh token and when it was first forbidden.
# Kept in hass.data so it survives setup retries.
DATA_REFRESH_FORBIDDEN: HassKey[dict[str, tuple[str, float]]] = HassKey(
    f"{DOMAIN}_refresh_forbidden"
)
