"""Constants for the Concord232 integration."""

from typing import Final

DOMAIN: Final = "concord232"

DEFAULT_PORT: Final = 5007

# Seconds to wait for the server to answer while connecting
CONNECT_TIMEOUT: Final = 10

MODE_AUDIBLE: Final = "audible"
MODE_SILENT: Final = "silent"
DEFAULT_MODE: Final = MODE_AUDIBLE

CONF_EXCLUDE_ZONES: Final = "exclude_zones"
CONF_ZONE_TYPES: Final = "zone_types"
# Entry data of an entry imported from YAML: the platforms the YAML configured
CONF_PLATFORMS: Final = "platforms"
