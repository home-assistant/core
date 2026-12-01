"""Tests for the Freebox device trackers."""

from copy import deepcopy
from unittest.mock import Mock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.freebox import SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import Entity

from .common import setup_platform
from .const import DATA_LAN_GET_HOSTS_LIST


async def test_router_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
) -> None:
    """Test get_hosts_list invoqued multiple times if freebox into router mode."""
    await setup_platform(hass, DEVICE_TRACKER_DOMAIN)

    assert router().lan.get_hosts_list.call_count == 2

    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert router().lan.get_hosts_list.call_count == 4


async def test_bridge_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router_bridge_mode: Mock,
) -> None:
    """Test get_interfaces invoqued once if freebox into bridge mode."""
    await setup_platform(hass, DEVICE_TRACKER_DOMAIN)

    assert router_bridge_mode().lan.get_interfaces.call_count == 1

    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # If get_interfaces failed, not called again
    assert router_bridge_mode().lan.get_interfaces.call_count == 1


async def test_update_timeout(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    router: Mock,
) -> None:
    """Test a failing periodic update is logged once and recovers."""
    await setup_platform(hass, DEVICE_TRACKER_DOMAIN)

    router().lan.get_hosts_list.side_effect = TimeoutError
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert "Task exception was never retrieved" not in caplog.text
    assert caplog.text.count("Error updating the Freebox") == 1

    router().lan.get_hosts_list.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "Updating the Freebox works again" in caplog.text


@pytest.mark.usefixtures("router")
@pytest.mark.parametrize(
    ("mac", "expected_name"),
    [
        pytest.param("8c:97:ea:00:00:00", "Freebox Player POP", id="named"),
        pytest.param("de:00:b0:00:00:00", "Unknown device", id="unnamed"),
        pytest.param("68:a3:78:00:00:00", "Freebox Server (r2)", id="router"),
    ],
)
async def test_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mac: str,
    expected_name: str,
) -> None:
    """Test each tracked client gets a device with its MAC address and name."""
    entry = await setup_platform(hass, DEVICE_TRACKER_DOMAIN)

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, mac), entry.entry_id
    )
    assert device is not None
    assert device.name == expected_name


@pytest.mark.parametrize(
    ("connectivities", "expected_ip"),
    [
        pytest.param(
            [
                {
                    "af": "ipv4",
                    "addr": "192.168.1.10",
                    "active": False,
                    "last_time_reachable": 200,
                },
                {
                    "af": "ipv4",
                    "addr": "192.168.1.20",
                    "active": True,
                    "last_time_reachable": 100,
                },
            ],
            "192.168.1.20",
            id="active-ipv4-preferred",
        ),
        pytest.param(
            [
                {
                    "af": "ipv4",
                    "addr": "192.168.1.10",
                    "active": False,
                    "last_time_reachable": 100,
                },
                {
                    "af": "ipv4",
                    "addr": "192.168.1.20",
                    "active": False,
                    "last_time_reachable": 200,
                },
            ],
            "192.168.1.20",
            id="latest-inactive-ipv4",
        ),
        pytest.param([], None, id="no-connectivity"),
        pytest.param(
            [
                {
                    "af": "ipv6",
                    "addr": "fe80::1",
                    "active": True,
                    "last_time_reachable": 200,
                }
            ],
            None,
            id="ipv6-only",
        ),
    ],
)
async def test_device_tracker_ip_state(
    hass: HomeAssistant,
    router: Mock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    connectivities: list[dict],
    expected_ip: str | None,
) -> None:
    """Test the IP attribute exposed by the device tracker state."""
    hosts = deepcopy(DATA_LAN_GET_HOSTS_LIST)
    host = next(
        host for host in hosts if host["l2ident"]["id"].lower() == "8c:97:ea:00:00:00"
    )
    host["l3connectivities"] = connectivities
    router().lan.get_hosts_list.side_effect = lambda interface: (
        hosts if interface == "pub" else []
    )

    with patch.object(
        Entity,
        "entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        entry = await setup_platform(hass, DEVICE_TRACKER_DOMAIN)
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "8c:97:ea:00:00:00"), entry.entry_id
    )
    assert device is not None
    entities = er.async_entries_for_device(entity_registry, device.id)
    tracker = next(
        entity for entity in entities if entity.domain == DEVICE_TRACKER_DOMAIN
    )
    state = hass.states.get(tracker.entity_id)
    assert state is not None
    assert state.attributes.get("ip") == expected_ip


async def test_device_tracker_ip_updates_and_disconnects(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that polling updates the IP and retains it after disconnection."""
    hosts = deepcopy(DATA_LAN_GET_HOSTS_LIST)
    host = next(
        host for host in hosts if host["l2ident"]["id"].lower() == "8c:97:ea:00:00:00"
    )
    host["active"] = True
    host["l3connectivities"] = [
        {
            "af": "ipv4",
            "addr": "192.168.1.10",
            "active": True,
            "last_time_reachable": 100,
        }
    ]
    router().lan.get_hosts_list.side_effect = lambda interface: (
        hosts if interface == "pub" else []
    )

    with patch.object(
        Entity,
        "entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        entry = await setup_platform(hass, DEVICE_TRACKER_DOMAIN)
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "8c:97:ea:00:00:00"), entry.entry_id
    )
    assert device is not None
    tracker = next(
        entity
        for entity in er.async_entries_for_device(entity_registry, device.id)
        if entity.domain == DEVICE_TRACKER_DOMAIN
    )
    state = hass.states.get(tracker.entity_id)
    assert state is not None
    assert state.state == "home"
    assert state.attributes["ip"] == "192.168.1.10"

    host["l3connectivities"] = [
        {
            "af": "ipv4",
            "addr": "192.168.1.20",
            "active": True,
            "last_time_reachable": 200,
        }
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(tracker.entity_id)
    assert state is not None
    assert state.attributes["ip"] == "192.168.1.20"

    host["active"] = False
    host["l3connectivities"][0]["active"] = False
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(tracker.entity_id)
    assert state is not None
    assert state.state == "not_home"
    assert state.attributes["ip"] == "192.168.1.20"
