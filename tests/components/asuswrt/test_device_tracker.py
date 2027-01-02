"""Tests for the AsusWrt device tracker."""

from datetime import timedelta
from unittest.mock import MagicMock

from aioasuswrt.asuswrt import Device as LegacyDevice
from asusrouter.modules.clients import (
    ARClient,
    ARClientsSource,
    ARClientsSourceUniversal,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import device_tracker
from homeassistant.components.asuswrt.const import CONF_TRACK_UNKNOWN, DOMAIN
from homeassistant.components.device_tracker import CONF_CONSIDER_HOME
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PROTOCOL, STATE_HOME, STATE_NOT_HOME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import (
    CONFIG_DATA_HTTP,
    CONFIG_DATA_TELNET,
    MOCK_MACS,
    ROUTER_MAC_ADDR,
    new_device,
)


@pytest.mark.usefixtures("connect_legacy")
async def test_unnamed_client_device_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unnamed client only names a new device by its MAC address."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_TELNET, unique_id=ROUTER_MAC_ADDR
    )
    config_entry.add_to_hass(hass)
    existing_mac = dr.format_mac(MOCK_MACS[2])
    new_mac = dr.format_mac(MOCK_MACS[3])
    # Offline clients restored from registry entries without a name
    entity_registry.async_get_or_create(
        device_tracker.DOMAIN,
        DOMAIN,
        existing_mac,
        config_entry=config_entry,
        original_name=existing_mac.replace(":", "_"),
    )
    entity_registry.async_get_or_create(
        device_tracker.DOMAIN, DOMAIN, new_mac, config_entry=config_entry
    )
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, existing_mac)},
        name="My phone",
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    existing_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, existing_mac), config_entry.entry_id
    )
    assert existing_device is not None
    assert existing_device.name == "My phone"
    new_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, new_mac), config_entry.entry_id
    )
    assert new_device is not None
    assert new_device.name == new_mac


@pytest.mark.usefixtures("connect_legacy")
async def test_connected_unnamed_client_device_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_devices_legacy: dict[str, LegacyDevice],
) -> None:
    """Test a connected unnamed client only names a new device by its MAC address."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_DATA_TELNET,
        options={CONF_TRACK_UNKNOWN: True},
        unique_id=ROUTER_MAC_ADDR,
    )
    config_entry.add_to_hass(hass)
    existing_mac = dr.format_mac(MOCK_MACS[2])
    new_mac = dr.format_mac(MOCK_MACS[3])
    for mac, ip in ((MOCK_MACS[2], "192.168.1.4"), (MOCK_MACS[3], "192.168.1.5")):
        mock_devices_legacy[mac] = new_device(
            CONFIG_DATA_TELNET[CONF_PROTOCOL], mac, ip, None
        )
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, existing_mac)},
        name="My phone",
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    existing_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, existing_mac), config_entry.entry_id
    )
    assert existing_device is not None
    assert existing_device.name == "My phone"
    new_device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, new_mac), config_entry.entry_id
    )
    assert new_device_entry is not None
    assert new_device_entry.name == new_mac
    # The tracker of an unnamed client keeps its legacy name
    entity_id = entity_registry.async_get_entity_id(
        device_tracker.DOMAIN, DOMAIN, new_mac
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.original_name == new_mac.replace(":", "_")


async def test_client_fetch_fails_http(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    connect_http_sens_fail,
) -> None:
    """Test a failing client fetch does not fail the setup."""
    connect_http_sens_fail([ARClientsSource])
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_HTTP, unique_id=ROUTER_MAC_ADDR
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert "Error connecting to ASUS router" in caplog.text


@pytest.mark.parametrize(
    ("data", "count", "tracker_state"),
    [
        pytest.param(None, "2", STATE_HOME, id="no_data"),
        pytest.param(
            {ARClientsSourceUniversal: {}}, "0", STATE_NOT_HOME, id="no_clients"
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_no_clients_http(
    hass: HomeAssistant,
    connect_http: MagicMock,
    freezer: FrozenDateTimeFactory,
    data: dict[ARClientsSource, dict] | None,
    count: str,
    tracker_state: str,
) -> None:
    """Test missing client data is not read as an empty client list."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_DATA_HTTP,
        options={CONF_CONSIDER_HOME: 0},
        unique_id=ROUTER_MAC_ADDR,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    connect_http.return_value.async_fetch_data.side_effect = None
    connect_http.return_value.async_fetch_data.return_value = data
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.myrouter_asuswrt_com_devices_connected")
    assert state.state == count
    assert hass.states.get("device_tracker.test").state == tracker_state


