"""Tests for the Freebox sensors."""

from copy import deepcopy
from typing import Any
from unittest.mock import Mock, call

from freebox_api.exceptions import HttpRequestError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.freebox import SCAN_INTERVAL
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import setup_platform
from .const import (
    DATA_CONNECTION_GET_STATUS,
    DATA_HOME_GET_NODES,
    DATA_STORAGE_GET_DISKS,
    DATA_SWITCH_GET_PORT_STATS,
    DATA_SWITCH_GET_STATUS,
    DATA_WIFI_GET_BSS,
)

ETHERNET_1_RECEIVE_RATE = "sensor.freebox_server_r2_ethernet_1_receive_rate"
ETHERNET_1_TRANSMIT_RATE = "sensor.freebox_server_r2_ethernet_1_transmit_rate"
WIFI_2G_CLIENTS = "sensor.freebox_server_r2_freebox_test_2_4_ghz_clients"
WIFI_5G_CLIENTS = "sensor.freebox_server_r2_freebox_test_5_ghz_clients"


@pytest.mark.usefixtures("router", "entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all sensor entities."""
    entry = await setup_platform(hass, SENSOR_DOMAIN)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_network_speed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test missed call sensor."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.freebox_server_r2_download_speed").state == "198.9"
    assert hass.states.get("sensor.freebox_server_r2_upload_speed").state == "1440.0"

    # Simulate a changed speed
    data_connection_get_status_changed = deepcopy(DATA_CONNECTION_GET_STATUS)
    data_connection_get_status_changed["rate_down"] = 123400
    data_connection_get_status_changed["rate_up"] = 432100
    router().connection.get_status.return_value = data_connection_get_status_changed
    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()
    assert hass.states.get("sensor.freebox_server_r2_download_speed").state == "123.4"
    assert hass.states.get("sensor.freebox_server_r2_upload_speed").state == "432.1"


async def test_connection_down(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test IP sensors become unknown when the API stops returning them."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.freebox_server_r2_connection_state").state == "up"

    data_connection_down = deepcopy(DATA_CONNECTION_GET_STATUS)
    data_connection_down["state"] = "down"
    del data_connection_down["ipv4"]
    del data_connection_down["ipv6"]
    router().connection.get_status.return_value = data_connection_down
    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()

    assert hass.states.get("sensor.freebox_server_r2_connection_state").state == "down"
    assert (
        hass.states.get("sensor.freebox_server_r2_wan_ipv4_address").state
        == STATE_UNKNOWN
    )
    assert (
        hass.states.get("sensor.freebox_server_r2_wan_ipv6_address").state
        == STATE_UNKNOWN
    )


async def test_call(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test missed call sensor."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.freebox_server_r2_missed_calls").state == "3"

    # Simulate we marked calls as read
    data_call_get_calls_marked_as_read = []
    router().call.get_calls_log.return_value = data_call_get_calls_marked_as_read
    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()
    assert hass.states.get("sensor.freebox_server_r2_missed_calls").state == "0"


