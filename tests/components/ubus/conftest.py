"""Fixtures for the OpenWrt (ubus) integration tests."""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

from aioubus import (
    HostapdClients,
    UbusClient,
    parse_dnsmasq_leases,
    parse_odhcpd_leases,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_fixture,
    load_json_object_fixture,
)

from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    DEFAULT_DHCP_SOFTWARE,
    DOMAIN,
)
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
    CONF_DHCP_SOFTWARE: DEFAULT_DHCP_SOFTWARE,
}

MAC_PHONE = "aa:bb:cc:dd:ee:ff"
MAC_LAPTOP = "11:22:33:44:55:66"
MAC_GUEST = "99:88:77:66:55:44"


def authorized_on_all_interfaces(*macs: str) -> Callable[[str], HostapdClients]:
    """Return a get_hostapd_clients side effect authorizing the MACs everywhere."""
    return lambda interface: HostapdClients.from_json(
        interface, {"clients": {mac: {"authorized": True} for mac in macs}}
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.ubus.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def dhcp_software() -> str:
    """Return the DHCP software the mock config entry is created with."""
    return DEFAULT_DHCP_SOFTWARE


@pytest.fixture
def mock_config_entry(dhcp_software: str) -> MockConfigEntry:
    """Return a mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_DHCP_SOFTWARE: dhcp_software},
        title=MOCK_HOST,
    )


@pytest.fixture
def mock_ubus_client() -> Generator[MagicMock]:
    """Mock the aioubus client with parsed router responses."""
    with patch(
        "homeassistant.components.ubus.coordinator.UbusClient", autospec=True
    ) as mock_client:
        client = mock_client.return_value
        # A client roaming between bands can be listed on both interfaces,
        # authorized on only one of them.
        hostapd_clients = {
            interface: HostapdClients.from_json(
                interface, load_json_object_fixture(fixture, DOMAIN)
            )
            for interface, fixture in (
                ("phy0-ap0", "hostapd_clients.json"),
                ("phy1-ap0", "hostapd_clients_5g.json"),
            )
        }
        client.list_hostapd_interfaces.return_value = tuple(hostapd_clients)
        client.get_hostapd_clients.side_effect = hostapd_clients.__getitem__
        client.get_dnsmasq_leases.return_value = parse_dnsmasq_leases(
            load_fixture("dhcp.leases", DOMAIN)
        )
        client.get_odhcpd_ipv4_leases.return_value = parse_odhcpd_leases(
            load_json_object_fixture("odhcpd_ipv4leases.json", DOMAIN)
        )
        yield mock_client


@pytest.fixture
def mock_ap_entry() -> MockConfigEntry:
    """Return a config entry for an access point without a DHCP server."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_HOST: MOCK_AP_HOST, CONF_DHCP_SOFTWARE: "none"},
        title=MOCK_AP_HOST,
    )


@pytest.fixture
def mock_ap_client(mock_ubus_client: MagicMock) -> MagicMock:
    """Mock the client of the access point, which starts without clients."""
    router = mock_ubus_client.return_value
    access_point = create_autospec(UbusClient, instance=True)
    access_point.list_hostapd_interfaces.return_value = ("phy0-ap0",)
    access_point.get_hostapd_clients.side_effect = authorized_on_all_interfaces()

    def _create_client(host: str, *args: Any, **kwargs: Any) -> MagicMock:
        return access_point if host == MOCK_AP_HOST else router

    mock_ubus_client.side_effect = _create_client
    return access_point
