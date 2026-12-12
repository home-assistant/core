"""Constants for the yolink integration."""

DOMAIN = "yolink"
MANUFACTURER = "YoLink"
ATTR_DEVICE = "devices"
ATTR_DEVICE_TYPE = "type"
ATTR_DEVICE_NAME = "name"
ATTR_DEVICE_STATE = "state"
ATTR_DEVICE_ID = "deviceId"
CONF_SHORT_PRESS = "short_press"
CONF_LONG_PRESS = "long_press"
YOLINK_EVENT = f"{DOMAIN}_event"

DEV_MODEL_FLEX_FOB_YS3604 = "YS3604"
DEV_MODEL_FLEX_FOB_YS3614 = "YS3614"

SUPPORTED_REMOTERS = {DEV_MODEL_FLEX_FOB_YS3604, DEV_MODEL_FLEX_FOB_YS3614}

CONF_AUTH_TYPE = "auth_type"
AUTH_TYPE_OAUTH = "oauth"
AUTH_TYPE_UAC = "uac"

CONF_UAID = "uaid"
CONF_SECRET_KEY = "secret_key"
CONF_HOME_ID = "home_id"