@pytest.mark.parametrize(
    ("initial_name", "router_name", "expected_name"),
    [
        pytest.param("android-dhcp-16", "Pixel-8", "Pixel-8", id="renamed"),
        pytest.param(MOCK_MACS[2], "Pixel-8", "Pixel-8", id="named_later"),
        pytest.param(
            "android-dhcp-16", MOCK_MACS[2], "android-dhcp-16", id="name_lost"
        ),
    ],
)
@pytest.mark.usefixtures("connect_http", "entity_registry_enabled_by_default")
async def test_client_name_follows_the_router(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_devices_http: dict[str, MagicMock],
    freezer: FrozenDateTimeFactory,
    initial_name: str,
    router_name: str,
    expected_name: str,
) -> None:
    """Test a client takes the name the router reports later, not its MAC address."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_HTTP, unique_id=ROUTER_MAC_ADDR
    )
    config_entry.add_to_hass(hass)
    mac = dr.format_mac(MOCK_MACS[2])
    protocol = CONFIG_DATA_HTTP[CONF_PROTOCOL]
    mock_devices_http[MOCK_MACS[2]] = new_device(
        protocol, MOCK_MACS[2], "192.168.1.4", initial_name
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(device_tracker.DOMAIN, DOMAIN, mac)
    assert entity_id is not None
    assert hass.states.get(entity_id).attributes["host_name"] == initial_name

    mock_devices_http[MOCK_MACS[2]] = new_device(
        protocol, MOCK_MACS[2], "192.168.1.4", router_name
    )
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).attributes["host_name"] == expected_name

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.original_name == expected_name
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, mac), config_entry.entry_id
    )
    assert device is not None
    assert device.name == expected_name


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(CONFIG_DATA_HTTP, id="http"),
        pytest.param(CONFIG_DATA_TELNET, id="legacy"),
    ],
)
@pytest.mark.usefixtures("connect_http", "connect_legacy")
async def test_client_via_router(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config: dict,
) -> None:
    """Test a client device links to the router as its via device."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=config, unique_id=ROUTER_MAC_ADDR
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    router_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, ROUTER_MAC_ADDR), config_entry.entry_id
    )
    assert router_device is not None
    client_device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(MOCK_MACS[0])),
        config_entry.entry_id,
    )
    assert client_device is not None
    assert client_device.via_device_id == router_device.id


@pytest.mark.usefixtures("connect_http")
async def test_update_of_another_router(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_devices_http: dict[str, ARClient],
) -> None:
    """Test an update of one router does not write the trackers of another."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_HTTP, unique_id=ROUTER_MAC_ADDR
    )
    entry.add_to_hass(hass)
    entity_id = entity_registry.async_get_or_create(
        device_tracker.DOMAIN,
        DOMAIN,
        dr.format_mac(MOCK_MACS[0]),
        config_entry=entry,
    ).entity_id
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id))
    last_reported = state.last_reported

    # Both routers use the same mock, but a client has only one tracker
    mock_devices_http.clear()
    other_entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_HTTP, unique_id="a1:b2:c3:d4:e5:f7"
    )
    other_entry.add_to_hass(hass)
    freezer.tick()
    assert await hass.config_entries.async_setup(other_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.last_reported == last_reported
