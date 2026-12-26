"""Fixtures for the OpenWrt (ubus) integration tests."""

from collections.abc import Generator, Mapping
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

from aioubus import (
    Capabilities,
    CapabilityReason,
    Presence,
    PresenceInput,
    PresenceSource,
    PresentClient,
    SourceStatus,
    UbusClient,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ubus.const import CONF_SCOPE, DOMAIN, Scope
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)

MOCK_HOST = "192.168.1.1"
MOCK_AP_HOST = "192.168.1.2"

MOCK_CONFIG = {
    CONF_HOST: MOCK_HOST,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "password",
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
    CONF_SCOPE: Scope.WIFI,
}

MAC_PHONE = "aa:bb:cc:dd:ee:ff"
MAC_LAPTOP = "11:22:33:44:55:66"
MAC_GUEST = "99:88:77:66:55:44"


def capabilities(
    *,
    wifi: CapabilityReason = CapabilityReason.OK,
    neighbor: CapabilityReason = CapabilityReason.OK,
    arp: CapabilityReason = CapabilityReason.OK,
    network_devices: CapabilityReason = CapabilityReason.OK,
) -> Capabilities:
    """Return the state of every presence source."""
    return Capabilities(
        sources=MappingProxyType(
            {
                PresenceSource.WIFI: SourceStatus(wifi),
                PresenceSource.NEIGHBOR: SourceStatus(neighbor),
                PresenceSource.ARP: SourceStatus(arp),
            }
        ),
        inputs=MappingProxyType(
            {PresenceInput.NETWORK_DEVICES: SourceStatus(network_devices)}
        ),
    )


def wifi_presence(
    clients: Mapping[str, str | None],
    reason: CapabilityReason = CapabilityReason.OK,
) -> Presence:
    """Return a presence result with the clients and their hostnames."""
    return Presence(
        clients=MappingProxyType(
            {
                mac: PresentClient(
                    mac=mac,
                    ip_address=None,
                    sources=frozenset({PresenceSource.WIFI}),
                    interface="phy0-ap0",
                    hostname=hostname,
                )
                for mac, hostname in clients.items()
            }
        ),
        wifi_available=reason is CapabilityReason.OK,
        arp_scan_available=False,
        status=capabilities(wifi=reason),
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.ubus.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, title=MOCK_HOST, version=2, minor_version=2
    )


@pytest.fixture
def mock_ubus_client() -> Generator[MagicMock]:
    """Mock the aioubus client with the phone and laptop connected over Wi-Fi."""
    with patch(
        "homeassistant.components.ubus.coordinator.UbusClient", autospec=True
    ) as mock_client:
        mock_client.return_value.get_presence.return_value = wifi_presence(
            {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"}
        )
        mock_client.return_value.check_capabilities.return_value = capabilities()
        yield mock_client


@pytest.fixture
def mock_ap_entry() -> MockConfigEntry:
    """Return a config entry for an access point which knows no hostnames."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_HOST: MOCK_AP_HOST},
        title=MOCK_AP_HOST,
        version=2,
        minor_version=2,
    )


@pytest.fixture
def mock_ap_client(mock_ubus_client: MagicMock) -> MagicMock:
    """Mock the client of the access point, which starts without clients."""
    router = mock_ubus_client.return_value
    access_point = create_autospec(UbusClient, instance=True)
    access_point.get_presence.return_value = wifi_presence({})

    def _create_client(host: str, *args: Any, **kwargs: Any) -> MagicMock:
        return access_point if host == MOCK_AP_HOST else router

    mock_ubus_client.side_effect = _create_client
    return access_point
