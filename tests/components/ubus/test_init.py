"""Tests for the OpenWrt (ubus) integration setup."""

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

from aioubus import (
    HostapdClients,
    UbusAuthenticationError,
    UbusConnectionError,
    UbusError,
    UbusNotFoundError,
    UbusPermissionError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.ubus.const import DOMAIN
from homeassistant.components.ubus.coordinator import UPDATE_INTERVAL
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_SSL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    MAC_GUEST,
    MAC_LAPTOP,
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    authorized_on_all_interfaces,
)


@pytest.mark.parametrize(
    ("method", "behavior"),
    [
        pytest.param(
            "list_hostapd_interfaces",
            {"side_effect": UbusConnectionError("boom")},
            id="unreachable",
        ),
        pytest.param("list_hostapd_interfaces", {"return_value": ()}, id="no_hostapd"),
        pytest.param(
            "get_hostapd_clients",
            {"side_effect": UbusAuthenticationError("login rejected")},
            id="invalid_auth",
        ),
        pytest.param(
            "get_hostapd_clients",
            {"side_effect": UbusPermissionError("access denied")},
            id="access_denied",
        ),
    ],
)
async def test_setup_retry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    method: str,
    behavior: dict[str, Any],
) -> None:
    """Test the config entry retries setup when the router can't be read."""
    getattr(mock_ubus_client.return_value, method).configure_mock(**behavior)

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("host", "expected_host", "expected_port"),
    [
        pytest.param("192.168.1.1", "192.168.1.1", None, id="ipv4"),
        pytest.param("router.lan", "router.lan", None, id="hostname"),
        pytest.param("192.168.1.1:8080", "192.168.1.1", 8080, id="ipv4_port"),
        pytest.param("fd00::1", "fd00::1", None, id="ipv6"),
        pytest.param("[fd00::1]", "fd00::1", None, id="ipv6_brackets"),
        pytest.param("[fd00::1]:8080", "fd00::1", 8080, id="ipv6_port"),
    ],
)
async def test_host_formats(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    host: str,
    expected_host: str,
    expected_port: int | None,
) -> None:
    """Test stored hosts with a port or bracketed IPv6 address still connect."""
    entry = MockConfigEntry(domain=DOMAIN, data={**MOCK_CONFIG, CONF_HOST: host})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert mock_ubus_client.call_args.args[0] == expected_host
    assert mock_ubus_client.call_args.kwargs["port"] == expected_port


@pytest.mark.parametrize(
    ("ssl", "verify_ssl", "expected_scheme", "expected_verify_ssl"),
    [
        pytest.param(False, True, "http", True, id="http"),
        pytest.param(False, False, "http", False, id="http_unverified"),
        pytest.param(True, False, "https", False, id="https"),
        pytest.param(True, True, "https", True, id="https_verified"),
    ],
)
async def test_ubus_client_construction(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    ssl: bool,
    verify_ssl: bool,
    expected_scheme: str,
    expected_verify_ssl: bool,
) -> None:
    """Test the ubus client uses the configured scheme and verification."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**MOCK_CONFIG, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl},
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ubus_client.assert_called_once()
    assert mock_ubus_client.call_args.args == (MOCK_HOST, "root", "password")
    assert mock_ubus_client.call_args.kwargs["scheme"] == expected_scheme
    assert mock_ubus_client.call_args.kwargs["verify_ssl"] is expected_verify_ssl


async def test_ubus_client_defaults_without_ssl_options(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry without the SSL options uses HTTP with verification."""
    data = {**MOCK_CONFIG}
    del data[CONF_SSL]
    del data[CONF_VERIFY_SSL]
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, data=data)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_ubus_client.call_args.kwargs["scheme"] == "http"
    assert mock_ubus_client.call_args.kwargs["verify_ssl"] is True


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(UbusNotFoundError("no lease file"), id="no_lease_file"),
        pytest.param(UbusPermissionError("access denied"), id="access_denied"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_leases_unavailable(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    error: UbusError,
) -> None:
    """Test clients are tracked without hostnames until the leases can be read."""
    client = mock_ubus_client.return_value
    leases = client.get_dnsmasq_leases.return_value
    client.get_dnsmasq_leases.side_effect = error

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "home"
    assert "host_name" not in state.attributes

    client.get_dnsmasq_leases.side_effect = None
    client.get_dnsmasq_leases.return_value = leases
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["host_name"] == "my-phone"


async def test_clients_merged_across_interfaces(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a client authorized on any interface is tracked."""
    client = mock_ubus_client.return_value
    client.list_hostapd_interfaces.return_value = ("phy0-ap0", "phy1-ap0")
    client.get_hostapd_clients.side_effect = [
        HostapdClients.from_json(
            "phy0-ap0",
            {
                "clients": {
                    MAC_PHONE: {"authorized": True},
                    MAC_GUEST: {"authorized": True},
                }
            },
        ),
        HostapdClients.from_json(
            "phy1-ap0",
            {
                "clients": {
                    MAC_LAPTOP: {"authorized": True},
                    MAC_GUEST: {"authorized": False},
                }
            },
        ),
    ]

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {e.unique_id for e in entries} == {MAC_PHONE, MAC_LAPTOP, MAC_GUEST}


async def test_router_metadata_is_cached(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test interfaces and hostnames are read once, clients on every update."""
    client = mock_ubus_client.return_value
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.list_hostapd_interfaces.call_count == 1
    assert client.get_dnsmasq_leases.call_count == 1
    assert client.get_hostapd_clients.call_count == 4


async def test_unload_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the config entry unloads cleanly."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "enabled", [pytest.param(False, id="disabled"), pytest.param(True, id="enabled")]
)
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    """Test only a client which is not connected can be removed."""
    monkeypatch.setattr(
        UbusScannerEntity, "_attr_entity_registry_enabled_default", enabled
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    connection = (dr.CONNECTION_NETWORK_MAC, MAC_PHONE)
    device_entry = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device_entry is not None

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    clients = mock_ubus_client.return_value.get_hostapd_clients
    connected = clients.side_effect
    clients.side_effect = authorized_on_all_interfaces(MAC_LAPTOP)
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)
    assert not entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)

    # A removed client is tracked again when it reconnects.
    clients.side_effect = connected
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    entity_id = entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)
    assert entity_id is not None
    assert (hass.states.get(entity_id) is not None) is enabled


async def test_remove_device_connected_to_other_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_ap_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_ap_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a client another entry sees connected cannot be removed."""
    for entry in (mock_config_entry, mock_ap_entry):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert device_entry is not None

    mock_ubus_client.return_value.get_hostapd_clients.side_effect = (
        authorized_on_all_interfaces(MAC_LAPTOP)
    )
    mock_ap_client.get_hostapd_clients.side_effect = authorized_on_all_interfaces(
        MAC_PHONE
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    mock_ap_client.get_hostapd_clients.side_effect = authorized_on_all_interfaces()
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)

    # The entry which sees the client next tracks it again.
    mock_ap_client.get_hostapd_clients.side_effect = authorized_on_all_interfaces(
        MAC_PHONE
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_ap_entry.entry_id
    )


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test removing an unexpected child device is rejected."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    parent_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "parent")},
    )
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "child")},
        parent_device_id=parent_device.id,
    )
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(child_device.id)

    assert not response["success"]
    assert device_registry.async_get(child_device.id)


async def test_remove_device_of_unloaded_entry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a client device can be removed while the entry is not loaded."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, MAC_PHONE), mock_config_entry.entry_id
    )
    assert device_entry is not None
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(device_entry.id)

    assert response["success"]
    assert not device_registry.async_get(device_entry.id)
