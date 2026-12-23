"""WiZ utils."""

import socket

from pywizlight import BulbType
from pywizlight.bulblibrary import BulbClass

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import (
    HomeAssistantTCPConnector,
    async_get_clientsession,
)
from homeassistant.util.network import is_ip_address, is_ipv4_address

from .const import DEFAULT_NAME


async def async_resolve_host(hass: HomeAssistant, host: str) -> str:
    """Resolve DNS and mDNS names to IPv4 for pywizlight's UDP transport."""
    if is_ip_address(host):
        if is_ipv4_address(host):
            return host
        raise OSError("WiZ requires IPv4")

    connector = async_get_clientsession(hass, family=socket.AF_INET).connector
    assert isinstance(connector, HomeAssistantTCPConnector)
    for address in await connector.async_resolve_host(host):
        if is_ipv4_address(address["host"]):
            return address["host"]
    raise OSError(f"No IPv4 address for {host}")


def _short_mac(mac: str) -> str:
    """Get the short mac address from the full mac."""
    return mac.replace(":", "").upper()[-6:]


def name_from_bulb_type_and_mac(bulb_type: BulbType, mac: str) -> str:
    """Generate a name from bulb_type and mac."""
    if bulb_type.bulb_type == BulbClass.RGB:
        if bulb_type.white_channels == 2:
            description = "RGBWW Tunable"
        else:
            description = "RGBW Tunable"
    else:
        description = bulb_type.bulb_type.value
    return f"{DEFAULT_NAME} {description} {_short_mac(mac)}"
