"""Tests for the OpenWrt (ubus) integration setup."""

from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, call

from aioubus import (
    Capabilities,
    CapabilityReason,
    PresenceSource,
    UbusAuthenticationError,
    UbusConnectionError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.ubus.const import CONF_SCOPE, DOMAIN, Scope
from homeassistant.components.ubus.coordinator import UPDATE_INTERVAL
from homeassistant.components.ubus.device_tracker import UbusScannerEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_SSL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    MAC_LAPTOP,
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    capabilities,
    wifi_presence,
)


@pytest.mark.parametrize(
    ("behavior", "translation_key"),
    [
        pytest.param(
            {"side_effect": UbusConnectionError("boom")}, None, id="unreachable"
        ),
        pytest.param(
            {"side_effect": UbusAuthenticationError("login rejected")},
            None,
            id="invalid_auth",
        ),
        pytest.param(
            {"return_value": wifi_presence({}, CapabilityReason.NOT_APPLICABLE)},
            "no_access_points",
            id="no_access_points",
        ),
        pytest.param(
            {"return_value": wifi_presence({}, CapabilityReason.ACL_DENIED)},
            "wifi_acl_denied",
            id="acl_denied",
        ),
        pytest.param(
            {"return_value": wifi_presence({}, CapabilityReason.ERROR)},
            "wifi_error",
            id="error",
        ),
    ],
)
async def test_setup_retry(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    behavior: dict[str, Any],
    translation_key: str | None,
) -> None:
    """Test the config entry retries setup when the router can't be read."""
    mock_ubus_client.return_value.get_presence.configure_mock(**behavior)

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == translation_key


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
    entry = MockConfigEntry(
        domain=DOMAIN, data={**MOCK_CONFIG, CONF_HOST: host}, version=2, minor_version=2
    )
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
    ("scope", "sources"),
    [
        pytest.param(Scope.WIFI, {PresenceSource.WIFI}, id="wifi"),
        pytest.param(Scope.LAN, set(PresenceSource), id="lan"),
    ],
)
async def test_polled_sources(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    scope: Scope,
    sources: set[PresenceSource],
) -> None:
    """Test every update reads only the sources of the entry's scope."""
    get_presence = mock_ubus_client.return_value.get_presence
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**MOCK_CONFIG, CONF_SCOPE: scope}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert get_presence.call_args_list == [
        call(sources=sources),
        call(sources=sources),
    ]


@pytest.mark.parametrize(
    ("status", "state", "translation_key"),
    [
        pytest.param(
            capabilities(
                wifi=CapabilityReason.NOT_APPLICABLE,
                arp=CapabilityReason.NOT_INSTALLED,
            ),
            ConfigEntryState.LOADED,
            None,
            id="neighbor_only",
        ),
        pytest.param(
            capabilities(neighbor=CapabilityReason.ACL_DENIED),
            ConfigEntryState.SETUP_RETRY,
            "lan_acl_denied",
            id="neighbor_denied",
        ),
    ],
)
async def test_lan_scope_needs_neighbor_table(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    status: Capabilities,
    state: ConfigEntryState,
    translation_key: str | None,
) -> None:
    """Test the whole network is tracked if the neighbour table can be read."""
    get_presence = mock_ubus_client.return_value.get_presence
    get_presence.return_value = replace(get_presence.return_value, status=status)
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**MOCK_CONFIG, CONF_SCOPE: Scope.LAN}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state
    assert mock_config_entry.error_reason_translation_key == translation_key


@pytest.mark.usefixtures("mock_ubus_client")
@pytest.mark.parametrize(
    ("version", "old_data"),
    [
        pytest.param(1, {"dhcp_software": "odhcpd"}, id="dhcp_software"),
        pytest.param(2, {}, id="no_scope"),
    ],
)
async def test_migrate_entry(
    hass: HomeAssistant, version: int, old_data: dict[str, str]
) -> None:
    """Test an old entry loses the DHCP software and keeps tracking only Wi-Fi."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={k: v for k, v in MOCK_CONFIG.items() if k != CONF_SCOPE} | old_data,
        title=MOCK_HOST,
        version=version,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 2
    assert entry.minor_version == 2
    assert entry.data == MOCK_CONFIG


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

    get_presence = mock_ubus_client.return_value.get_presence
    connected = get_presence.return_value
    get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)
    assert not entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)

    # A removed client is tracked again when it reconnects.
    get_presence.return_value = connected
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

    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert not response["success"]
    assert device_registry.async_get(device_entry.id)

    mock_ap_client.get_presence.return_value = wifi_presence({})
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    assert not device_registry.async_get(device_entry.id)

    # The entry which sees the client next tracks it again.
    mock_ap_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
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


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_remove_device_of_away_client_after_reload(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the removed device of a client which is away doesn't come back."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    mock_ubus_client.return_value.get_presence.return_value = wifi_presence(
        {MAC_LAPTOP: "my-laptop"}
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    connection = (dr.CONNECTION_NETWORK_MAC, MAC_PHONE)
    device_entry = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device_entry is not None
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(device_entry.id)
    assert response["success"]
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert not entity_registry.async_get_entity_id("device_tracker", DOMAIN, MAC_PHONE)
