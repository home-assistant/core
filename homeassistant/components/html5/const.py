"""Constants for the HTML5 component."""

import asyncio
from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .entity import Registration

DOMAIN = "html5"
DATA_HASS_CONFIG = "html5_hass_config"

ATTR_VAPID_PUB_KEY = "vapid_pub_key"
ATTR_VAPID_PRV_KEY = "vapid_prv_key"
ATTR_VAPID_EMAIL = "vapid_email"

REGISTRATIONS_FILE = "html5_push_registrations.conf"
SIGNAL_REGISTRATION_UPDATED = f"{DOMAIN}_registration_updated"
DATA_REGISTRATIONS: HassKey[dict[str, Registration]] = HassKey(
    f"{DOMAIN}_registrations"
)
DATA_REGISTRATIONS_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_registrations_lock")

ATTR_ACTION = "action"
ATTR_DATA = "data"
ATTR_TARGET = "target"
ATTR_REQUIRE_INTERACTION = "require_interaction"
ATTR_TAG = "tag"
ATTR_TIMESTAMP = "timestamp"
ATTR_SUBSCRIPTION = "subscription"
ATTR_ENDPOINT = "endpoint"
