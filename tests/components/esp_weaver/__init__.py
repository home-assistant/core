"""Tests for the ESP-Weaver integration."""

import socket
from unittest.mock import AsyncMock, MagicMock, patch

from aioespweaver.discovery.network import MDNS_SERVICE_TYPE
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set the entry up and let everything it started settle."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def announce(
    hass: HomeAssistant,
    mock_browser: MagicMock,
    node_id: str,
    ip: str,
    port: int,
    times: int = 1,
) -> None:
    """Have a node announce itself on mDNS, and let what follows settle."""
    listener = mock_browser.call_args.args[2]
    with patch("aioespweaver.discovery.network.AsyncServiceInfo") as info_class:
        info = info_class.return_value
        info.async_request = AsyncMock(return_value=True)
        info.addresses = [socket.inet_aton(ip)]
        info.port = port
        info.properties = {b"node_id": node_id.encode()}
        for _ in range(times):
            listener.add_service(
                MagicMock(), MDNS_SERVICE_TYPE, f"{node_id}.{MDNS_SERVICE_TYPE}"
            )
        await hass.async_block_till_done()
