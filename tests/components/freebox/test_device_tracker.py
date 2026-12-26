"""Tests for the Freebox device trackers."""

from copy import deepcopy
from unittest.mock import Mock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.freebox import SCAN_INTERVAL
from homeassistant.components.freebox.const import DOMAIN
from homeassistant.components.freebox.router import STALE_HOST_DELAY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import Entity

from .common import add_mock_entry, setup_platform
from .const import DATA_LAN_GET_HOSTS_LIST

STALE_MAC = "aa:bb:cc:00:00:00"
LISTED_MAC = "8c:97:ea:00:00:00"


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


def _add_stale_devices(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, entry: MockConfigEntry
) -> tuple[str, str, str, str]:
    """Add devices left behind by a previous run.

    Return the ids of a forgotten host's device, another integration's device
    for the same host, a listed host's device and a home node's device.
    """
    other_entry = MockConfigEntry(domain="something_else")
    other_entry.add_to_hass(hass)
    stale = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, STALE_MAC)},
    )
    other = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, STALE_MAC)},
    )
    listed = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, LISTED_MAC)},
    )
    home_node = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, 999)}
    )
    return stale.id, other.id, listed.id, home_node.id


async def _wait_stale_host_delay(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Let the next update run once the missing hosts are stale."""
    freezer.tick(STALE_HOST_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("router")
async def test_stale_devices_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the devices of hosts the Freebox no longer lists are removed."""
    entry = add_mock_entry(hass)
    stale_id, other_id, listed_id, home_node_id = _add_stale_devices(
        hass, device_registry, entry
    )

    await setup_platform(hass, DEVICE_TRACKER_DOMAIN, entry)

    # A host missing for a short while may still be reconnecting
    assert device_registry.async_get(stale_id) is not None

    await _wait_stale_host_delay(hass, freezer)

    assert device_registry.async_get(stale_id) is None
    assert device_registry.async_get(other_id) is not None
    assert device_registry.async_get(listed_id) is not None
    assert device_registry.async_get(home_node_id) is not None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "68:A3:78:00:00:00"), entry.entry_id
        )
        is not None
    )


@pytest.mark.parametrize(
    "hosts",
    [pytest.param([], id="empty"), pytest.param(None, id="none")],
)
async def test_stale_devices_kept_without_hosts(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    device_registry: dr.DeviceRegistry,
    hosts: list | None,
) -> None:
    """Test no device is removed when the Freebox lists no host at all."""
    router().lan.get_hosts_list.side_effect = None
    router().lan.get_hosts_list.return_value = hosts
    entry = add_mock_entry(hass)
    stale_id, *_ = _add_stale_devices(hass, device_registry, entry)

    await setup_platform(hass, DEVICE_TRACKER_DOMAIN, entry)
    await _wait_stale_host_delay(hass, freezer)

    assert device_registry.async_get(stale_id) is not None


@pytest.mark.parametrize(
    ("guest_host_count", "stale_removed"),
    [
        pytest.param(1, False, id="guest_hosts_missing"),
        pytest.param(0, True, id="no_guest"),
    ],
)
async def test_stale_devices_with_empty_interface(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    device_registry: dr.DeviceRegistry,
    guest_host_count: int,
    stale_removed: bool,
) -> None:
    """Test devices are only removed when every interface lists its hosts."""
    router().lan.get_interfaces.return_value = [
        {"name": "pub", "host_count": 4},
        {"name": "wifiguest", "host_count": guest_host_count},
    ]
    router().lan.get_hosts_list.side_effect = lambda interface: (
        DATA_LAN_GET_HOSTS_LIST if interface == "pub" else None
    )
    entry = add_mock_entry(hass)
    stale_id, *_ = _add_stale_devices(hass, device_registry, entry)

    await setup_platform(hass, DEVICE_TRACKER_DOMAIN, entry)
    await _wait_stale_host_delay(hass, freezer)

    assert (device_registry.async_get(stale_id) is None) is stale_removed