async def test_disk(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test disk sensor."""
    await setup_platform(hass, SENSOR_DOMAIN)

    # Initial state
    assert (
        router().storage.get_disks.return_value[2]["partitions"][0]["total_bytes"]
        == 1960000000000
    )

    assert (
        router().storage.get_disks.return_value[2]["partitions"][0]["free_bytes"]
        == 1730000000000
    )

    assert hass.states.get("sensor.disk_3000_freebox_free_space").state == "88.27"

    # Simulate a changed storage size
    data_storage_get_disks_changed = deepcopy(DATA_STORAGE_GET_DISKS)
    data_storage_get_disks_changed[2]["partitions"][0]["free_bytes"] = 880000000000
    router().storage.get_disks.return_value = data_storage_get_disks_changed
    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()
    assert hass.states.get("sensor.disk_3000_freebox_free_space").state == "44.9"


async def test_disk_partition_missing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a disk sensor becomes unavailable when its partition disappears."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.disk_3000_freebox_free_space").state == "88.27"

    # The Freebox renumbers the partition, e.g. after a firmware update
    data_storage_get_disks_changed = deepcopy(DATA_STORAGE_GET_DISKS)
    data_storage_get_disks_changed[2]["partitions"][0]["id"] = 3001
    router().storage.get_disks.return_value = data_storage_get_disks_changed
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.disk_3000_freebox_free_space").state
        == STATE_UNAVAILABLE
    )
    assert "Exception in async_on_demand_update" not in caplog.text

    # The partition comes back
    router().storage.get_disks.return_value = DATA_STORAGE_GET_DISKS
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.disk_3000_freebox_free_space").state == "88.27"


async def test_disk_removed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test a disk sensor becomes unavailable when its disk disappears."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.disk_3000_freebox_free_space").state == "88.27"

    # The disk is unplugged, or renumbered by the Freebox
    router().storage.get_disks.return_value = DATA_STORAGE_GET_DISKS[:2]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.disk_3000_freebox_free_space").state
        == STATE_UNAVAILABLE
    )


async def test_battery(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test battery sensor."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.telecommande_battery").state == "100"
    assert hass.states.get("sensor.ouverture_porte_battery").state == "100"
    assert hass.states.get("sensor.detecteur_battery").state == "100"

    # Simulate a changed battery
    data_home_get_nodes_changed = deepcopy(DATA_HOME_GET_NODES)
    data_home_get_nodes_changed[2]["show_endpoints"][3]["value"] = 25
    data_home_get_nodes_changed[3]["show_endpoints"][4]["value"] = 50
    data_home_get_nodes_changed[4]["show_endpoints"][5]["value"] = 75
    router().home.get_home_nodes.return_value = data_home_get_nodes_changed
    # Simulate an update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # To execute the save
    await hass.async_block_till_done()
    assert hass.states.get("sensor.telecommande_battery").state == "25"
    assert hass.states.get("sensor.ouverture_porte_battery").state == "50"
    assert hass.states.get("sensor.detecteur_battery").state == "75"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lan_port(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test LAN port traffic sensors."""
    await setup_platform(hass, SENSOR_DOMAIN)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ETHERNET_1_RECEIVE_RATE).state == "12.345"
    assert hass.states.get(ETHERNET_1_TRANSMIT_RATE).state == "67.89"

    # Simulate a changed rate
    data_switch_get_port_stats_changed = deepcopy(DATA_SWITCH_GET_PORT_STATS)
    data_switch_get_port_stats_changed["rx_bytes_rate"] = 1000
    router().switch.get_port_stats.return_value = data_switch_get_port_stats_changed
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ETHERNET_1_RECEIVE_RATE).state == "1.0"


