"""Constants for the OpenWrt (ubus) integration."""

from enum import StrEnum

DOMAIN = "ubus"

CONF_DHCP_SOFTWARE = "dhcp_software"
CONF_SCOPE = "scope"

DEFAULT_SSL = False
DEFAULT_VERIFY_SSL = True


class Scope(StrEnum):
    """Which clients a config entry tracks."""

    WIFI = "wifi"
    """Clients of the device's own Wi-Fi."""
    LAN = "lan"
    """Every client on the device's LAN."""


SIGNAL_CLIENTS_UPDATED = f"{DOMAIN}_clients_updated"
