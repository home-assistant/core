"""Constants for the Volvo integration."""

from typing import TYPE_CHECKING

from homeassistant.const import Platform
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .api import ForbiddenRefresh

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

# Kept in hass.data so it survives setup retries.
DATA_REFRESH_FORBIDDEN: HassKey[dict[str, ForbiddenRefresh]] = HassKey(
    f"{DOMAIN}_refresh_forbidden"
)
