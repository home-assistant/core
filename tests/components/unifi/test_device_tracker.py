"""The tests for the UniFi Network device tracker platform."""

from collections.abc import Callable
from datetime import timedelta
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

from aiounifi import AiounifiException
from aiounifi.interfaces.clients_all import ClientsAll
from aiounifi.models.event import EventKey
from aiounifi.models.message import MessageKey
from freezegun.api import FrozenDateTimeFactory, freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.device_tracker import DOMAIN as TRACKER_DOMAIN
from homeassistant.components.unifi.const import (
    CONF_BLOCK_CLIENT,
    CONF_CLIENT_SOURCE,
    CONF_IGNORE_LOCAL_MAC,
    CONF_IGNORE_WIRED_BUG,
    CONF_SSID_FILTER,
    CONF_TRACK_CLIENTS,
    CONF_TRACK_DEVICES,
    CONF_TRACK_WIRED_CLIENTS,
    DEFAULT_DETECTION_TIME,
    DOMAIN,
)
from homeassistant.components.unifi.coordinator import WEBSOCKET_FALLBACK_INTERVAL
from homeassistant.const import STATE_HOME, STATE_NOT_HOME, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import (
    ConfigEntryFactoryType,
    WebsocketMessageMock,
    WebsocketStateManager,
)

WIRED_CLIENT_1 = {
    "hostname": "wd_client_1",
    "is_wired": True,
    "last_seen": 1562600145,
    "mac": "00:00:00:00:00:02",
}

WIRELESS_CLIENT_1 = {
    "ap_mac": "00:00:00:00:02:01",
    "essid": "ssid",
    "hostname": "ws_client_1",
    "ip": "10.0.0.1",
    "is_wired": False,
    "last_seen": 1562600145,
    "mac": "00:00:00:00:00:01",
}

WIRED_BUG_CLIENT = {
    "essid": "ssid",
    "hostname": "wd_bug_client",
    "ip": "10.0.0.3",
    "is_wired": True,
    "last_seen": 1562600145,
    "mac": "00:00:00:00:00:03",
}

UNSEEN_CLIENT = {
    "essid": "ssid",
    "hostname": "unseen_client",
    "ip": "10.0.0.4",
    "is_wired": True,
    "last_seen": None,
    "mac": "00:00:00:00:00:04",
}

LOCAL_MAC_CLIENT = {
    "essid": "ssid",
    "hostname": "local_mac_client",
    "ip": "10.0.0.5",
    "is_wired": False,
    "last_seen": 1562600145,
    "mac": "02:00:00:00:00:01",  # U/L bit set in first octet -> locally administered
}

# Wired locally-administered MAC (e.g. a Docker container) - not a randomized Wi-Fi MAC
WIRED_LOCAL_MAC_CLIENT = {
    "hostname": "wired_local_mac_client",
    "ip": "10.0.0.6",
    "is_wired": True,
    "last_seen": 1562600145,
    "mac": "02:00:00:00:00:02",
}

SWITCH_1 = {
    "board_rev": 3,
    "device_id": "mock-id-1",
    "has_fan": True,
    "fan_level": 0,
    "ip": "10.0.1.1",
    "last_seen": 1562600145,
    "mac": "00:00:00:00:01:01",
    "model": "US16P150",
    "name": "Switch 1",
    "next_interval": 20,
    "overheating": True,
    "state": 1,
    "type": "usw",
    "upgradable": True,
    "version": "4.0.42.10433",
}


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT_1, WIRELESS_CLIENT_1]])
@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
@pytest.mark.parametrize(
    "site_payload",
    [[{"desc": "Site name", "name": "site_id", "role": "not admin", "_id": "1"}]],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entity_and_device_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
    snapshot: SnapshotAssertion,
) -> None:
    """Validate entity and device data with and without admin rights."""
    with patch("homeassistant.components.unifi.PLATFORMS", [Platform.DEVICE_TRACKER]):
        config_entry = await config_entry_factory()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("client_payload", "expected_name", "expected_manufacturer"),
    [
        pytest.param(
            [WIRELESS_CLIENT_1 | {"name": "Phone", "oui": "Apple"}],
            "Phone",
            "Apple",
            id="name",
        ),
        pytest.param([WIRELESS_CLIENT_1], "ws_client_1", "", id="hostname"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_tracker_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
    expected_name: str,
    expected_manufacturer: str,
) -> None:
    """Verify the client tracker describes its device like the client sensors."""
    with patch("homeassistant.components.unifi.PLATFORMS", [Platform.DEVICE_TRACKER]):
        config_entry = await config_entry_factory()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, WIRELESS_CLIENT_1["mac"]), config_entry.entry_id
    )
    assert device is not None
    assert device.name == expected_name
    assert device.manufacturer == expected_manufacturer
    (entity,) = er.async_entries_for_device(entity_registry, device.id)
    assert entity.original_name is None
    assert hass.states.get(entity.entity_id).name == expected_name