async def test_lan_port_rate_disabled_by_default(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    router: Mock,
) -> None:
    """Test port stats are not fetched while the traffic sensors are disabled."""
    await setup_platform(hass, SENSOR_DOMAIN)

    assert entity_registry.async_get(ETHERNET_1_RECEIVE_RATE).disabled_by == (
        er.RegistryEntryDisabler.INTEGRATION
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    router().switch.get_port_stats.assert_not_called()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lan_port_without_name(hass: HomeAssistant, router: Mock) -> None:
    """Test LAN port sensors fall back to the port id without a name."""
    data_switch_get_status_no_name = deepcopy(DATA_SWITCH_GET_STATUS)
    del data_switch_get_status_no_name[0]["name"]
    router().switch.get_status.return_value = data_switch_get_status_no_name
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get("sensor.freebox_server_r2_port_1_receive_rate")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lan_port_stats_stop_after_removal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    router: Mock,
) -> None:
    """Test port stats stop once both traffic sensors of the port are removed."""
    await setup_platform(hass, SENSOR_DOMAIN)

    # The transmit rate sensor still needs the stats of the port
    entity_registry.async_remove(ETHERNET_1_RECEIVE_RATE)
    await hass.async_block_till_done()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert call(1) in router().switch.get_port_stats.call_args_list

    entity_registry.async_remove(ETHERNET_1_TRANSMIT_RATE)
    await hass.async_block_till_done()
    router().switch.get_port_stats.reset_mock()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert call(1) not in router().switch.get_port_stats.call_args_list


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_lan_port_stats_failure(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test a failed stats request only affects its own LAN port."""

    async def get_port_stats(port_id: int) -> dict[str, Any]:
        if port_id == 1:
            raise HttpRequestError("Request failed")
        return DATA_SWITCH_GET_PORT_STATS

    router().switch.get_port_stats.side_effect = get_port_stats
    await setup_platform(hass, SENSOR_DOMAIN)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ETHERNET_1_RECEIVE_RATE).state == STATE_UNAVAILABLE
    assert (
        hass.states.get("sensor.freebox_server_r2_ethernet_2_receive_rate").state
        == "12.345"
    )

    router().switch.get_port_stats.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ETHERNET_1_RECEIVE_RATE).state == "12.345"


async def test_wifi_clients(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    router: Mock,
) -> None:
    """Test the Wi-Fi clients sensors, also after a network is renamed."""
    entry = await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get(WIFI_2G_CLIENTS).state == "7"
    assert hass.states.get(WIFI_5G_CLIENTS).state == "3"
    # The Wi-Fi keys returned by the API are not kept
    assert "not-a-real-key" not in str(entry.runtime_data.wifi_networks)

    data_wifi_get_bss_changed = deepcopy(DATA_WIFI_GET_BSS)
    data_wifi_get_bss_changed[0]["config"]["ssid"] = "Renamed"
    data_wifi_get_bss_changed[0]["status"]["sta_count"] = 0
    router().wifi.get_bss.return_value = data_wifi_get_bss_changed
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(WIFI_2G_CLIENTS)
    assert state.state == "0"
    assert state.name == "Freebox Server (r2) Renamed 2.4 GHz clients"
    assert (
        entity_registry.async_get(WIFI_2G_CLIENTS).original_name
        == "Renamed 2.4 GHz clients"
    )
    assert hass.states.get(WIFI_5G_CLIENTS).name == (
        "Freebox Server (r2) Freebox-Test 5 GHz clients"
    )


@pytest.mark.parametrize(
    "first_result",
    [
        pytest.param(TimeoutError(), id="failed_request"),
        pytest.param(DATA_WIFI_GET_BSS[:1], id="network_created_later"),
    ],
)
async def test_wifi_clients_added_after_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    first_result: Exception | list[dict[str, Any]],
) -> None:
    """Test sensors are added for networks first seen after the setup."""
    router().wifi.get_bss.side_effect = [first_result, DATA_WIFI_GET_BSS]
    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get(WIFI_5G_CLIENTS) is None

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(WIFI_2G_CLIENTS).state == "7"
    assert hass.states.get(WIFI_5G_CLIENTS).state == "3"


@pytest.mark.parametrize(
    "get_bss_result",
    [
        pytest.param(HttpRequestError("Request failed"), id="request_error"),
        pytest.param(TimeoutError(), id="timeout"),
        pytest.param([None], id="empty_response"),
    ],
)
async def test_wifi_clients_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    router: Mock,
    get_bss_result: Exception | list[None],
) -> None:
    """Test Wi-Fi sensors become unavailable without affecting other sensors."""
    await setup_platform(hass, SENSOR_DOMAIN)

    router().wifi.get_bss.side_effect = get_bss_result
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(WIFI_2G_CLIENTS).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.freebox_server_r2_download_speed").state == "198.9"

    router().wifi.get_bss.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(WIFI_2G_CLIENTS).state == "7"


@pytest.mark.parametrize(
    ("band", "entity_id"),
    [
        pytest.param(
            None,
            "sensor.freebox_server_r2_freebox_test_clients",
            id="no_band",
        ),
        pytest.param(
            "new_band",
            "sensor.freebox_server_r2_freebox_test_new_band_clients",
            id="unknown_band",
        ),
    ],
)
async def test_wifi_clients_band(
    hass: HomeAssistant, router: Mock, band: str | None, entity_id: str
) -> None:
    """Test the sensor name when the band is missing or not known."""
    data_wifi_get_bss = deepcopy(DATA_WIFI_GET_BSS[:1])
    data_wifi_get_bss[0]["status"]["band"] = band
    router().wifi.get_bss.return_value = data_wifi_get_bss

    await setup_platform(hass, SENSOR_DOMAIN)

    assert hass.states.get(entity_id).state == "7"


async def test_wifi_clients_band_reported_later(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, router: Mock
) -> None:
    """Test the name gets the band once reported and then keeps it."""
    without_band = deepcopy(DATA_WIFI_GET_BSS[:1])
    del without_band[0]["status"]["band"]
    router().wifi.get_bss.side_effect = [
        without_band,
        DATA_WIFI_GET_BSS[:1],
        without_band,
    ]
    await setup_platform(hass, SENSOR_DOMAIN)

    entity_id = "sensor.freebox_server_r2_freebox_test_clients"
    assert hass.states.get(entity_id).name == (
        "Freebox Server (r2) Freebox-Test clients"
    )

    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert hass.states.get(entity_id).name == (
            "Freebox Server (r2) Freebox-Test 2.4 GHz clients"
        )