async def test_stale_host_seen_in_partial_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a host seen again in a partial host list is no longer missing."""
    entry = add_mock_entry(hass)
    stale_id, *_ = _add_stale_devices(hass, device_registry, entry)
    await setup_platform(hass, DEVICE_TRACKER_DOMAIN, entry)
    seen = {"l2ident": {"id": STALE_MAC.upper()}, "primary_name": "Seen"}

    # Back in a partial list: the guest network counts hosts it does not list
    router().lan.get_interfaces.return_value = [
        {"name": "pub", "host_count": 4},
        {"name": "wifiguest", "host_count": 1},
    ]
    router().lan.get_hosts_list.side_effect = lambda interface: (
        [*DATA_LAN_GET_HOSTS_LIST, seen] if interface == "pub" else None
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Missing again from a complete list, an hour after it first went missing
    router().lan.get_interfaces.return_value = [{"name": "pub", "host_count": 4}]
    router().lan.get_hosts_list.side_effect = lambda interface: DATA_LAN_GET_HOSTS_LIST
    await _wait_stale_host_delay(hass, freezer)

    assert device_registry.async_get(stale_id) is not None


@pytest.mark.usefixtures("router_bridge_mode")
async def test_stale_devices_kept_in_bridge_mode(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test no device is removed when the Freebox has no host list."""
    entry = add_mock_entry(hass)
    stale_id, *_ = _add_stale_devices(hass, device_registry, entry)

    await setup_platform(hass, DEVICE_TRACKER_DOMAIN, entry)
    await _wait_stale_host_delay(hass, freezer)

    assert device_registry.async_get(stale_id) is not None


async def test_forgotten_host_removed_and_added_again(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a host the Freebox forgets loses its tracker until it is back."""
    hosts = deepcopy(DATA_LAN_GET_HOSTS_LIST)
    router().lan.get_interfaces.return_value = [{"name": "pub", "host_count": 4}]
    router().lan.get_hosts_list.side_effect = lambda interface: hosts
    connection = (dr.CONNECTION_NETWORK_MAC, "dc:00:b0:00:00:00")

    with patch.object(
        Entity,
        "entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        entry = await setup_platform(hass, DEVICE_TRACKER_DOMAIN)

        device = device_registry.async_get_device_by_connection(
            connection, entry.entry_id
        )
        assert device is not None
        tracker = next(
            entity
            for entity in er.async_entries_for_device(entity_registry, device.id)
            if entity.domain == DEVICE_TRACKER_DOMAIN
        )
        assert hass.states.get(tracker.entity_id) is not None

        # A failing update does not make the host look forgotten
        router().lan.get_hosts_list.side_effect = TimeoutError
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert device_registry.async_get(device.id) is not None

        forgotten = next(
            host for host in hosts if host["l2ident"]["id"] == "DC:00:B0:00:00:00"
        )
        hosts.remove(forgotten)
        router().lan.get_hosts_list.side_effect = lambda interface: hosts
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        # Missing for a short while, as after a Freebox reboot
        assert device_registry.async_get(device.id) is not None
        assert hass.states.get(tracker.entity_id) is not None

        await _wait_stale_host_delay(hass, freezer)

        assert device_registry.async_get(device.id) is None
        # The other integration keeps its own device for the host
        assert device_registry.async_get_devices(connections={connection})
        assert entity_registry.async_get(tracker.entity_id) is None
        assert hass.states.get(tracker.entity_id) is None
        assert "Traceback" not in caplog.text

        hosts.append(forgotten)
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(connection, entry.entry_id)
    assert device is not None
    tracker = next(
        entity
        for entity in er.async_entries_for_device(entity_registry, device.id)
        if entity.domain == DEVICE_TRACKER_DOMAIN
    )
    assert hass.states.get(tracker.entity_id) is not None
