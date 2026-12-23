"""WiZ utils."""

from collections.abc import Iterator
from contextlib import contextmanager

from pywizlight import BulbType
from pywizlight.bulblibrary import BulbClass

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import (
    HomeAssistantTCPConnector,
    async_get_clientsession,
)
from homeassistant.util.network import is_ip_address, is_ipv4_address, is_ipv6_address

from .const import DEFAULT_NAME


async def async_resolve_host(hass: HomeAssistant, host: str) -> str:
    """Prefer IPv4 because some dual-stack bulbs only accept WiZ over IPv4."""
    if is_ip_address(host):
        return host

    connector = async_get_clientsession(hass).connector
    assert isinstance(connector, HomeAssistantTCPConnector)
    addresses = await connector.async_resolve_host(host)
    if not addresses:
        raise OSError(f"No addresses for {host}")
    for address in addresses:
        if is_ipv4_address(address["host"]):
            return address["host"]
    return addresses[0]["host"]


@contextmanager
def handle_ipv6_connection_error(ip_address: str) -> Iterator[None]:
    """Translate pywizlight 0.6.7's IPv6 peer address unpacking failure."""
    try:
        yield
    except ValueError as err:
        if not is_ipv6_address(ip_address) or not str(err).startswith(
            "too many values to unpack"
        ):
            raise
        raise OSError("pywizlight could not open an IPv6 connection") from err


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
