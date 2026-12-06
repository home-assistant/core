"""Constants for the OpenWrt (ubus) integration."""

from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .hub import HubLifecycleManager
    from .poll_queue import PollQueue

DOMAIN = "ubus"

DATA_UBUS: HassKey[HubLifecycleManager] = HassKey(DOMAIN)

DATA_UBUS_POLL_QUEUE: HassKey[PollQueue] = HassKey("ubus_poll_queue")

# The highest config entry schema version this release can read; an
# entry on a newer schema belongs to a newer release and is left in
# place.
CONFIG_ENTRY_VERSION = 2

HUB_TITLE = "OpenWrt (ubus)"

SUBENTRY_TYPE_ROUTER = "router"

CONF_DHCP_SOFTWARE = "dhcp_software"
DEFAULT_DHCP_SOFTWARE = "dnsmasq"
DHCP_SOFTWARES = ["dnsmasq", "odhcpd", "none"]
DEFAULT_SSL = False
DEFAULT_VERIFY_SSL = True

SIGNAL_CLIENTS_UPDATED = f"{DOMAIN}_clients_updated"