@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT_1]])
@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
async def test_enabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Verify only UniFi devices, not clients, are tracked by default."""
    await config_entry_factory()

    client_entry = entity_registry.async_get("device_tracker.ws_client_1")
    assert client_entry is not None
    assert client_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    device_entry = entity_registry.async_get("device_tracker.switch_1")
    assert device_entry is not None
    assert device_entry.disabled_by is None
    assert hass.states.get("device_tracker.switch_1") is not None


@pytest.mark.parametrize(
    ("device_payload", "expected_entity_id", "expected_name"),
    [
        pytest.param([SWITCH_1], "device_tracker.switch_1", "Switch 1", id="name"),
        pytest.param(
            [{k: v for k, v in SWITCH_1.items() if k != "name"}],
            "device_tracker.us16p150",
            "US16P150",
            id="no_name",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_device_tracker_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
    expected_entity_id: str,
    expected_name: str,
) -> None:
    """Verify the device scanner is the main feature of the UniFi device.

    A UniFi device without a name is named by its model.
    """
    with patch("homeassistant.components.unifi.PLATFORMS", [Platform.DEVICE_TRACKER]):
        config_entry = await config_entry_factory()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, SWITCH_1["mac"]), config_entry.entry_id
    )
    assert device is not None
    assert device.name == expected_name
    assert device.manufacturer == "Ubiquiti Networks"
    assert device.model == "US16P150"
    (entity,) = er.async_entries_for_device(entity_registry, device.id)
    assert entity.entity_id == expected_entity_id
    assert hass.states.get(expected_entity_id).name == expected_name


@pytest.mark.parametrize(
    "client_payload", [[WIRELESS_CLIENT_1, WIRED_BUG_CLIENT, UNSEEN_CLIENT]]
)
@pytest.mark.parametrize("known_wireless_clients", [[WIRED_BUG_CLIENT["mac"]]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_state_update(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify tracking of wireless clients."""
    # A normal client with current timestamp should have STATE_HOME, this is wired bug
    client_payload[1] |= {"last_seen": dt_util.as_timestamp(dt_util.utcnow())}
    await config_entry_factory()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 3

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME
    assert (
        hass.states.get("device_tracker.ws_client_1").attributes["host_name"]
        == "ws_client_1"
    )

    # Wireless client with wired bug, if bug active on restart mark device away
    assert hass.states.get("device_tracker.wd_bug_client").state == STATE_NOT_HOME

    # A client that has never been seen should be marked away.
    assert hass.states.get("device_tracker.unseen_client").state == STATE_NOT_HOME

    # Updated timestamp marks client as home
    ws_client_1 = client_payload[0] | {
        "last_seen": dt_util.as_timestamp(dt_util.utcnow())
    }
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Change time to mark client as away
    new_time = dt_util.utcnow() + timedelta(seconds=DEFAULT_DETECTION_TIME)
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # Same timestamp doesn't explicitly mark client as away
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT_1]])
@pytest.mark.usefixtures(
    "disable_polling", "entity_registry_enabled_by_default", "config_entry_setup"
)
async def test_client_state_from_event_source(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify update state of client based on event source."""

    async def mock_event(client: dict[str, Any], event_key: EventKey) -> dict[str, Any]:
        """Create and send event based on client payload."""
        event = {
            "user": client["mac"],
            "ssid": client["essid"],
            "hostname": client["hostname"],
            "ap": client["ap_mac"],
            "duration": 467,
            "bytes": 459039,
            "key": event_key,
            "subsystem": "wlan",
            "site_id": "name",
            "time": 1587752927000,
            "datetime": "2020-04-24T18:28:47Z",
            "_id": "5ea32ff730c49e00f90dca1a",
        }
        mock_websocket_message(message=MessageKey.EVENT, data=event)
        await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 1
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # State change signalling works with events

    # Connected event
    await mock_event(client_payload[0], EventKey.WIRELESS_CLIENT_CONNECTED)
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    await mock_event(client_payload[0], EventKey.WIRELESS_CLIENT_DISCONNECTED)
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    await mock_event(client_payload[0], EventKey.WIRELESS_CLIENT_CONNECTED)
    freezer.tick(timedelta(seconds=2 * DEFAULT_DETECTION_TIME))
    await mock_event(client_payload[0], EventKey.WIRELESS_CLIENT_DISCONNECTED)
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # A gateway refresh must neither shorten nor restart the disconnect grace period.
    freezer.tick(timedelta(seconds=10))
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client_payload[0] | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 10 + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # To limit false positives in client tracker
    # data sources are prioritized when available
    # once real data is received events will be ignored.

    # New data
    ws_client_1 = client_payload[0] | {
        "last_seen": dt_util.as_timestamp(dt_util.utcnow())
    }
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Disconnection event will be ignored
    await mock_event(client_payload[0], EventKey.WIRELESS_CLIENT_DISCONNECTED)
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Change time to mark client as away
    freezer.tick(timedelta(seconds=(DEFAULT_DETECTION_TIME + 1)))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT_1.copy()]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_event_after_omitted_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
    mock_requests: Callable[[str, str], None],
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """An omitted client can still become home from a connection event."""
    client_payload.clear()
    aioclient_mock.clear_requests()
    mock_requests()
    async_fire_time_changed(
        hass, dt_util.utcnow() + WEBSOCKET_FALLBACK_INTERVAL + timedelta(seconds=1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_websocket_message(
        message=MessageKey.EVENT,
        data={
            "user": WIRELESS_CLIENT_1["mac"],
            "key": EventKey.WIRELESS_CLIENT_CONNECTED,
            "subsystem": "wlan",
            "site_id": "name",
            "time": 1587752927000,
            "datetime": "2020-04-24T18:28:47Z",
            "_id": "5ea32ff730c49e00f90dca1a",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_device_heartbeat_after_omitted_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
    device_payload: list[dict[str, Any]],
    mock_requests: Callable[[str, str], None],
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """An omitted device does not renew its heartbeat on a fallback poll."""
    await config_entry_factory()
    assert hass.states.get("device_tracker.switch_1").state == STATE_HOME

    device_payload.clear()
    aioclient_mock.clear_requests()
    mock_requests()
    for _ in range(3):
        freezer.tick(WEBSOCKET_FALLBACK_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("device_tracker.switch_1").state == STATE_NOT_HOME
    freezer.tick(WEBSOCKET_FALLBACK_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("device_tracker.switch_1").state == STATE_NOT_HOME

    mock_websocket_message(message=MessageKey.DEVICE, data=SWITCH_1)
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.switch_1").state == STATE_HOME


@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("state", "interval", "expected"),
    [
        # Start home, new signal but still home, heartbeat timer triggers away
        (1, 20, (STATE_HOME, STATE_HOME, STATE_NOT_HOME)),
        # Start away, new signal but still home, heartbeat time do not trigger
        (0, 40, (STATE_NOT_HOME, STATE_HOME, STATE_HOME)),
    ],
)
async def test_tracked_device_state_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    state: int,
    interval: int,
    expected: list[str],
) -> None:
    """Test the update_items function with some devices."""
    device_payload[0] = device_payload[0] | {"state": state}
    await config_entry_factory()
    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 1
    assert hass.states.get("device_tracker.switch_1").state == expected[0]

    # State change signalling work
    switch_1 = device_payload[0] | {"state": 1, "next_interval": interval}
    mock_websocket_message(message=MessageKey.DEVICE, data=[switch_1])
    await hass.async_block_till_done()

    # Too little time has passed
    assert hass.states.get("device_tracker.switch_1").state == expected[1]

    # Change of time can mark device not_home outside of expected reporting interval
    new_time = dt_util.utcnow() + timedelta(seconds=90)
    freezer.move_to(new_time)
    async_fire_time_changed(hass, new_time)
    await hass.async_block_till_done()

    # Heartbeat to update state is interval + 60 seconds
    assert hass.states.get("device_tracker.switch_1").state == expected[2]

    # Disabled device is unavailable
    switch_1["disabled"] = True
    mock_websocket_message(message=MessageKey.DEVICE, data=switch_1)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.switch_1").state == STATE_UNAVAILABLE


@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT_1, WIRED_CLIENT_1]])
@pytest.mark.usefixtures("config_entry_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_remove_clients(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
) -> None:
    """Test the remove_items function with some clients."""
    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 2
    assert hass.states.get("device_tracker.ws_client_1")
    assert hass.states.get("device_tracker.wd_client_1")

    # Remove client
    mock_websocket_message(message=MessageKey.CLIENT_REMOVED, data=client_payload[0])
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 1
    assert not hass.states.get("device_tracker.ws_client_1")
    assert hass.states.get("device_tracker.wd_client_1")


@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT_1]])
@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
@pytest.mark.usefixtures("config_entry_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hub_state_change(
    hass: HomeAssistant,
    mock_websocket_state: WebsocketStateManager,
) -> None:
    """Verify entities state reflect on hub connection becoming unavailable."""
    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 2
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME
    assert hass.states.get("device_tracker.switch_1").state == STATE_HOME

    # Controller unavailable
    await mock_websocket_state.disconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_UNAVAILABLE
    assert hass.states.get("device_tracker.switch_1").state == STATE_UNAVAILABLE

    # Controller available
    await mock_websocket_state.reconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME
    assert hass.states.get("device_tracker.switch_1").state == STATE_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_option_ssid_filter(
    hass: HomeAssistant,
    mock_websocket_message,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Test the SSID filter works.

    Client will travel from a supported SSID to an unsupported ssid.
    Client on SSID2 will be removed on change of options.
    """
    client_payload += [
        WIRELESS_CLIENT_1 | {"last_seen": dt_util.as_timestamp(dt_util.utcnow())},
        {
            "ap_mac": "00:00:00:00:02:01",
            "essid": "ssid2",
            "hostname": "client_on_ssid2",
            "is_wired": False,
            "last_seen": 1562600145,
            "mac": "00:00:00:00:00:02",
        },
    ]
    config_entry = await config_entry_factory()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 2
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME
    assert hass.states.get("device_tracker.client_on_ssid2").state == STATE_NOT_HOME

    # Setting SSID filter will remove clients outside of filter
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_SSID_FILTER: ["ssid"]}
    )
    await hass.async_block_till_done()

    # Not affected by SSID filter
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Removed due to SSID filter
    assert not hass.states.get("device_tracker.client_on_ssid2")

    # Roams to SSID outside of filter
    ws_client_1 = client_payload[0] | {"essid": "other_ssid"}
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)

    # Data update while SSID filter is in effect shouldn't create the client
    client_on_ssid2 = client_payload[1] | {
        "last_seen": dt_util.as_timestamp(dt_util.utcnow())
    }
    mock_websocket_message(message=MessageKey.CLIENT, data=client_on_ssid2)
    await hass.async_block_till_done()

    new_time = dt_util.utcnow() + timedelta(seconds=(DEFAULT_DETECTION_TIME + 1))
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    # SSID filter marks client as away
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # SSID still outside of filter
    assert not hass.states.get("device_tracker.client_on_ssid2")

    # Remove SSID filter
    hass.config_entries.async_update_entry(config_entry, options={CONF_SSID_FILTER: []})
    await hass.async_block_till_done()

    ws_client_1["last_seen"] += 1
    client_on_ssid2["last_seen"] += 1
    mock_websocket_message(
        message=MessageKey.CLIENT, data=[ws_client_1, client_on_ssid2]
    )
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME
    assert hass.states.get("device_tracker.client_on_ssid2").state == STATE_HOME

    # Time pass to mark client as away
    new_time += timedelta(seconds=(DEFAULT_DETECTION_TIME + 1))
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    client_on_ssid2["last_seen"] += 1
    mock_websocket_message(message=MessageKey.CLIENT, data=client_on_ssid2)
    await hass.async_block_till_done()

    # Client won't go away until after next update
    assert hass.states.get("device_tracker.client_on_ssid2").state == STATE_HOME

    # Trigger update to get client marked as away
    client_on_ssid2["last_seen"] += 1
    mock_websocket_message(message=MessageKey.CLIENT, data=client_on_ssid2)
    await hass.async_block_till_done()

    new_time += timedelta(seconds=DEFAULT_DETECTION_TIME)
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("device_tracker.client_on_ssid2").state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_wireless_client_go_wired_issue(
    hass: HomeAssistant,
    mock_websocket_message,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Test the solution to catch wireless device go wired UniFi issue.

    UniFi Network has a known issue that when a wireless device goes away
    it sometimes gets marked as wired.
    """
    client_payload.append(
        WIRELESS_CLIENT_1 | {"last_seen": dt_util.as_timestamp(dt_util.utcnow())}
    )
    await config_entry_factory()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 1

    # Client is wireless
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Trigger wired bug
    ws_client_1 = client_payload[0] | {
        "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
        "is_wired": True,
    }
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    # Wired bug fix keeps client marked as wireless
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Pass time
    new_time = dt_util.utcnow() + timedelta(seconds=DEFAULT_DETECTION_TIME)
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    # Marked as home according to the timer
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # Try to mark client as connected
    ws_client_1["last_seen"] += 1
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    # Make sure it don't go online again until wired bug disappears
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # Make client wireless
    ws_client_1["last_seen"] += 1
    ws_client_1["is_wired"] = False
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    # Client is no longer affected by wired bug and can be marked online
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_client_expires_from_last_seen_at_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Setup must not give an old sighting a fresh detection window."""
    client_payload.append(
        WIRELESS_CLIENT_1 | {"last_seen": dt_util.utcnow().timestamp()}
    )
    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 5))
    await config_entry_factory()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_future_client_sighting_expires_from_now(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Controller clock skew must not extend the detection window."""
    future = dt_util.utcnow() + timedelta(minutes=1)
    client = WIRELESS_CLIENT_1 | {"last_seen": future.timestamp()}
    client_payload.append(client)
    await config_entry_factory()

    refresh_delay = 30
    freezer.tick(timedelta(seconds=refresh_delay))
    # An older record between refreshes must not reset the original cap.
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"last_seen": (future - timedelta(minutes=2)).timestamp()},
    )
    await hass.async_block_till_done()
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - refresh_delay - 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # The same timestamp must not reconnect the client after the clock catches up.
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"last_seen": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_client_sighting_after_clock_correction(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Corrected sightings renew presence, but replaying the skewed one does not."""
    future = dt_util.utcnow() + timedelta(minutes=10)
    client = WIRELESS_CLIENT_1 | {"last_seen": future.timestamp()}
    client_payload.append(client)
    await config_entry_factory()

    freezer.tick(timedelta(minutes=4))
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"last_seen": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 240 + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(minutes=4))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    freezer.tick(timedelta(minutes=1))
    mock_websocket_message(message=MessageKey.CLIENT, data=client)
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_client_sustained_clock_skew(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Sustained skew must not prevent correction or revive an expired client."""
    future = dt_util.utcnow() + timedelta(hours=1)
    client = WIRELESS_CLIENT_1 | {"last_seen": future.timestamp()}
    client_payload.append(client)
    await config_entry_factory()

    for second in range(1, DEFAULT_DETECTION_TIME + 2):
        freezer.tick(timedelta(seconds=1))
        mock_websocket_message(
            message=MessageKey.CLIENT,
            data=client | {"last_seen": future.timestamp() + second},
        )
        await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 1))
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"last_seen": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.move_to(future + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    mock_websocket_message(message=MessageKey.CLIENT, data=client)
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
@pytest.mark.parametrize("offline_seconds", [301, 361])
async def test_client_expires_during_controller_outage(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_state: WebsocketStateManager,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
    offline_seconds: int,
) -> None:
    """Recovery must not restore presence after the capped deadline."""
    future = dt_util.utcnow() + timedelta(minutes=1)
    client_payload.append(WIRELESS_CLIENT_1 | {"last_seen": future.timestamp()})
    await config_entry_factory()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    await mock_websocket_state.disconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_UNAVAILABLE
    freezer.tick(timedelta(seconds=offline_seconds))
    await mock_websocket_state.reconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_client_without_access_point_after_outage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_websocket_state: WebsocketStateManager,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Recovery without an association must not leave an untimed home state."""
    client = WIRELESS_CLIENT_1 | {"last_seen": dt_util.utcnow().timestamp()}
    client_payload.append(client)
    await config_entry_factory()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    client_payload[0] = client | {"ap_mac": ""}
    mock_websocket_message(message=MessageKey.CLIENT, data=client_payload[0])
    await hass.async_block_till_done()
    await mock_websocket_state.disconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_UNAVAILABLE
    aioclient_mock.clear_requests()
    await mock_websocket_state.reconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_replayed_future_sighting_after_expiry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Replaying the first of two future sightings must not restore presence."""
    future = dt_util.utcnow() + timedelta(minutes=1)
    client = WIRELESS_CLIENT_1 | {"last_seen": future.timestamp()}
    client_payload.append(client)
    await config_entry_factory()

    freezer.tick(timedelta(seconds=10))
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"last_seen": (future + timedelta(seconds=10)).timestamp()},
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    mock_websocket_message(message=MessageKey.CLIENT, data=client)
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.fixture
async def reconnected_client(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> dict[str, Any]:
    """Reconnect a client after its future-dated sighting expires."""
    future = dt_util.utcnow() + timedelta(minutes=1)
    client = WIRELESS_CLIENT_1 | {"last_seen": future.timestamp()}
    client_payload.append(client)
    await config_entry_factory()

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    mock_websocket_message(
        message=MessageKey.EVENT,
        data={
            "user": client["mac"],
            "key": EventKey.WIRELESS_CLIENT_CONNECTED,
            "subsystem": "wlan",
            "site_id": "name",
            "time": 1587752927000,
            "datetime": "2020-04-24T18:28:47Z",
            "_id": "5ea32ff730c49e00f90dca1a",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    return client


@pytest.mark.usefixtures(
    "disable_polling", "entity_registry_enabled_by_default", "reconnected_client"
)
async def test_reconnected_client_survives_controller_outage(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    mock_websocket_state: WebsocketStateManager,
    client_payload: list[dict[str, Any]],
) -> None:
    """Keep the connection event when recovery returns no client record."""
    client_payload.clear()
    aioclient_mock.clear_requests()
    await mock_websocket_state.disconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_UNAVAILABLE
    await mock_websocket_state.reconnect()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 60 + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_reconnected_client_stale_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    reconnected_client: dict[str, Any],
) -> None:
    """A stale gateway refresh resumes expiry without extending presence."""
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=reconnected_client | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 60 + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_reconnected_client_new_sighting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    reconnected_client: dict[str, Any],
) -> None:
    """An out-of-order gateway refresh must not undo a newer sighting."""
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=reconnected_client | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=reconnected_client | {"last_seen": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=reconnected_client | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 60 + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("disable_polling", "entity_registry_enabled_by_default")
async def test_client_expires_from_last_seen_after_gateway_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """A gateway update must not restart the detection window."""
    client = WIRELESS_CLIENT_1 | {"last_seen": dt_util.utcnow().timestamp()}
    client_payload.append(client)
    await config_entry_factory()

    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME - 5))
    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client | {"_last_seen_by_ugw": dt_util.utcnow().timestamp()},
    )
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_wireless_client_without_access_point(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Test a wireless client that is not associated with an access point is away.

    UniFi Network can keep refreshing last_seen of a wireless client after it has
    left, while the client data has no access point or SSID.
    """
    client_payload.append(
        WIRELESS_CLIENT_1 | {"last_seen": dt_util.as_timestamp(dt_util.utcnow())}
    )
    await config_entry_factory()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Client leaves
    new_time = dt_util.utcnow() + timedelta(seconds=DEFAULT_DETECTION_TIME)
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # last_seen is refreshed, but the client is not on any access point
    ws_client_1 = {
        key: value
        for key, value in client_payload[0].items()
        if key not in ("ap_mac", "essid")
    }
    ws_client_1["last_seen"] += 1
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # Client connects to an access point again
    ws_client_1 |= {
        "ap_mac": WIRELESS_CLIENT_1["ap_mac"],
        "essid": WIRELESS_CLIENT_1["essid"],
        "last_seen": ws_client_1["last_seen"] + 1,
    }
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.parametrize("config_entry_options", [{CONF_IGNORE_WIRED_BUG: True}])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_option_ignore_wired_bug(
    hass: HomeAssistant,
    mock_websocket_message,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
) -> None:
    """Test option to ignore wired bug."""
    client_payload.append(
        WIRELESS_CLIENT_1 | {"last_seen": dt_util.as_timestamp(dt_util.utcnow())}
    )
    await config_entry_factory()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 1

    # Client is wireless
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Trigger wired bug
    ws_client_1 = client_payload[0]
    ws_client_1["is_wired"] = True
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    # Wired bug in effect
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Pass time
    new_time = dt_util.utcnow() + timedelta(seconds=DEFAULT_DETECTION_TIME)
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    # Timer marks client as away
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_NOT_HOME

    # Mark client as connected again
    ws_client_1["last_seen"] += 1
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    # Ignoring wired bug allows client to go home again even while affected
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME

    # Make client wireless
    ws_client_1["last_seen"] += 1
    ws_client_1["is_wired"] = False
    mock_websocket_message(message=MessageKey.CLIENT, data=ws_client_1)
    await hass.async_block_till_done()

    # Client is wireless and still connected
    assert hass.states.get("device_tracker.ws_client_1").state == STATE_HOME


@pytest.mark.parametrize("config_entry_options", [{CONF_TRACK_WIRED_CLIENTS: True}])
@pytest.mark.parametrize(
    "client_payload", [[WIRELESS_CLIENT_1, LOCAL_MAC_CLIENT, WIRED_LOCAL_MAC_CLIENT]]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_option_ignore_local_mac(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Test the option only ignores Wi-Fi clients with locally-administered MACs."""
    # Register device entries so the locally-administered MAC trackers are enabled by default
    for client in (LOCAL_MAC_CLIENT, WIRED_LOCAL_MAC_CLIENT):
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, client["mac"])},
        )
    await config_entry_factory()

    # Default: the universal, the Wi-Fi private-MAC and the wired private-MAC clients
    # are all tracked
    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 3
    assert hass.states.get("device_tracker.ws_client_1")
    assert hass.states.get("device_tracker.local_mac_client")
    assert hass.states.get("device_tracker.wired_local_mac_client")

    # Enable the option: only the Wi-Fi private-MAC client is dropped; the wired one stays
    hass.config_entries.async_update_entry(
        config_entry,
        options={CONF_TRACK_WIRED_CLIENTS: True, CONF_IGNORE_LOCAL_MAC: True},
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 2
    assert hass.states.get("device_tracker.ws_client_1")
    assert not hass.states.get("device_tracker.local_mac_client")
    assert hass.states.get("device_tracker.wired_local_mac_client")

    # The allowlist takes precedence over the ignore option
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            CONF_TRACK_WIRED_CLIENTS: True,
            CONF_IGNORE_LOCAL_MAC: True,
            CONF_CLIENT_SOURCE: [LOCAL_MAC_CLIENT["mac"]],
        },
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 3
    assert hass.states.get("device_tracker.local_mac_client")


@pytest.mark.parametrize(
    "config_entry_options", [{CONF_BLOCK_CLIENT: ["00:00:00:00:00:03"]}]
)
@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT_1]])
@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "hostname": "restored",
                "is_wired": True,
                "last_seen": 1562600145,
                "mac": "00:00:00:00:00:03",
            },
            {  # Not previously seen by integration, will not be restored
                "hostname": "not_restored",
                "is_wired": True,
                "last_seen": 1562600145,
                "mac": "00:00:00:00:00:04",
            },
        ]
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_restoring_client(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
    clients_all_payload: list[dict[str, Any]],
) -> None:
    """Verify clients are restored from clients_all if registered to entity registry."""
    entity_registry.async_get_or_create(
        TRACKER_DOMAIN,
        DOMAIN,
        f"site_id-{clients_all_payload[0]['mac']}",
        suggested_object_id=clients_all_payload[0]["hostname"],
        config_entry=config_entry,
    )
    entity_registry.async_get_or_create(  # Unique ID already follow format site_id-mac
        TRACKER_DOMAIN,
        DOMAIN,
        f"site_id-{client_payload[0]['mac']}",
        suggested_object_id=client_payload[0]["hostname"],
        config_entry=config_entry,
    )

    await config_entry_factory()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 2
    assert hass.states.get("device_tracker.wd_client_1")
    assert hass.states.get("device_tracker.restored")
    assert not hass.states.get("device_tracker.not_restored")


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT_1]])
@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "hostname": "recent",
                "is_wired": True,
                "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
                "mac": "00:00:00:00:00:05",
            },
            {
                "hostname": "stale",
                "is_wired": True,
                "last_seen": 1562600145,  # 2019, well beyond the retention window
                "mac": "00:00:00:00:00:06",
            },
        ]
    ],
)
async def test_pruning_stale_restored_clients(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    clients_all_payload: list[dict[str, Any]],
) -> None:
    """Restore recently seen inactive clients but prune stale and unlisted ones."""
    recent, stale = clients_all_payload
    # Client with a tracker that the controller no longer lists
    absent_mac = "00:00:00:00:00:07"

    entries: dict[str, er.RegistryEntry] = {}
    for mac, hostname in (
        (recent["mac"], "recent"),
        (stale["mac"], "stale"),
        (absent_mac, "absent"),
    ):
        entries[mac] = entity_registry.async_get_or_create(
            TRACKER_DOMAIN,
            DOMAIN,
            f"site_id-{mac}",
            suggested_object_id=hostname,
            config_entry=config_entry,
        )
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        )

    await config_entry_factory()

    # Recently seen client is restored with its tracker and device registry
    # entry intact
    assert hass.states.get("device_tracker.recent")
    assert entity_registry.async_get(entries[recent["mac"]].entity_id)
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, recent["mac"]), config_entry.entry_id
    )

    # Stale client is not restored
    assert not hass.states.get("device_tracker.stale")

    # Stale client and client absent from a loaded clients_all are pruned
    # together with their device registry entry
    for mac in (stale["mac"], absent_mac):
        assert entity_registry.async_get(entries[mac].entity_id) is None
        assert (
            device_registry.async_get_device_by_connection(
                (dr.CONNECTION_NETWORK_MAC, mac), config_entry.entry_id
            )
            is None
        )


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT_1]])
@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "hostname": "stale",
                "is_wired": True,
                "last_seen": 1562600145,
                "mac": "00:00:00:00:00:06",
            }
        ]
    ],
)
# Network devices are loaded, so only the clients_all guard can prevent pruning
@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
async def test_no_pruning_when_clients_all_fails(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Keep each client's entities and device registry entry when clients_all fails."""
    macs = ("00:00:00:00:00:06", "00:00:00:00:00:07")
    for mac in macs:
        entity_registry.async_get_or_create(
            TRACKER_DOMAIN,
            DOMAIN,
            f"site_id-{mac}",
            config_entry=config_entry,
        )
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        )
    # Device registry entry of a client without a tracker
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:08")},
    )

    with patch.object(ClientsAll, "update", side_effect=AiounifiException):
        await config_entry_factory()

    for mac in macs:
        assert entity_registry.async_get_entity_id(
            TRACKER_DOMAIN, DOMAIN, f"site_id-{mac}"
        )
    for mac in (*macs, "00:00:00:00:00:08"):
        assert device_registry.async_get_device_by_connection(
            (dr.CONNECTION_NETWORK_MAC, mac), config_entry.entry_id
        )


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT_1]])
@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "hostname": "listed",
                "is_wired": True,
                "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
                "mac": "00:00:00:00:00:05",
            }
        ]
    ],
)
@pytest.mark.parametrize(
    "config_entry_options", [{CONF_CLIENT_SOURCE: ["00:00:00:00:00:09"]}]
)
@pytest.mark.parametrize(
    ("device_payload", "unlisted_pruned"),
    [
        pytest.param([SWITCH_1], True, id="devices_loaded"),
        # A listed network device would look unlisted
        pytest.param([], False, id="devices_not_loaded"),
    ],
)
async def test_pruning_unlisted_device_registry_entries(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    unlisted_pruned: bool,
) -> None:
    """Prune device registry entries of unlisted network devices and clients."""
    entries: dict[str, dr.DeviceEntry] = {
        mac: device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        )
        for mac in (
            WIRED_CLIENT_1["mac"],  # Connected client
            "00:00:00:00:00:05",  # Listed in clients_all
            "00:00:00:00:00:07",  # Unlisted client, no entities
            "00:00:00:00:00:08",  # Unlisted client, only a disabled link speed sensor
            "00:00:00:00:00:09",  # Unlisted client, but selected by the user
            SWITCH_1["mac"],  # Network device
            "00:00:00:00:01:02",  # Network device removed from the controller
        )
    }
    link_speed = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        "wired_speed-00:00:00:00:00:08",
        config_entry=config_entry,
        device_id=entries["00:00:00:00:00:08"].id,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    removed_device_tracker = entity_registry.async_get_or_create(
        TRACKER_DOMAIN,
        DOMAIN,
        "00:00:00:00:01:02",
        config_entry=config_entry,
        device_id=entries["00:00:00:00:01:02"].id,
    )
    service = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "wlan_id")},
    )

    await config_entry_factory()

    for mac in ("00:00:00:00:00:07", "00:00:00:00:00:08", "00:00:00:00:01:02"):
        assert (device_registry.async_get(entries[mac].id) is None) is unlisted_pruned
    for entity in (link_speed, removed_device_tracker):
        assert (entity_registry.async_get(entity.entity_id) is None) is unlisted_pruned

    for mac in (
        WIRED_CLIENT_1["mac"],
        "00:00:00:00:00:05",
        "00:00:00:00:00:09",
        SWITCH_1["mac"],
    ):
        assert device_registry.async_get(entries[mac].id)
    assert device_registry.async_get(service.id)


