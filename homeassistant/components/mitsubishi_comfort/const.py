"""Constants for the Mitsubishi Comfort integration."""

from datetime import timedelta
from typing import Final

from mitsubishi_comfort import DeviceInfo

from homeassistant.const import Platform
from homeassistant.util.hass_dict import HassKey

DOMAIN: Final = "mitsubishi_comfort"
PLATFORMS: Final = [Platform.CLIMATE]

# Config entry data key holding the per-device LAN address cache, keyed by the
# device's formatted MAC. The cloud API only returns each device's MAC, never
# its LAN IP, so addresses come from DHCP discovery (live and cached sightings)
# and from manual entry in the repair flow, then persisted here to survive
# restarts.
CONF_ADDRESSES: Final = "addresses"

# Config entry data key holding per-device discovery fields (the Socket.IO-fetched
# password, plus the cryptoSerial and MAC read from the device status endpoint),
# keyed by serial and replayed via discover_devices(cached_credentials=...) so
# later setup attempts can reuse every field already recovered.
CONF_CREDENTIALS: Final = "credentials"

# Devices discovered by the config flow, keyed by the account's unique ID and
# consumed by the entry's first setup. Fetching missing passwords can take a
# minute, and the request that finishes the flow waits for that setup, so the
# first setup reuses the flow's discovery instead of fetching them again.
DISCOVERED_DEVICES: HassKey[dict[str, dict[str, DeviceInfo]]] = HassKey(
    f"{DOMAIN}_discovered_devices"
)

DEFAULT_SCAN_INTERVAL = timedelta(seconds=60)
DEFAULT_CONNECT_TIMEOUT: Final = 1.2
DEFAULT_RESPONSE_TIMEOUT: Final = 8.0
