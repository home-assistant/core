"""Integration-wide constants and tuning knobs.

A name only one module uses lives in that module. The device layer's constants
(KEY_*, RAINMAKER_*) come from ``aioespweaver.specs``.
"""

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "esp_weaver"


PLATFORMS: Final[tuple[Platform, ...]] = (Platform.LIGHT,)

# Config entry keys
CONF_NODE_ID: Final = "node_id"
CONF_CUSTOM_POP: Final = "custom_pop"
CONF_SECURITY_VERSION: Final = "security_version"
# Whether the device's mDNS record said what it is; False for older firmware,
# whose model is then not held against the product (aioespweaver.profiles.fit).
CONF_IDENTITY_ADVERTISED: Final = "identity_advertised"