@pytest.mark.parametrize(
    ("config_entry_options", "counts", "expected"),
    [
        (
            {CONF_TRACK_CLIENTS: True},
            (3, 1),
            ((True, True, True), (None, None, True)),
        ),
        (
            {CONF_TRACK_CLIENTS: True, CONF_SSID_FILTER: ["ssid"]},
            (3, 1),
            ((True, True, True), (None, None, True)),
        ),
        (
            {CONF_TRACK_CLIENTS: True, CONF_SSID_FILTER: ["ssid-2"]},
            (2, 1),
            ((None, True, True), (None, None, True)),
        ),
        (
            {CONF_TRACK_CLIENTS: False, CONF_CLIENT_SOURCE: ["00:00:00:00:00:01"]},
            (2, 1),
            ((True, None, True), (None, None, True)),
        ),
        (
            {CONF_TRACK_CLIENTS: False, CONF_CLIENT_SOURCE: ["00:00:00:00:00:02"]},
            (2, 1),
            ((None, True, True), (None, None, True)),
        ),
        (
            {CONF_TRACK_WIRED_CLIENTS: True},
            (3, 2),
            ((True, True, True), (True, None, True)),
        ),
        (
            {CONF_TRACK_DEVICES: True},
            (3, 2),
            ((True, True, True), (True, True, None)),
        ),
    ],
)
@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT_1, WIRED_CLIENT_1]])
@pytest.mark.parametrize("device_payload", [[SWITCH_1]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_entry_options_track(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    config_entry_options: MappingProxyType[str, Any],
    counts: tuple[int],
    expected: tuple[tuple[bool | None, ...], ...],
) -> None:
    """Test the different config entry options.

    Validates how many entities are created
    and that the specific ones exist as expected.
    """
    option = next(iter(config_entry_options))

    def assert_state(state: State | None, expected: bool | None):
        """Assert if state expected."""
        assert state is None if expected is None else state

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == counts[0]
    assert_state(hass.states.get("device_tracker.ws_client_1"), expected[0][0])
    assert_state(hass.states.get("device_tracker.wd_client_1"), expected[0][1])
    assert_state(hass.states.get("device_tracker.switch_1"), expected[0][2])

    # Keep only the primary option and turn it off, everything else uses default
    hass.config_entries.async_update_entry(config_entry_setup, options={option: False})
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == counts[1]
    assert_state(hass.states.get("device_tracker.ws_client_1"), expected[1][0])
    assert_state(hass.states.get("device_tracker.wd_client_1"), expected[1][1])
    assert_state(hass.states.get("device_tracker.switch_1"), expected[1][2])

    # Turn on the primary option, everything else uses default
    hass.config_entries.async_update_entry(config_entry_setup, options={option: True})
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(TRACKER_DOMAIN)) == 3
    assert_state(hass.states.get("device_tracker.ws_client_1"), True)
    assert_state(hass.states.get("device_tracker.wd_client_1"), True)
    assert_state(hass.states.get("device_tracker.switch_1"), True)
