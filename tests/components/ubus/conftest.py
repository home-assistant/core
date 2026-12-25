"""Fixtures for the OpenWrt (ubus) integration tests."""

from collections.abc import Callable, Generator
from unittest.mock import AsyncMock, MagicMock, patch

from aioubus import HostapdClients, parse_dnsmasq_leases, parse_odhcpd_leases
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_fixture,
    load_json_object_fixture,
)

from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    CONF_ZONE,
    DEFAULT_DHCP_SOFTWARE,
    DOMAIN,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant

MOCK_HOST = "192.168.1.1"

# The CEV 1 router connection data — the legacy entry data and the router
# subentry data share these keys.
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


def router_subentry(**overrides: object) -> dict[str, object]:
    """Return one router subentry's storage shape, with overrides applied."""
    return {
        "data": {**MOCK_CONFIG, **overrides},
        "subentry_type": SUBENTRY_TYPE_ROUTER,
        "title": str(overrides.get(CONF_HOST, MOCK_HOST)),
        "unique_id": str(overrides.get(CONF_HOST, MOCK_HOST)),
    }


@pytest.fixture
def entity_registry_enabled_by_default() -> Generator[None]:
    """Ensure ubus device_tracker entities are enabled in the registry.

    Core's ``ScannerEntity`` creates scanned trackers disabled by default; the
    tests that exercise an enabled tracker's state opt into this fixture rather
    than having the integration override the default.
    """
    with patch(
        "homeassistant.components.ubus.device_tracker.UbusScannerEntity.entity_registry_enabled_default",
        return_value=True,
    ):
        yield


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.ubus.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def zone_entities(hass: HomeAssistant) -> None:
    """Create the zone entities entries bind to (the zone component is not set up)."""
    hass.states.async_set(
        "zone.home",
        "home",
        {
            "friendly_name": "Home",
            "latitude": 32.776,
            "longitude": -117.071,
            "radius": 100.0,
            "passive": False,
        },
    )
    hass.states.async_set(
        "zone.work",
        "work",
        {
            "friendly_name": "Work",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 100.0,
            "passive": False,
        },
    )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a CEV 2 zone config entry bound to zone.home with one router."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONE: "zone.home"},
        title="Home",
        subentries_data=[router_subentry()],
    )


@pytest.fixture
def mock_cev1_entry() -> MockConfigEntry:
    """Return a legacy CEV 1 single-router config entry."""
    return MockConfigEntry(
        domain=DOMAIN, version=1, data=dict(MOCK_CONFIG), title=MOCK_HOST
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
