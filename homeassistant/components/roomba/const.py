"""The roomba constants."""

from homeassistant.const import Platform

DOMAIN = "roomba"
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.VACUUM]
CONF_CERT = "certificate"
CONF_BLID = "blid"
DEFAULT_CERT = "/etc/ssl/certs/ca-certificates.crt"
ROOMBA_SESSION = "roomba_session"
CONF_CONTINUOUS = "continuous"
DEFAULT_CONTINUOUS = True
DISCONNECT_TIMEOUT_SECONDS = 3
