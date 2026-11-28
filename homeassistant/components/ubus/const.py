"""Constants for the OpenWrt (ubus) integration."""

from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .hub import HubLifecycleManager

DOMAIN = "ubus"

DATA_UBUS: HassKey[HubLifecycleManager] = HassKey(DOMAIN)

SUBENTRY_TYPE_ROUTER = "router"

CONF_DHCP_SOFTWARE = "dhcp_software"
DEFAULT_DHCP_SOFTWARE = "dnsmasq"
DHCP_SOFTWARES = ["dnsmasq", "odhcpd", "none"]
DEFAULT_SSL = False
DEFAULT_VERIFY_SSL = True

SIGNAL_CLIENTS_UPDATED = f"{DOMAIN}_clients_updated"
