"""Fixtures for the OpenWrt (ubus) integration tests."""

from collections.abc import Generator, Mapping
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

from aioubus import (
    Capabilities,
    CapabilityReason,
    Presence,
    PresenceSource,
    PresentClient,
    SourceStatus,
    UbusClient,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ubus.const import CONF_ZONE, DOMAIN, SUBENTRY_TYPE_ROUTER
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant

MOCK_HOST = "192.168.1.1"
MOCK_AP_HOST = "192.168.1.2"

# The CEV 1 router connection data — the legacy entry data and the router
# subentry data share these keys.
MOCK_CONFIG = {
    CONF_HOST: MOCK_HOST,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "password",
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
}

MAC_PHONE = "aa:bb:cc:dd:ee:ff"
MAC_LAPTOP = "11:22:33:44:55:66"
MAC_GUEST = "99:88:77:66:55:44"


def wifi_presence(
    clients: Mapping[str, str | None],
    reason: CapabilityReason = CapabilityReason.OK,
) -> Presence:
    """Return a Wi-Fi-only presence result with the clients and their hostnames."""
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
        status=Capabilities(
            sources=MappingProxyType({PresenceSource.WIFI: SourceStatus(reason)})
        ),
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
    """Return a CEV 3 zone config entry bound to zone.home with one router."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=3,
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
    """Mock the aioubus client with the phone and laptop connected over Wi-Fi."""
    with patch(
        "homeassistant.components.ubus.coordinator.UbusClient", autospec=True
    ) as mock_client:
        mock_client.return_value.get_presence.return_value = wifi_presence(
            {MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"}
        )
        yield mock_client


@pytest.fixture
def mock_ap_entry() -> MockConfigEntry:
    """Return a config entry for an access point which knows no hostnames."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={CONF_ZONE: "zone.work"},
        title="Work",
        subentries_data=[router_subentry(**{CONF_HOST: MOCK_AP_HOST})],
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
