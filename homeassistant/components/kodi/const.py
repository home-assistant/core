"""Constants for the Kodi integration."""

DOMAIN = "kodi"

CONF_WS_PORT = "ws_port"

DEFAULT_PORT = 8080
DEFAULT_SSL = False
DEFAULT_TIMEOUT = 5
DEFAULT_WS_PORT = 9090
DEFAULT_NOTIFY_ICON = "info"
DEFAULT_NOTIFY_DISPLAYTIME = 10000

SIGNAL_WS_CONNECTED = "kodi_ws_connected_{}"
SIGNAL_WS_DISCONNECTED = "kodi_ws_disconnected_{}"

EVENT_TURN_OFF = "kodi.turn_off"
EVENT_TURN_ON = "kodi.turn_on"
