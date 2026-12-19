"""Constants for the IPP integration."""

# Integration domain
DOMAIN = "ipp"

# Attributes
ATTR_COMMAND_SET = "command_set"
ATTR_INFO = "info"
ATTR_MARKER_TYPE = "marker_type"
ATTR_MARKER_LOW_LEVEL = "marker_low_level"
ATTR_MARKER_HIGH_LEVEL = "marker_high_level"
ATTR_SERIAL = "serial"
ATTR_STATE_MESSAGE = "state_message"
ATTR_STATE_REASON = "state_reason"
ATTR_URI_SUPPORTED = "uri_supported"

# Printers waking from sleep can take well over pyipp's own default
REQUEST_TIMEOUT = 30

# Config Keys
CONF_BASE_PATH = "base_path"
# The printer needs the older cipher suites of the intermediate TLS profile
CONF_LEGACY_TLS = "legacy_tls"
CONF_SERIAL = "serial"
CONF_TLS = "tls"
