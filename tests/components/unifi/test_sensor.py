"""UniFi Network sensor platform tests."""

from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

from aiounifi import RequestError
from aiounifi.models.device import DeviceState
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

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SCAN_INTERVAL,
    SensorDeviceClass,
)
from homeassistant.components.unifi.const import (
    CONF_ALLOW_BANDWIDTH_SENSORS,
    CONF_ALLOW_UPTIME_SENSORS,
    CONF_CLIENT_SOURCE,
    CONF_DETECTION_TIME,
    CONF_IGNORE_LOCAL_MAC,
    CONF_SSID_FILTER,
    CONF_TRACK_CLIENTS,
    CONF_TRACK_DEVICES,
    CONF_TRACK_WIRED_CLIENTS,
    DEFAULT_DETECTION_TIME,
    DEVICE_STATES,
)
from homeassistant.components.unifi.coordinator import (
    FIREWALL_POLICY_POLL_INTERVAL,
    WEBSOCKET_FALLBACK_INTERVAL,
)
from homeassistant.components.unifi.sensor import TELEMETRY_UPDATE_INTERVAL
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler
from homeassistant.util import dt as dt_util

from .conftest import (
    ConfigEntryFactoryType,
    WebsocketMessageMock,
    WebsocketStateManager,
)

WIRED_CLIENT = {
    "hostname": "Wired client",
    "is_wired": True,
    "mac": "00:00:00:00:00:01",
    "oui": "Producer",
    "wired-rx_bytes-r": 1234000000,
    "wired-tx_bytes-r": 5678000000,
    "uptime": 1600094505,
    "wired_rate_mbps": 1000,
}
WIRELESS_CLIENT = {
    "is_wired": False,
    "mac": "00:00:00:00:00:02",
    "name": "Wireless client",
    "oui": "Producer",
    "rx_bytes-r": 2345000000.0,
    "tx_bytes-r": 6789000000.0,
    "uptime": 60,
}
# Wi-Fi client with a private (locally-administered) MAC (U/L bit set in first octet)
WIRELESS_LOCAL_MAC_CLIENT = {
    "is_wired": False,
    "mac": "02:00:00:00:00:03",
    "name": "Wireless local mac client",
    "oui": "Producer",
    "rx_bytes-r": 2345000000.0,
    "tx_bytes-r": 6789000000.0,
    "uptime": 60,
}
# Wired client with a locally-administered MAC (e.g. a Docker container) - not filtered
WIRED_LOCAL_MAC_CLIENT = {
    "hostname": "Wired local mac client",
    "is_wired": True,
    "mac": "02:00:00:00:00:04",
    "oui": "Producer",
    "wired-rx_bytes-r": 1234000000,
    "wired-tx_bytes-r": 5678000000,
    "uptime": 1600094505,
    "wired_rate_mbps": 1000,
}

DEVICE_1 = {
    "board_rev": 2,
    "device_id": "mock-id",
    "ip": "10.0.1.1",
    "mac": "10:00:00:00:01:01",
    "last_seen": 1562600145,
    "model": "US16P150",
    "name": "mock-name",
    "port_overrides": [],
    "port_table": [
        {
            "media": "GE",
            "name": "Port 1",
            "port_idx": 1,
            "poe_class": "Class 4",
            "poe_enable": True,
            "poe_mode": "auto",
            "poe_power": "2.56",
            "poe_voltage": "53.40",
            "portconf_id": "1a1",
            "port_poe": True,
            "up": True,
        },
        {
            "media": "GE",
            "name": "Port 2",
            "port_idx": 2,
            "poe_class": "Class 4",
            "poe_enable": True,
            "poe_mode": "auto",
            "poe_power": "2.56",
            "poe_voltage": "53.40",
            "portconf_id": "1a2",
            "port_poe": True,
            "up": True,
        },
        {
            "media": "GE",
            "name": "Port 3",
            "port_idx": 3,
            "poe_class": "Unknown",
            "poe_enable": False,
            "poe_mode": "off",
            "poe_power": "0.00",
            "poe_voltage": "0.00",
            "portconf_id": "1a3",
            "port_poe": False,
            "up": True,
        },
        {
            "media": "GE",
            "name": "Port 4",
            "port_idx": 4,
            "poe_class": "Unknown",
            "poe_enable": False,
            "poe_mode": "auto",
            "poe_power": "0.00",
            "poe_voltage": "0.00",
            "portconf_id": "1a4",
            "port_poe": True,
            "up": True,
        },
    ],
    "state": 1,
    "type": "usw",
    "version": "4.0.42.10433",
}

WLAN = {
    "_id": "012345678910111213141516",
    "bc_filter_enabled": False,
    "bc_filter_list": [],
    "dtim_mode": "default",
    "dtim_na": 1,
    "dtim_ng": 1,
    "enabled": True,
    "group_rekey": 3600,
    "mac_filter_enabled": False,
    "mac_filter_list": [],
    "mac_filter_policy": "allow",
    "minrate_na_advertising_rates": False,
    "minrate_na_beacon_rate_kbps": 6000,
    "minrate_na_data_rate_kbps": 6000,
    "minrate_na_enabled": False,
    "minrate_na_mgmt_rate_kbps": 6000,
    "minrate_ng_advertising_rates": False,
    "minrate_ng_beacon_rate_kbps": 1000,
    "minrate_ng_data_rate_kbps": 1000,
    "minrate_ng_enabled": False,
    "minrate_ng_mgmt_rate_kbps": 1000,
    "name": "SSID 1",
    "no2ghz_oui": False,
    "schedule": [],
    "security": "wpapsk",
    "site_id": "5a32aa4ee4b0412345678910",
    "usergroup_id": "012345678910111213141518",
    "wep_idx": 1,
    "wlangroup_id": "012345678910111213141519",
    "wpa_enc": "ccmp",
    "wpa_mode": "wpa2",
    "x_iapp_key": "01234567891011121314151617181920",
    "x_passphrase": "password",
}

FIREWALL_POLICY = {
    "_id": "678ceb9fe3849d293243405c",
    "action": "BLOCK",
    "connection_state_type": "ALL",
    "connection_states": [],
    "create_allow_respond": False,
    "description": "",
    "destination": {
        "match_opposite_ports": False,
        "matching_target": "ANY",
        "port_matching_type": "ANY",
        "zone_id": "678ccc26e3849d2932432e26",
    },
    "enabled": True,
    "icmp_typename": "ANY",
    "icmp_v6_typename": "ANY",
    "index": 10000,
    "ip_version": "BOTH",
    "logging": False,
    "match_ip_sec": False,
    "match_opposite_protocol": False,
    "name": "Block streaming",
    "predefined": False,
    "protocol": "all",
    "schedule": {
        "mode": "EVERY_DAY",
        "time_range_end": "08:00",
        "time_range_start": "21:00",
    },
    "source": {
        "match_opposite_ports": False,
        "matching_target": "ANY",
        "port_matching_type": "ANY",
        "zone_id": "678c63bc2d97692f08adcdfa",
    },
}

SCHEDULE_STATUS_ENTITY = "sensor.unifi_network_block_streaming_schedule_status"

PDU_DEVICE_1 = {
    "_id": "123456654321abcdef012345",
    "required_version": "5.28.0",
    "port_table": [],
    "license_state": "registered",
    "lcm_brightness_override": False,
    "type": "usw",
    "board_rev": 4,
    "hw_caps": 136,
    "reboot_duration": 70,
    "snmp_contact": "",
    "config_network": {"type": "dhcp", "bonding_enabled": False},
    "outlet_table": [
        {
            "index": 1,
            "relay_state": True,
            "cycle_enabled": False,
            "name": "USB Outlet 1",
            "outlet_caps": 1,
        },
        {
            "index": 2,
            "relay_state": True,
            "cycle_enabled": False,
            "name": "Outlet 2",
            "outlet_caps": 3,
            "outlet_voltage": "119.644",
            "outlet_current": "0.935",
            "outlet_power": "73.827",
            "outlet_power_factor": "0.659",
        },
    ],
    "model": "USPPDUP",
    "manufacturer_id": 4,
    "ip": "192.168.1.76",
    "fw2_caps": 0,
    "jumboframe_enabled": False,
    "version": "6.5.59.14777",
    "unsupported_reason": 0,
    "adoption_completed": True,
    "outlet_enabled": True,
    "stp_version": "rstp",
    "name": "Dummy USP-PDU-Pro",
    "fw_caps": 1732968229,
    "lcm_brightness": 80,
    "internet": True,
    "mgmt_network_id": "123456654321abcdef012347",
    "gateway_mac": "01:02:03:04:05:06",
    "stp_priority": "32768",
    "lcm_night_mode_begins": "22:00",
    "two_phase_adopt": False,
    "connected_at": 1690626493,
    "inform_ip": "192.168.1.1",
    "cfgversion": "ba8f30a5a17aad64",
    "mac": "01:02:03:04:05:ff",
    "provisioned_at": 1690989511,
    "inform_url": "http://192.168.1.1:8080/inform",
    "upgrade_duration": 100,
    "ethernet_table": [{"num_port": 1, "name": "eth0", "mac": "01:02:03:04:05:a1"}],
    "flowctrl_enabled": False,
    "unsupported": False,
    "ble_caps": 0,
    "sys_error_caps": 0,
    "dot1x_portctrl_enabled": False,
    "last_uplink": {},
    "disconnected_at": 1690626452,
    "architecture": "mips",
    "x_aes_gcm": True,
    "has_fan": False,
    "outlet_overrides": [
        {
            "cycle_enabled": False,
            "name": "USB Outlet 1",
            "relay_state": True,
            "index": 1,
        },
        {"cycle_enabled": False, "name": "Outlet 2", "relay_state": True, "index": 2},
    ],
    "model_incompatible": False,
    "satisfaction": 100,
    "model_in_eol": False,
    "anomalies": -1,
    "has_temperature": False,
    "switch_caps": {},
    "adopted_by_client": "web",
    "snmp_location": "",
    "model_in_lts": False,
    "kernel_version": "4.14.115",
    "serial": "abc123",
    "power_source_ctrl_enabled": False,
    "lcm_night_mode_ends": "08:00",
    "adopted": True,
    "hash_id": "abcdef123456",
    "device_id": "mock-pdu",
    "uplink": {},
    "state": 1,
    "start_disconnected_millis": 1690626383386,
    "credential_caps": 0,
    "default": False,
    "discovered_via": "l2",
    "adopt_ip": "10.0.10.4",
    "adopt_url": "http://192.168.1.1:8080/inform",
    "last_seen": 1691518814,
    "min_inform_interval_seconds": 10,
    "upgradable": False,
    "adoptable_when_upgraded": False,
    "rollupgrade": False,
    "known_cfgversion": "abcfde03929",
    "uptime": 1193042,
    "_uptime": 1193042,
    "locating": False,
    "start_connected_millis": 1690626493324,
    "prev_non_busy_state": 5,
    "next_interval": 47,
    "sys_stats": {},
    "system-stats": {"cpu": "1.4", "mem": "28.9", "uptime": "1193042"},
    "ssh_session_table": [],
    "lldp_table": [],
    "displayable_version": "6.5.59",
    "connection_network_id": "123456654321abcdef012349",
    "connection_network_name": "Default",
    "startup_timestamp": 1690325774,
    "is_access_point": False,
    "safe_for_autoupgrade": True,
    "overheating": False,
    "power_source": "0",
    "total_max_power": 0,
    "outlet_ac_power_budget": "1875.000",
    "outlet_ac_power_consumption": "201.683",
    "downlink_table": [],
    "uplink_depth": 1,
    "downlink_lldp_macs": [],
    "dhcp_server_table": [],
    "connect_request_ip": "10.0.10.4",
    "connect_request_port": "57951",
    "ipv4_lease_expiration_timestamp_seconds": 1691576686,
    "stat": {},
    "tx_bytes": 1426780,
    "rx_bytes": 1435064,
    "bytes": 2861844,
    "num_sta": 0,
    "user-num_sta": 0,
    "guest-num_sta": 0,
    "x_has_ssh_hostkey": True,
}

PDU_OUTLETS_UPDATE_DATA = [
    {
        "index": 1,
        "relay_state": True,
        "cycle_enabled": False,
        "name": "USB Outlet 1",
        "outlet_caps": 1,
    },
    {
        "index": 2,
        "relay_state": True,
        "cycle_enabled": False,
        "name": "Outlet 2",
        "outlet_caps": 3,
        "outlet_voltage": "119.644",
        "outlet_current": "0.935",
        "outlet_power": "123.45",
        "outlet_power_factor": "0.659",
    },
]

UPS_DEVICE_1 = deepcopy(PDU_DEVICE_1)
UPS_DEVICE_1.update(
    {
        "device_id": "mock-ups",
        "mac": "02:00:00:00:00:01",
        "model": "USPDA2B",
        "name": "Dummy UPS 2U Pro",
        "type": "usp",
        "outlet_table": [
            {
                "index": 1,
                "relay_state": True,
                "cycle_enabled": False,
                "name": "Outlet 1",
                "outlet_caps": 65539,
                "outlet_voltage": 121.7,
                "outlet_current": 0.35,
                "outlet_power": 42.5,
                "outlet_power_factor": 0.98,
            },
            {
                "index": 2,
                "relay_state": True,
                "cycle_enabled": False,
                "has_metering": True,
                "name": "Outlet 2",
                "outlet_voltage": 121.7,
                "outlet_current": 0.1,
                "outlet_power": 12.5,
                "outlet_power_factor": 0.95,
            },
        ],
        "outlet_overrides": [
            {
                "cycle_enabled": False,
                "name": "Outlet 1",
                "relay_state": True,
                "index": 1,
            }
        ],
        "vbms_table": {
            "battpool": {
                "batteryLevel": 100,
                "device_input_voltage": 121.9,
                "device_output_current": 0.35,
                "device_output_voltage": 121.7,
                "device_total_power_factor": 0.98,
                "device_total_power_output": 42.5,
                "timeToRemain": 30600,
            }
        },
    }
)

UPS_DEVICE_2 = deepcopy(UPS_DEVICE_1)
UPS_DEVICE_2.update(
    {
        "device_id": "mock-ups-2",
        "mac": "02:00:00:00:00:02",
        "model": "USWDA25",
        "name": "Dummy UPS 2U",
        "type": "usw",
        "outlet_table": [
            {
                "index": index,
                "relay_state": True,
                "cycle_enabled": False,
                "name": f"Outlet {index}",
                "outlet_caps": caps,
            }
            for index, caps in enumerate(
                (65549, 65549, 65549, 65549, 65541, 65541, 65541, 65541), start=1
            )
        ],
    }
)
UPS_DEVICE_2["vbms_table"]["battpool"].pop("device_input_voltage")
UPS_DEVICE_2["vbms_table"]["battpool"]["device_bypass_voltage"] = 121.7

UPS_BATTERY_POOL_SENSORS = {
    "batteryLevel": "battery_level",
    "timeToRemain": "battery_runtime",
    "device_total_power_output": "output_power",
    "device_output_current": "output_current",
    "device_output_voltage": "output_voltage",
    "device_input_voltage": "input_voltage",
    "device_bypass_voltage": "bypass_voltage",
    "device_total_power_factor": "output_power_factor",
}

UPS_BATTERY_POOL_FIELDS = [
    pytest.param([device], device_name, field, sensor, id=f"{device['model']}-{field}")
    for device, device_name in (
        (UPS_DEVICE_1, "dummy_ups_2u_pro"),
        (UPS_DEVICE_2, "dummy_ups_2u"),
    )
    for field, sensor in UPS_BATTERY_POOL_SENSORS.items()
    if field in device["vbms_table"]["battpool"]
]

SPEEDTEST_RESULT = {
    "latency": 3,
    "rundate": 1793934268,
    "runtime": 26,
    "status_download": 2,
    "status_ping": 2,
    "status_summary": 2,
    "status_upload": 2,
    "xput_download": 946.0,
    "xput_upload": 492.0,
}

SPEEDTEST_DEVICE = {
    "device_id": "mock-id",
    "mac": "00:00:00:00:01:01",
    "model": "UDMPROSE",
    "name": "Device",
    "state": 1,
    "type": "udm",
    "version": "4.0.42.10433",
    "speedtest-status": SPEEDTEST_RESULT,
}

SPEEDTEST_DEVICE_WITHOUT_STATUS = {
    key: value for key, value in SPEEDTEST_DEVICE.items() if key != "speedtest-status"
}

SPEEDTEST_DEVICE_NEW_RESULT = {
    **SPEEDTEST_DEVICE,
    "speedtest-status": {
        **SPEEDTEST_RESULT,
        "latency": 2,
        "rundate": 1793984149,
        "xput_download": 1014.0,
        "xput_upload": 531.0,
    },
}

# Reported by a UDM-SE while a speedtest runs.
SPEEDTEST_STARTED = {
    **SPEEDTEST_RESULT,
    "latency": 2,
    "rundate": 0,
    "runtime": 0,
    "status_download": 1,
    "status_summary": 1,
    "status_upload": 0,
    "xput_download": 0.0,
    "xput_upload": 0.0,
}
SPEEDTEST_PARTIAL = {
    **SPEEDTEST_STARTED,
    "status_download": 2,
    "status_upload": 1,
    "xput_download": 1014.0,
}


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_ALLOW_BANDWIDTH_SENSORS: True,
            CONF_ALLOW_UPTIME_SENSORS: True,
        }
    ],
)
@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT, WIRELESS_CLIENT]])
@pytest.mark.parametrize(
    "device_payload",
    [
        [
            DEVICE_1,
            PDU_DEVICE_1,
            {  # Temperature
                "board_rev": 3,
                "device_id": "mock-id",
                "general_temperature": 30,
                "has_fan": True,
                "has_temperature": True,
                "fan_level": 0,
                "ip": "10.0.1.1",
                "last_seen": 1562600145,
                "mac": "20:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "next_interval": 20,
                "overheating": True,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
            },
            {  # Latency monitors
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "speedtest-status": SPEEDTEST_RESULT,
                "uptime_stats": {
                    "WAN": {
                        "availability": 100.0,
                        "latency_average": 39,
                        "monitors": [
                            {
                                "availability": 100.0,
                                "latency_average": 56,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 53,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 30,
                                "target": "1.1.1.1",
                                "type": "icmp",
                            },
                        ],
                    },
                    "WAN2": {
                        "monitors": [
                            {
                                "availability": 0.0,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 0.0,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {"availability": 0.0, "target": "1.1.1.1", "type": "icmp"},
                        ],
                    },
                    "WAN3": {
                        "monitors": [
                            {
                                "availability": 100.0,
                                "latency_average": 41,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 32,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 16,
                                "target": "1.1.1.1",
                                "type": "icmp",
                            },
                        ],
                    },
                },
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            },
        ]
    ],
)
@pytest.mark.parametrize("wlan_payload", [[WLAN]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2021-01-01 01:01:00")
async def test_entity_and_device_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_factory,
    snapshot: SnapshotAssertion,
) -> None:
    """Validate entity and device data."""
    with patch("homeassistant.components.unifi.PLATFORMS", [Platform.SENSOR]):
        config_entry = await config_entry_factory()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    "config_entry_options",
    [{CONF_ALLOW_BANDWIDTH_SENSORS: True, CONF_ALLOW_UPTIME_SENSORS: True}],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_no_clients(hass: HomeAssistant) -> None:
    """Test the update_clients function when no clients are found."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 0


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_ALLOW_BANDWIDTH_SENSORS: True,
            CONF_ALLOW_UPTIME_SENSORS: False,
            CONF_TRACK_CLIENTS: False,
            CONF_TRACK_DEVICES: False,
        }
    ],
)
@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT, WIRELESS_CLIENT]])
@pytest.mark.usefixtures("disable_polling")
async def test_bandwidth_sensors(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_options: MappingProxyType[str, Any],
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify that bandwidth sensors are working as expected."""
    # Verify state update
    wireless_client = deepcopy(client_payload[1])
    wireless_client["rx_bytes-r"] = 3456000000
    wireless_client["tx_bytes-r"] = 7891000000

    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.wireless_client_rx").state == "3456.0"
    assert hass.states.get("sensor.wireless_client_tx").state == "7891.0"

    # Verify reset sensor after heartbeat expires

    new_time = dt_util.utcnow()
    wireless_client["last_seen"] = dt_util.as_timestamp(new_time)

    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client)
    await hass.async_block_till_done()

    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.wireless_client_rx").state == "3456.0"
    assert hass.states.get("sensor.wireless_client_tx").state == "7891.0"

    new_time += timedelta(
        seconds=(
            config_entry_setup.options.get(CONF_DETECTION_TIME, DEFAULT_DETECTION_TIME)
            + 1
        )
    )
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.wireless_client_rx").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.wireless_client_tx").state == STATE_UNAVAILABLE

    # Disable option
    options = deepcopy(config_entry_options)
    options[CONF_ALLOW_BANDWIDTH_SENSORS] = False
    hass.config_entries.async_update_entry(config_entry_setup, options=options)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 1
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 0
    assert hass.states.get("sensor.wireless_client_rx") is None
    assert hass.states.get("sensor.wireless_client_tx") is None
    assert hass.states.get("sensor.wired_client_rx") is None
    assert hass.states.get("sensor.wired_client_tx") is None

    # Enable option
    options = deepcopy(config_entry_options)
    options[CONF_ALLOW_BANDWIDTH_SENSORS] = True
    hass.config_entries.async_update_entry(config_entry_setup, options=options)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 5
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 4
    assert hass.states.get("sensor.wireless_client_rx")
    assert hass.states.get("sensor.wireless_client_tx")
    assert hass.states.get("sensor.wired_client_rx")
    assert hass.states.get("sensor.wired_client_tx")


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_ALLOW_BANDWIDTH_SENSORS: True,
            CONF_ALLOW_UPTIME_SENSORS: True,
            CONF_CLIENT_SOURCE: [WIRELESS_CLIENT["mac"]],
            CONF_SSID_FILTER: ["Home"],
        }
    ],
)
@pytest.mark.parametrize(
    "client_payload",
    [[WIRELESS_CLIENT | {"essid": "Guest"}]],
)
@pytest.mark.usefixtures("config_entry_setup", "entity_registry_enabled_by_default")
async def test_ssid_filter_blocks_supported_client_sensors(
    hass: HomeAssistant,
) -> None:
    """The supported-client override does not bypass the SSID filter."""
    for entity_id in (
        "sensor.wireless_client_rx",
        "sensor.wireless_client_tx",
        "sensor.wireless_client_uptime",
    ):
        assert hass.states.get(entity_id) is None


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_ALLOW_BANDWIDTH_SENSORS: True,
            CONF_ALLOW_UPTIME_SENSORS: True,
            CONF_SSID_FILTER: ["Home"],
        }
    ],
)
@pytest.mark.parametrize("client_payload", [[WIRELESS_CLIENT | {"essid": "Guest"}]])
@pytest.mark.usefixtures("config_entry_setup", "entity_registry_enabled_by_default")
async def test_client_sensors_discovered_when_ssid_changes_to_allowed(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
) -> None:
    """Client sensors are reconsidered when the client's SSID changes."""
    for entity_id in (
        "sensor.wireless_client_rx",
        "sensor.wireless_client_tx",
        "sensor.wireless_client_uptime",
    ):
        assert hass.states.get(entity_id) is None

    mock_websocket_message(
        message=MessageKey.CLIENT,
        data=client_payload[0] | {"essid": "Home"},
    )
    await hass.async_block_till_done()

    for entity_id in (
        "sensor.wireless_client_rx",
        "sensor.wireless_client_tx",
        "sensor.wireless_client_uptime",
    ):
        assert hass.states.get(entity_id) is not None


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT]])
@pytest.mark.usefixtures(
    "disable_polling", "entity_registry_enabled_by_default", "config_entry_setup"
)
async def test_wired_client_speed_sensor(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify that wired client speed sensor is working as expected."""
    # Verify sensor is created and has correct state
    assert hass.states.get("sensor.wired_client_link_speed").state == "1000"

    # Verify state update
    wired_client = deepcopy(client_payload[0])
    wired_client["wired_rate_mbps"] = 2500

    mock_websocket_message(message=MessageKey.CLIENT, data=wired_client)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.wired_client_link_speed").state == "2500"

    # Verify sensor is unavailable when client disconnects
    new_time = dt_util.utcnow()
    wired_client["last_seen"] = dt_util.as_timestamp(new_time)

    mock_websocket_message(message=MessageKey.CLIENT, data=wired_client)
    await hass.async_block_till_done()

    new_time += timedelta(seconds=(DEFAULT_DETECTION_TIME + 1))
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.wired_client_link_speed").state == STATE_UNAVAILABLE


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT.copy()]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_wired_client_speed_sensor_updates_from_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
    mock_requests: Callable[[str, str], None],
) -> None:
    """Refresh an entity when its handler has received no updates."""
    assert hass.states.get("sensor.wired_client_link_speed").state == "1000"

    client_payload[0]["wired_rate_mbps"] = 2500
    aioclient_mock.clear_requests()
    mock_requests()
    async_fire_time_changed(
        hass, dt_util.utcnow() + WEBSOCKET_FALLBACK_INTERVAL + timedelta(seconds=1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.wired_client_link_speed").state == "2500"


@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT.copy()]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_omitted_client_sensor_stays_unavailable_after_fallback(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
    client_payload: list[dict[str, Any]],
    mock_requests: Callable[[str, str], None],
) -> None:
    """An omitted client is not made available by an unrelated refresh."""
    client_payload[0]["last_seen"] = dt_util.as_timestamp(dt_util.utcnow())
    await config_entry_factory()
    assert hass.states.get("sensor.wired_client_link_speed").state == "1000"

    client_payload.clear()
    aioclient_mock.clear_requests()
    mock_requests()
    freezer.tick(timedelta(seconds=DEFAULT_DETECTION_TIME + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.wired_client_link_speed").state == STATE_UNAVAILABLE

    freezer.tick(WEBSOCKET_FALLBACK_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.wired_client_link_speed").state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "client_payload",
    [
        [
            WIRED_CLIENT,
            WIRED_CLIENT
            | {"mac": "00:00:00:00:00:03", "hostname": "Other wired client"},
        ]
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_websocket_fallback_failure_keeps_pushed_data(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """A failed handler refresh keeps entities available for subsequent pushes."""
    entity_ids = (
        "sensor.wired_client_link_speed",
        "sensor.other_wired_client_link_speed",
    )
    mock_websocket_message(message=MessageKey.CLIENT, data=client_payload[0])
    await hass.async_block_till_done()

    with patch.object(
        config_entry_setup.runtime_data.api.clients, "update", side_effect=RequestError
    ):
        async_fire_time_changed(
            hass, dt_util.utcnow() + WEBSOCKET_FALLBACK_INTERVAL + timedelta(seconds=1)
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state == "1000"

    mock_websocket_message(
        message=MessageKey.CLIENT,
        data={**client_payload[0], "wired_rate_mbps": 2500},
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_ids[0]).state == "2500"
    assert hass.states.get(entity_ids[1]).state == "1000"


@pytest.mark.parametrize(
    ("config_entry_options", "wireless_local_mac_has_sensors"),
    [
        (
            {
                CONF_ALLOW_BANDWIDTH_SENSORS: True,
                CONF_ALLOW_UPTIME_SENSORS: True,
                CONF_IGNORE_LOCAL_MAC: True,
            },
            False,
        ),
        (
            {
                CONF_ALLOW_BANDWIDTH_SENSORS: True,
                CONF_ALLOW_UPTIME_SENSORS: True,
                CONF_IGNORE_LOCAL_MAC: True,
                CONF_CLIENT_SOURCE: [WIRELESS_LOCAL_MAC_CLIENT["mac"]],
            },
            True,
        ),
    ],
    ids=["ignored", "allowlist_overrides"],
)
@pytest.mark.parametrize(
    "client_payload",
    [[WIRED_CLIENT, WIRELESS_LOCAL_MAC_CLIENT, WIRED_LOCAL_MAC_CLIENT]],
)
@pytest.mark.usefixtures("config_entry_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ignore_local_mac_client_sensors(
    hass: HomeAssistant,
    wireless_local_mac_has_sensors: bool,
) -> None:
    """Only Wi-Fi clients with private MACs are filtered when the option is enabled."""
    # The universal-MAC wired client always keeps its client sensors
    assert hass.states.get("sensor.wired_client_link_speed")
    assert hass.states.get("sensor.wired_client_rx")
    assert hass.states.get("sensor.wired_client_tx")
    assert hass.states.get("sensor.wired_client_uptime")

    # A wired locally-administered MAC (e.g. Docker) is never filtered
    assert hass.states.get("sensor.wired_local_mac_client_link_speed")
    assert hass.states.get("sensor.wired_local_mac_client_rx")
    assert hass.states.get("sensor.wired_local_mac_client_tx")
    assert hass.states.get("sensor.wired_local_mac_client_uptime")

    # The Wi-Fi private-MAC client only keeps its sensors via the allowlist
    for entity_id in (
        "sensor.wireless_local_mac_client_rx",
        "sensor.wireless_local_mac_client_tx",
        "sensor.wireless_local_mac_client_uptime",
    ):
        assert (
            hass.states.get(entity_id) is not None
        ) == wireless_local_mac_has_sensors


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_TRACK_CLIENTS: False,
            CONF_TRACK_WIRED_CLIENTS: False,
            CONF_TRACK_DEVICES: False,
        }
    ],
)
@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT]])
async def test_wired_client_speed_sensor_not_created_when_untracked(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    client_payload: list[dict[str, Any]],
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify untracked wired clients create neither a link speed sensor nor a device."""
    assert entity_registry.async_get("sensor.wired_client_link_speed") is None
    assert (
        device_registry.async_get_device_by_connection(
            (dr.CONNECTION_NETWORK_MAC, client_payload[0]["mac"]),
            config_entry_setup.entry_id,
        )
        is None
    )


@pytest.mark.parametrize(
    "config_entry_options",
    [{CONF_ALLOW_BANDWIDTH_SENSORS: True, CONF_ALLOW_UPTIME_SENSORS: True}],
)
@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT, WIRELESS_CLIENT]])
@pytest.mark.usefixtures("config_entry_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_remove_sensors(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify removing of clients work as expected."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 7
    assert hass.states.get("sensor.wired_client_rx")
    assert hass.states.get("sensor.wired_client_tx")
    assert hass.states.get("sensor.wired_client_link_speed")
    assert hass.states.get("sensor.wired_client_uptime")
    assert hass.states.get("sensor.wireless_client_rx")
    assert hass.states.get("sensor.wireless_client_tx")
    assert hass.states.get("sensor.wireless_client_uptime")

    # Remove wired client
    mock_websocket_message(message=MessageKey.CLIENT_REMOVED, data=client_payload[0])
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 3
    assert hass.states.get("sensor.wired_client_rx") is None
    assert hass.states.get("sensor.wired_client_tx") is None
    assert hass.states.get("sensor.wired_client_link_speed") is None
    assert hass.states.get("sensor.wired_client_uptime") is None
    assert hass.states.get("sensor.wireless_client_rx")
    assert hass.states.get("sensor.wireless_client_tx")
    assert hass.states.get("sensor.wireless_client_uptime")


@pytest.mark.parametrize("device_payload", [[DEVICE_1]])
@pytest.mark.usefixtures("config_entry_setup")
async def test_poe_port_switches(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    mock_websocket_state: WebsocketStateManager,
) -> None:
    """Test the update_items function with some clients."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    ent_reg_entry = entity_registry.async_get("sensor.mock_name_port_1_poe_power")
    assert ent_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    entity_registry.async_update_entity(
        entity_id="sensor.mock_name_port_1_poe_power", disabled_by=None
    )
    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # Validate state object
    poe_sensor = hass.states.get("sensor.mock_name_port_1_poe_power")
    assert poe_sensor.state == "2.56"
    assert (
        poe_sensor.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.POWER
    )

    # Update state object
    device_1 = deepcopy(DEVICE_1)
    device_1["port_table"][0]["poe_power"] = "5.12"
    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mock_name_port_1_poe_power").state == "5.12"

    # PoE is disabled
    device_1 = deepcopy(DEVICE_1)
    device_1["port_table"][0]["poe_mode"] = "off"
    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mock_name_port_1_poe_power").state == "0"

    # Availability signalling

    # Controller disconnects
    await mock_websocket_state.disconnect()
    assert (
        hass.states.get("sensor.mock_name_port_1_poe_power").state == STATE_UNAVAILABLE
    )

    # Controller reconnects
    await mock_websocket_state.reconnect()
    assert (
        hass.states.get("sensor.mock_name_port_1_poe_power").state != STATE_UNAVAILABLE
    )

    # Device gets disabled
    device_1["disabled"] = True
    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.mock_name_port_1_poe_power").state == STATE_UNAVAILABLE
    )

    # Device gets re-enabled
    device_1["disabled"] = False
    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mock_name_port_1_poe_power")


@pytest.mark.parametrize("wlan_payload", [[WLAN]])
async def test_wlan_client_sensors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_factory: ConfigEntryFactoryType,
    mock_requests: Callable[[str, str], None],
    mock_websocket_message: WebsocketMessageMock,
    mock_websocket_state: WebsocketStateManager,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify that WLAN client sensors are working as expected."""
    client_payload += [
        {
            "essid": "SSID 1",
            "is_wired": False,
            "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
            "mac": "00:00:00:00:00:01",
            "name": "Wireless client",
            "oui": "Producer",
            "rx_bytes-r": 2345000000,
            "tx_bytes-r": 6789000000,
        },
        {
            "essid": "SSID 2",
            "is_wired": False,
            "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
            "mac": "00:00:00:00:00:02",
            "name": "Wireless client2",
            "oui": "Producer2",
            "rx_bytes-r": 2345000000,
            "tx_bytes-r": 6789000000,
        },
    ]
    await config_entry_factory()

    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 1

    # Validate state object
    assert hass.states.get("sensor.ssid_1_clients").state == "1"

    # Verify state update - increasing number
    wireless_client_1 = client_payload[0]
    wireless_client_1["essid"] = "SSID 1"
    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client_1)
    wireless_client_2 = client_payload[1]
    wireless_client_2["essid"] = "SSID 1"
    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client_2)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()
    mock_requests()

    ssid_1 = hass.states.get("sensor.ssid_1_clients")
    assert ssid_1.state == "1"

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    ssid_1 = hass.states.get("sensor.ssid_1_clients")
    assert ssid_1.state == "2"

    # Verify state update - decreasing number

    wireless_client_1["essid"] = "SSID"
    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client_1)
    aioclient_mock.clear_requests()
    mock_requests()

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    ssid_1 = hass.states.get("sensor.ssid_1_clients")
    assert ssid_1.state == "1"

    # Verify state update - decreasing number

    wireless_client_2["last_seen"] = 0
    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client_2)
    aioclient_mock.clear_requests()
    mock_requests()

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    ssid_1 = hass.states.get("sensor.ssid_1_clients")
    assert ssid_1.state == "0"

    # Availability signalling

    # Controller disconnects
    await mock_websocket_state.disconnect()
    assert hass.states.get("sensor.ssid_1_clients").state == STATE_UNAVAILABLE

    # Controller reconnects, the recovery refetches the clients and the mocked
    # payload still lists one on the SSID
    wireless_client_1["essid"] = "SSID 1"
    aioclient_mock.clear_requests()
    await mock_websocket_state.reconnect()
    assert hass.states.get("sensor.ssid_1_clients").state == "1"

    # WLAN gets disabled
    wlan_1 = deepcopy(WLAN)
    wlan_1["enabled"] = False
    mock_websocket_message(message=MessageKey.WLAN_CONF_UPDATED, data=wlan_1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ssid_1_clients").state == STATE_UNAVAILABLE

    # WLAN gets re-enabled
    wlan_1["enabled"] = True
    mock_websocket_message(message=MessageKey.WLAN_CONF_UPDATED, data=wlan_1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ssid_1_clients").state == "1"


@pytest.mark.parametrize(
    (
        "entity_id",
        "expected_value",
        "changed_data",
        "expected_update_value",
    ),
    [
        (
            "dummy_usp_pdu_pro_outlet_2_outlet_power",
            "73.827",
            {"outlet_table": PDU_OUTLETS_UPDATE_DATA},
            "123.45",
        ),
        (
            "dummy_usp_pdu_pro_ac_power_budget",
            "1875.000",
            None,
            None,
        ),
        (
            "dummy_usp_pdu_pro_ac_power_consumption",
            "201.683",
            {"outlet_ac_power_consumption": "456.78"},
            "456.78",
        ),
    ],
)
@pytest.mark.parametrize("device_payload", [[PDU_DEVICE_1]])
@pytest.mark.usefixtures("config_entry_setup")
async def test_outlet_power_readings(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    entity_id: str,
    expected_value: str,
    changed_data: dict[str, Any] | None,
    expected_update_value: str | None,
) -> None:
    """Test the outlet power reporting on PDU devices."""
    assert len(hass.states.async_all()) == 13
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 7

    assert hass.states.get(f"sensor.{entity_id}").state == expected_value

    if changed_data is not None:
        updated_device_data = deepcopy(device_payload[0])
        updated_device_data.update(changed_data)

        mock_websocket_message(message=MessageKey.DEVICE, data=updated_device_data)
        await hass.async_block_till_done()

        assert hass.states.get(f"sensor.{entity_id}").state == expected_update_value


@pytest.mark.parametrize("device_payload", [[UPS_DEVICE_1]])
@pytest.mark.usefixtures("config_entry_setup")
async def test_outlet_power_reading_extended_caps(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """Test outlet power reporting with extended capability bits and numeric values."""
    entity_id = "sensor.dummy_ups_2u_pro_outlet_1_outlet_power"
    assert hass.states.get(entity_id).state == "42.5"
    assert (
        hass.states.get("sensor.dummy_ups_2u_pro_outlet_2_outlet_power").state == "12.5"
    )

    updated_device_data = deepcopy(UPS_DEVICE_1)
    updated_device_data["outlet_table"][0]["outlet_power"] = 43.5
    mock_websocket_message(message=MessageKey.DEVICE, data=updated_device_data)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "43.5"


@pytest.mark.parametrize(
    (
        "device_payload",
        "device_name",
        "voltage_sensor",
        "voltage_value",
        "missing_voltage_sensor",
        "metered_outlets",
    ),
    [
        pytest.param(
            [UPS_DEVICE_1],
            "dummy_ups_2u_pro",
            "input_voltage",
            "121.9",
            "bypass_voltage",
            (1, 2),
            id="input_voltage",
        ),
        pytest.param(
            [UPS_DEVICE_2],
            "dummy_ups_2u",
            "bypass_voltage",
            "121.7",
            "input_voltage",
            (),
            id="bypass_voltage",
        ),
    ],
)
@pytest.mark.parametrize(
    "missing_telemetry",
    [
        pytest.param({}, id="missing-table"),
        pytest.param({"vbms_table": {}}, id="missing-pool"),
        pytest.param({"vbms_table": {"battpool": {}}}, id="empty-pool"),
        pytest.param({"vbms_table": {"battpool": None}}, id="null-pool"),
    ],
)
async def test_ups_battery_pool_sensors(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    device_name: str,
    voltage_sensor: str,
    voltage_value: str,
    missing_voltage_sensor: str,
    metered_outlets: tuple[int, ...],
    missing_telemetry: dict[str, Any],
) -> None:
    """Test UPS battery pool telemetry sensors."""
    assert {
        entity_id
        for entity_id in entity_registry.entities
        if entity_id.startswith(f"sensor.{device_name}_outlet_")
        and entity_id.endswith("_outlet_power")
    } == {
        f"sensor.{device_name}_outlet_{index}_outlet_power" for index in metered_outlets
    }
    assert hass.states.get(f"sensor.{device_name}_battery_level").state == "100"
    assert hass.states.get(f"sensor.{device_name}_battery_runtime").state == "30600"
    assert hass.states.get(f"sensor.{device_name}_output_power").state == "42.5"
    assert hass.states.get(f"sensor.{device_name}_output_current").state == "0.35"
    assert hass.states.get(f"sensor.{device_name}_output_voltage").state == "121.7"
    assert (
        hass.states.get(f"sensor.{device_name}_{voltage_sensor}").state == voltage_value
    )
    assert hass.states.get(f"sensor.{device_name}_{missing_voltage_sensor}") is None
    assert (
        entity_registry.async_get(f"sensor.{device_name}_{missing_voltage_sensor}")
        is None
    )
    power_factor = hass.states.get(f"sensor.{device_name}_output_power_factor")
    assert power_factor is not None
    assert power_factor.state == "0.98"
    assert (
        power_factor.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.POWER_FACTOR
    )
    assert power_factor.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) is None

    updated_device_data = deepcopy(device_payload[0])
    updated_device_data["vbms_table"]["battpool"]["batteryLevel"] = 95
    mock_websocket_message(message=MessageKey.DEVICE, data=updated_device_data)
    await hass.async_block_till_done()

    assert hass.states.get(f"sensor.{device_name}_battery_level").state == "95"

    expected_states = {
        f"sensor.{device_name}_{UPS_BATTERY_POOL_SENSORS[field]}": str(value)
        for field, value in device_payload[0]["vbms_table"]["battpool"].items()
    }
    registry_entries = {
        entity_id: entity_registry.async_update_entity(
            entity_id, name=f"Custom {entity_id}", icon="mdi:battery"
        )
        for entity_id in expected_states
    }
    updated_device_data.pop("vbms_table")
    updated_device_data.update(missing_telemetry)
    mock_websocket_message(message=MessageKey.DEVICE, data=updated_device_data)
    await hass.async_block_till_done()

    for entity_id, registry_entry in registry_entries.items():
        assert hass.states.get(entity_id).state == STATE_UNKNOWN
        assert entity_registry.async_get(entity_id) == registry_entry

    mock_websocket_message(message=MessageKey.DEVICE, data=device_payload[0])
    await hass.async_block_till_done()

    for entity_id, expected_state in expected_states.items():
        assert hass.states.get(entity_id).state == expected_state
        assert entity_registry.async_get(entity_id) == registry_entries[entity_id]

    config_entry_setup.runtime_data.api.devices.remove_item(device_payload[0])
    await hass.async_block_till_done()

    for entity_id in expected_states:
        assert hass.states.get(entity_id) is None
        assert entity_registry.async_get(entity_id) is None


@pytest.mark.parametrize(
    ("device_payload", "device_name", "field", "sensor"),
    UPS_BATTERY_POOL_FIELDS,
    indirect=["device_payload"],
)
async def test_ups_battery_pool_readings(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    device_name: str,
    field: str,
    sensor: str,
) -> None:
    """Test initial zero readings and recovery from missing or null fields."""
    original_device = deepcopy(device_payload[0])
    device_payload[0] = deepcopy(original_device)
    device_payload[0]["vbms_table"]["battpool"][field] = 0
    await config_entry_factory()

    entity_id = f"sensor.{device_name}_{sensor}"
    assert hass.states.get(entity_id).state == "0"
    registry_entry = entity_registry.async_get(entity_id)
    assert registry_entry is not None

    original_pool = original_device["vbms_table"]["battpool"]
    missing_field_pool = deepcopy(original_pool)
    missing_field_pool.pop(field)
    for pool, expected_state in (
        (missing_field_pool, STATE_UNKNOWN),
        (original_pool, str(original_pool[field])),
        ({**original_pool, field: None}, STATE_UNKNOWN),
        ({**original_pool, field: 0}, "0"),
    ):
        updated_device_data = deepcopy(original_device)
        updated_device_data["vbms_table"]["battpool"] = pool
        mock_websocket_message(message=MessageKey.DEVICE, data=updated_device_data)
        await hass.async_block_till_done()

        assert hass.states.get(entity_id).state == expected_state
        assert entity_registry.async_get(entity_id) == registry_entry


@pytest.mark.parametrize(
    ("device_payload", "device_name", "field", "sensor"),
    UPS_BATTERY_POOL_FIELDS,
    indirect=["device_payload"],
)
@pytest.mark.parametrize(
    "initial_readings",
    [pytest.param((), id="missing"), pytest.param((None,), id="null")],
)
async def test_ups_battery_pool_late_field(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    device_name: str,
    field: str,
    sensor: str,
    initial_readings: tuple[None, ...],
) -> None:
    """Test initially unsupported fields are discovered on ordinary updates."""
    original_device = deepcopy(device_payload[0])
    device_payload[0] = deepcopy(original_device)
    pool = device_payload[0]["vbms_table"]["battpool"]
    pool.pop(field)
    for value in initial_readings:
        pool[field] = value
    await config_entry_factory()

    entity_id = f"sensor.{device_name}_{sensor}"
    assert hass.states.get(entity_id) is None
    assert entity_registry.async_get(entity_id) is None

    mock_websocket_message(message=MessageKey.DEVICE, data=original_device)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == str(
        original_device["vbms_table"]["battpool"][field]
    )
    assert entity_registry.async_get(entity_id) is not None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 3,
                "device_id": "mock-id",
                "general_temperature": 30,
                "has_fan": True,
                "has_temperature": True,
                "fan_level": 0,
                "ip": "10.0.1.1",
                "last_seen": 1562600145,
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "next_interval": 20,
                "overheating": True,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_temperature(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that temperature sensors are working as expected."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 3
    assert hass.states.get("sensor.device_temperature").state == "30"

    # Verify new event change temperature
    device = device_payload[0]
    device["general_temperature"] = 60
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    assert hass.states.get("sensor.device_temperature").state == "60"


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 3,
                "device_id": "mock-id",
                "general_temperature": 30,
                "has_fan": True,
                "has_temperature": True,
                "fan_level": 0,
                "ip": "10.0.1.1",
                "last_seen": 1562600145,
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "next_interval": 20,
                "overheating": True,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that state sensors are working as expected."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 3

    device = device_payload[0]
    for i in list(map(int, DeviceState)):
        device["state"] = i
        mock_websocket_message(message=MessageKey.DEVICE, data=device)
        assert hass.states.get("sensor.device_state").state == DEVICE_STATES.get(
            i, STATE_UNKNOWN
        )


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "device_id": "mock-id",
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "state": 1,
                "version": "4.0.42.10433",
                "system-stats": {"cpu": 5.8, "mem": 31.1, "uptime": 7316},
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_system_stats(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that device stats sensors are working as expected."""
    assert len(hass.states.async_all()) == 8
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 4

    assert hass.states.get("sensor.device_cpu_utilization").state == "5.8"
    assert hass.states.get("sensor.device_memory_utilization").state == "31.1"

    # Verify new event change system-stats
    freezer.tick(TELEMETRY_UPDATE_INTERVAL)
    device = device_payload[0]
    device["system-stats"] = {"cpu": 7.7, "mem": 33.3, "uptime": 7316}
    mock_websocket_message(message=MessageKey.DEVICE, data=device)

    assert hass.states.get("sensor.device_cpu_utilization").state == "7.7"
    assert hass.states.get("sensor.device_memory_utilization").state == "33.3"


def _speedtest_states(hass: HomeAssistant) -> tuple[str, str, str]:
    """Return the download, upload and ping states."""
    return (
        hass.states.get("sensor.device_speedtest_download").state,
        hass.states.get("sensor.device_speedtest_upload").state,
        hass.states.get("sensor.device_speedtest_ping").state,
    )


@pytest.mark.parametrize("device_payload", [[SPEEDTEST_DEVICE]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_speedtest(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """Verify that speedtest sensors follow completed results and availability."""
    assert _speedtest_states(hass) == ("946.0", "492.0", "3")

    mock_websocket_message(
        message=MessageKey.DEVICE,
        data=SPEEDTEST_DEVICE_NEW_RESULT,
    )
    assert _speedtest_states(hass) == ("1014.0", "531.0", "2")

    mock_websocket_message(
        message=MessageKey.DEVICE, data={**SPEEDTEST_DEVICE, "disabled": True}
    )
    assert _speedtest_states(hass) == (STATE_UNAVAILABLE,) * 3


@pytest.mark.parametrize("device_payload", [[SPEEDTEST_DEVICE]])
@pytest.mark.parametrize(
    "running_device",
    [
        pytest.param(SPEEDTEST_DEVICE_WITHOUT_STATUS, id="missing"),
        pytest.param(
            {**SPEEDTEST_DEVICE, "speedtest-status": None},
            id="null",
        ),
        pytest.param({**SPEEDTEST_DEVICE, "speedtest-status": {}}, id="empty"),
        pytest.param(
            {**SPEEDTEST_DEVICE, "speedtest-status": SPEEDTEST_STARTED},
            id="started",
        ),
        pytest.param(
            {**SPEEDTEST_DEVICE, "speedtest-status": SPEEDTEST_PARTIAL},
            id="partial",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_speedtest_keeps_result_during_run(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    running_device: dict[str, Any],
) -> None:
    """Verify a running speedtest keeps the entities and last completed result."""
    mock_websocket_message(message=MessageKey.DEVICE, data=running_device)
    await hass.async_block_till_done()

    assert _speedtest_states(hass) == ("946.0", "492.0", "3")
    assert entity_registry.async_get("sensor.device_speedtest_download") is not None

    mock_websocket_message(
        message=MessageKey.DEVICE,
        data=SPEEDTEST_DEVICE_NEW_RESULT,
    )
    assert _speedtest_states(hass) == ("1014.0", "531.0", "2")


@pytest.mark.parametrize(
    "device_payload", [[{**SPEEDTEST_DEVICE, "speedtest-status": {}}]]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_speedtest_discovered_after_setup(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """Verify sensors appear without a reload if setup happened during a run."""
    assert hass.states.get("sensor.device_speedtest_download") is None

    mock_websocket_message(message=MessageKey.DEVICE, data=SPEEDTEST_DEVICE)
    await hass.async_block_till_done()

    assert _speedtest_states(hass) == ("946.0", "492.0", "3")


@pytest.mark.parametrize(
    "device_payload",
    [[{**SPEEDTEST_DEVICE, "speedtest-status": SPEEDTEST_STARTED}]],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_speedtest_no_completed_result(
    hass: HomeAssistant,
    mock_websocket_message: WebsocketMessageMock,
) -> None:
    """Verify sensors are unknown until a speedtest completes."""
    assert _speedtest_states(hass) == (STATE_UNKNOWN,) * 3

    mock_websocket_message(message=MessageKey.DEVICE, data=SPEEDTEST_DEVICE)
    assert _speedtest_states(hass) == ("946.0", "492.0", "3")


@pytest.mark.parametrize(
    "device_payload",
    [
        pytest.param([SPEEDTEST_DEVICE_WITHOUT_STATUS], id="missing"),
        pytest.param([{**SPEEDTEST_DEVICE, "speedtest-status": {}}], id="empty"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_speedtest_not_supported(hass: HomeAssistant) -> None:
    """Verify a device without speedtest data gets no speedtest sensors."""
    assert hass.states.get("sensor.device_speedtest_download") is None
    assert hass.states.get("sensor.device_speedtest_upload") is None
    assert hass.states.get("sensor.device_speedtest_ping") is None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "device_id": "mock-id",
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "state": 1,
                "version": "4.0.42.10433",
                "system-stats": {"cpu": 5.8, "mem": 31.1, "uptime": 7316},
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_system_stats_update_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    mock_websocket_state: WebsocketStateManager,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify device stats sensors limit how often their value changes."""

    async def send(
        cpu: float | str | None, mem: float | str | None, **changes: Any
    ) -> None:
        device = deepcopy(device_payload[0])
        if cpu is None:
            device.pop("system-stats")
        else:
            device["system-stats"] = {"cpu": cpu, "mem": mem, "uptime": 7316}
        device.update(changes)
        mock_websocket_message(message=MessageKey.DEVICE, data=device)
        await hass.async_block_till_done()

    def assert_states(cpu: str, mem: str) -> None:
        assert hass.states.get("sensor.device_cpu_utilization").state == cpu
        assert hass.states.get("sensor.device_memory_utilization").state == mem

    assert_states("5.8", "31.1")

    # Changed value within the interval is held
    freezer.tick(timedelta(seconds=1))
    await send(7.7, 33.3)
    assert_states("5.8", "31.1")

    # After the interval the current value is shown, not the held one
    freezer.tick(TELEMETRY_UPDATE_INTERVAL - timedelta(seconds=1))
    await send(9.9, 35.5)
    assert_states("9.9", "35.5")

    freezer.tick(timedelta(seconds=1))
    await send(9.9, 35.5)
    assert_states("9.9", "35.5")
    await send(11.1, 37.7)
    assert_states("9.9", "35.5")

    # A large change is shown at once, small changes are still held
    freezer.tick(timedelta(seconds=1))
    await send(21.0, 37.7)
    assert_states("21.0", "35.5")
    freezer.tick(timedelta(seconds=1))
    await send(22.2, 37.7)
    assert_states("21.0", "35.5")

    # UniFi reports CPU and memory as numeric strings
    freezer.tick(timedelta(seconds=1))
    await send("33.3", "37.7")
    assert_states("33.3", "35.5")

    # A non-numeric reading within the interval is held
    freezer.tick(timedelta(seconds=1))
    await send("n/a", "37.7")
    assert_states("33.3", "35.5")

    # A clock set back does not hold values until it catches up
    freezer.tick(-timedelta(hours=1))
    await send("34.4", "38.8")
    assert_states("34.4", "38.8")

    # Unavailable is shown at once, and so is the first value afterwards
    await send(12.2, 38.8, disabled=True)
    assert_states(STATE_UNAVAILABLE, STATE_UNAVAILABLE)
    freezer.tick(timedelta(seconds=1))
    await send(13.3, 39.9)
    assert_states("13.3", "39.9")

    # Telemetry gaps are shown at once, and so is the value afterwards
    freezer.tick(timedelta(seconds=1))
    await send(None, None)
    assert_states(STATE_UNKNOWN, STATE_UNKNOWN)
    freezer.tick(timedelta(seconds=1))
    await send(15.5, 41.1)
    assert_states("15.5", "41.1")

    # The refetched value is shown at once after a reconnect
    freezer.tick(timedelta(seconds=1))
    await mock_websocket_state.disconnect()
    assert_states(STATE_UNAVAILABLE, STATE_UNAVAILABLE)
    await mock_websocket_state.reconnect()
    assert_states("5.8", "31.1")


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_ALLOW_BANDWIDTH_SENSORS: True,
            CONF_ALLOW_UPTIME_SENSORS: False,
            CONF_TRACK_CLIENTS: False,
            CONF_TRACK_DEVICES: False,
        }
    ],
)
@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "port_table": [
                    {
                        "media": "GE",
                        "name": "Port 1",
                        "port_idx": 1,
                        "poe_class": "Class 4",
                        "poe_enable": False,
                        "poe_mode": "auto",
                        "poe_power": "2.56",
                        "poe_voltage": "53.40",
                        "portconf_id": "1a1",
                        "port_poe": False,
                        "up": True,
                        "rx_bytes-r": 1151,
                        "tx_bytes-r": 5111,
                    },
                    {
                        "media": "GE",
                        "name": "Port 2",
                        "port_idx": 2,
                        "poe_class": "Class 4",
                        "poe_enable": False,
                        "poe_mode": "auto",
                        "poe_power": "2.56",
                        "poe_voltage": "53.40",
                        "portconf_id": "1a2",
                        "port_poe": False,
                        "up": True,
                        "rx_bytes-r": 1536,
                        "tx_bytes-r": 3615,
                    },
                ],
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
async def test_bandwidth_port_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_setup: MockConfigEntry,
    config_entry_options: MappingProxyType[str, Any],
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that port bandwidth sensors are working as expected."""
    assert len(hass.states.async_all()) == 5
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    p1rx_reg_entry = entity_registry.async_get("sensor.mock_name_port_1_rx")
    assert p1rx_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    p1tx_reg_entry = entity_registry.async_get("sensor.mock_name_port_1_tx")
    assert p1tx_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    entity_registry.async_update_entity(
        entity_id="sensor.mock_name_port_1_rx", disabled_by=None
    )
    entity_registry.async_update_entity(
        entity_id="sensor.mock_name_port_1_tx", disabled_by=None
    )
    entity_registry.async_update_entity(
        entity_id="sensor.mock_name_port_2_rx", disabled_by=None
    )
    entity_registry.async_update_entity(
        entity_id="sensor.mock_name_port_2_tx", disabled_by=None
    )
    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # Validate state object
    assert len(hass.states.async_all()) == 9
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 6

    # Verify sensor state
    assert hass.states.get("sensor.mock_name_port_1_rx").state == "0.009208"
    assert hass.states.get("sensor.mock_name_port_1_tx").state == "0.040888"
    assert hass.states.get("sensor.mock_name_port_2_rx").state == "0.012288"
    assert hass.states.get("sensor.mock_name_port_2_tx").state == "0.02892"

    # Verify state update
    device_1 = device_payload[0]
    device_1["port_table"][0]["rx_bytes-r"] = 3456000000
    device_1["port_table"][0]["tx_bytes-r"] = 7891000000

    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.mock_name_port_1_rx").state == "27648.0"
    assert hass.states.get("sensor.mock_name_port_1_tx").state == "63128.0"

    # Disable option
    options = config_entry_options.copy()
    options[CONF_ALLOW_BANDWIDTH_SENSORS] = False
    hass.config_entries.async_update_entry(config_entry_setup, options=options)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 5
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    assert hass.states.get("sensor.mock_name_uptime")
    assert hass.states.get("sensor.mock_name_state")
    assert hass.states.get("sensor.mock_name_port_1_rx") is None
    assert hass.states.get("sensor.mock_name_port_1_tx") is None
    assert hass.states.get("sensor.mock_name_port_2_rx") is None
    assert hass.states.get("sensor.mock_name_port_2_tx") is None


@pytest.mark.parametrize(
    "config_entry_options",
    [
        {
            CONF_ALLOW_BANDWIDTH_SENSORS: False,
            CONF_ALLOW_UPTIME_SENSORS: False,
            CONF_TRACK_CLIENTS: False,
            CONF_TRACK_DEVICES: False,
        }
    ],
)
@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "port_table": [
                    {
                        "media": "GE",
                        "name": "Port 1",
                        "port_idx": 1,
                        "poe_class": "Class 4",
                        "poe_enable": False,
                        "poe_mode": "auto",
                        "poe_power": "2.56",
                        "poe_voltage": "53.40",
                        "portconf_id": "1a1",
                        "port_poe": False,
                        "up": True,
                        "speed": 1000,
                    },
                    {
                        "media": "GE",
                        "name": "Port 2",
                        "port_idx": 2,
                        "poe_class": "Class 4",
                        "poe_enable": False,
                        "poe_mode": "auto",
                        "poe_power": "2.56",
                        "poe_voltage": "53.40",
                        "portconf_id": "1a2",
                        "port_poe": False,
                        "up": True,
                        "speed": 100,
                    },
                    {
                        "media": "GE",
                        "name": "Port 3",
                        "port_idx": 3,
                        "poe_class": "Unknown",
                        "poe_enable": False,
                        "poe_mode": "off",
                        "poe_power": "0.00",
                        "poe_voltage": "0.00",
                        "portconf_id": "1a3",
                        "port_poe": False,
                        "up": False,
                        "speed": 0,
                    },
                ],
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_port_link_speed_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that port link speed sensors are working as expected."""
    p1_reg_entry = entity_registry.async_get("sensor.mock_name_port_1_link_speed")
    assert p1_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    p2_reg_entry = entity_registry.async_get("sensor.mock_name_port_2_link_speed")
    assert p2_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    p3_reg_entry = entity_registry.async_get("sensor.mock_name_port_3_link_speed")
    assert p3_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    for port in (1, 2, 3):
        entity_registry.async_update_entity(
            entity_id=f"sensor.mock_name_port_{port}_link_speed", disabled_by=None
        )
    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # Verify sensor state
    assert hass.states.get("sensor.mock_name_port_1_link_speed").state == "1000"
    assert hass.states.get("sensor.mock_name_port_2_link_speed").state == "100"
    assert hass.states.get("sensor.mock_name_port_3_link_speed").state == "0"

    # Verify state update
    device_1 = device_payload[0]
    device_1["port_table"][0]["speed"] = 100
    device_1["port_table"][2]["up"] = True
    device_1["port_table"][2]["speed"] = 1000

    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.mock_name_port_1_link_speed").state == "100"
    assert hass.states.get("sensor.mock_name_port_3_link_speed").state == "1000"

    # Verify a port that loses its link keeps its entity
    device_1["port_table"][0]["up"] = False
    device_1["port_table"][0]["speed"] = 0

    mock_websocket_message(message=MessageKey.DEVICE, data=device_1)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.mock_name_port_1_link_speed").state == "0"


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "device_id": "mock-id1",
                "mac": "01:00:00:00:00:00",
                "model": "US16P150",
                "name": "Wired Device",
                "state": 1,
                "version": "4.0.42.10433",
            },
            {
                "device_id": "mock-id2",
                "mac": "02:00:00:00:00:00",
                "model": "US16P150",
                "name": "Wireless Device",
                "state": 1,
                "version": "4.0.42.10433",
            },
        ]
    ],
)
async def test_device_client_sensors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
    mock_requests: Callable[[str, str], None],
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify that WLAN client sensors are working as expected."""
    client_payload += [
        {
            "hostname": "Wired client 1",
            "is_wired": True,
            "mac": "00:00:00:00:00:01",
            "oui": "Producer",
            "sw_mac": "01:00:00:00:00:00",
            "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
        },
        {
            "hostname": "Wired client 2",
            "is_wired": True,
            "mac": "00:00:00:00:00:02",
            "oui": "Producer",
            "sw_mac": "01:00:00:00:00:00",
            "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
        },
        {
            "is_wired": False,
            "mac": "00:00:00:00:00:03",
            "name": "Wireless client 1",
            "oui": "Producer",
            "ap_mac": "02:00:00:00:00:00",
            "sw_mac": "01:00:00:00:00:00",
            "last_seen": dt_util.as_timestamp(dt_util.utcnow()),
        },
    ]
    await config_entry_factory()

    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 4

    ent_reg_entry = entity_registry.async_get("sensor.wired_device_clients")
    assert ent_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    ent_reg_entry = entity_registry.async_get("sensor.wireless_device_clients")
    assert ent_reg_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    entity_registry.async_update_entity(
        entity_id="sensor.wired_device_clients", disabled_by=None
    )
    entity_registry.async_update_entity(
        entity_id="sensor.wireless_device_clients", disabled_by=None
    )

    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # Validate state object
    assert len(hass.states.async_all()) == 13
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 6

    assert hass.states.get("sensor.wired_device_clients").state == "2"
    assert hass.states.get("sensor.wireless_device_clients").state == "1"

    # Verify state update - decreasing number
    wireless_client_1 = client_payload[2]
    wireless_client_1["last_seen"] = 0
    mock_websocket_message(message=MessageKey.CLIENT, data=wireless_client_1)
    aioclient_mock.clear_requests()
    mock_requests()

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.wired_device_clients").state == "2"
    assert hass.states.get("sensor.wireless_device_clients").state == "0"


async def _test_uptime_entity(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_factory: ConfigEntryFactoryType,
    payload: dict[str, Any],
    entity_id: str,
    message_key: MessageKey,
    initial_uptime: int,
    event_uptime: int,
    small_variation_uptime: int,
    new_uptime: int,
) -> None:
    """Verify that uptime entities are working as expected."""
    payload["uptime"] = initial_uptime
    freezer.move_to(datetime(2021, 1, 1, 1, 1, 0, tzinfo=dt_util.UTC))
    config_entry = await config_entry_factory()

    assert hass.states.get(entity_id).state == "2021-01-01T01:00:00+00:00"

    # Verify normal new event doesn't change uptime
    # 4 minutes have passed

    payload["uptime"] = event_uptime
    now = datetime(2021, 1, 1, 1, 4, 0, tzinfo=dt_util.UTC)
    with patch("homeassistant.util.dt.now", return_value=now):
        mock_websocket_message(message=message_key, data=payload)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "2021-01-01T01:00:00+00:00"

    # Verify small variation of uptime (<120 seconds) is ignored
    # 15 seconds variation after 8 minutes

    payload["uptime"] = small_variation_uptime
    now = datetime(2021, 1, 1, 1, 8, 15, tzinfo=dt_util.UTC)
    with patch("homeassistant.util.dt.now", return_value=now):
        mock_websocket_message(message=message_key, data=payload)

    assert hass.states.get(entity_id).state == "2021-01-01T01:00:00+00:00"

    # Verify new event change uptime
    # 1 month has passed

    payload["uptime"] = new_uptime
    now = datetime(2021, 2, 1, 1, 1, 0, tzinfo=dt_util.UTC)
    with patch("homeassistant.util.dt.now", return_value=now):
        mock_websocket_message(message=message_key, data=payload)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "2021-02-01T01:00:00+00:00"

    return config_entry


@pytest.mark.parametrize("config_entry_options", [{CONF_ALLOW_UPTIME_SENSORS: True}])
@pytest.mark.parametrize("client_payload", [[WIRED_CLIENT]])
@pytest.mark.parametrize(
    ("initial_uptime", "event_uptime", "small_variation_uptime", "new_uptime"),
    [
        # Uptime listed in epoch time should never change
        (1609462800, 1609462800, 1609462800, 1612141200),
        # Uptime counted in seconds increases with every event
        (60, 240, 480, 60),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_client_uptime(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry_options: MappingProxyType[str, Any],
    config_entry_factory: ConfigEntryFactoryType,
    mock_websocket_message: WebsocketMessageMock,
    client_payload: list[dict[str, Any]],
    initial_uptime,
    event_uptime,
    small_variation_uptime,
    new_uptime,
) -> None:
    """Verify that client uptime sensors are working as expected."""
    config_entry = await _test_uptime_entity(
        hass,
        freezer,
        mock_websocket_message,
        config_entry_factory,
        payload=client_payload[0],
        entity_id="sensor.wired_client_uptime",
        message_key=MessageKey.CLIENT,
        initial_uptime=initial_uptime,
        event_uptime=event_uptime,
        small_variation_uptime=small_variation_uptime,
        new_uptime=new_uptime,
    )

    # Disable option
    options = deepcopy(config_entry_options)
    options[CONF_ALLOW_UPTIME_SENSORS] = False
    hass.config_entries.async_update_entry(config_entry, options=options)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.wired_client_uptime") is None

    # Enable option
    options = deepcopy(config_entry_options)
    options[CONF_ALLOW_UPTIME_SENSORS] = True
    hass.config_entries.async_update_entry(config_entry, options=options)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.wired_client_uptime")


@pytest.mark.parametrize("device_payload", [[DEVICE_1]])
async def test_device_uptime(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that device uptime sensors are working as expected."""
    await _test_uptime_entity(
        hass,
        freezer,
        mock_websocket_message,
        config_entry_factory,
        payload=device_payload[0],
        entity_id="sensor.mock_name_uptime",
        message_key=MessageKey.DEVICE,
        initial_uptime=60,
        event_uptime=240,
        small_variation_uptime=480,
        new_uptime=60,
    )


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "uptime_stats": {
                    "WAN": {
                        "availability": 100.0,
                        "latency_average": 39,
                        "monitors": [
                            {
                                "availability": 100.0,
                                "latency_average": 56,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 53,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 30,
                                "target": "1.1.1.1",
                                "type": "icmp",
                            },
                        ],
                    },
                    "WAN2": {
                        "monitors": [
                            {
                                "availability": 0.0,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 0.0,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {"availability": 0.0, "target": "1.1.1.1", "type": "icmp"},
                        ],
                    },
                    "WAN3": {
                        "monitors": [
                            {
                                "availability": 100.0,
                                "latency_average": 41,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 32,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 100.0,
                                "latency_average": 16,
                                "target": "1.1.1.1",
                                "type": "icmp",
                            },
                        ],
                    },
                },
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.parametrize(
    (
        "wan",
        "monitor_id",
        "state",
        "index_to_update",
        "monitor_update",
        "updated_state",
    ),
    [
        pytest.param(
            "WAN",
            "microsoft_wan",
            "56",
            0,
            {"latency_average": 20},
            "20",
            id="microsoft",
        ),
        pytest.param(
            "WAN", "google_wan", "53", 1, {"latency_average": 90}, "90", id="google"
        ),
        pytest.param(
            "WAN",
            "cloudflare_wan",
            "30",
            2,
            {"latency_average": 80},
            "80",
            id="cloudflare",
        ),
        pytest.param(
            "WAN",
            "microsoft_wan",
            "56",
            0,
            {},
            STATE_UNKNOWN,
            id="microsoft_no_response",
        ),
        pytest.param(
            "WAN", "google_wan", "53", 1, {}, STATE_UNKNOWN, id="google_no_response"
        ),
        pytest.param(
            "WAN",
            "cloudflare_wan",
            "30",
            2,
            {},
            STATE_UNKNOWN,
            id="cloudflare_no_response",
        ),
        pytest.param(
            "WAN3",
            "microsoft_wan3",
            "41",
            0,
            {"latency_average": 25},
            "25",
            id="microsoft_wan3",
        ),
        pytest.param(
            "WAN3",
            "google_wan3",
            "32",
            1,
            {"latency_average": 60},
            "60",
            id="google_wan3",
        ),
        pytest.param(
            "WAN3",
            "cloudflare_wan3",
            "16",
            2,
            {"latency_average": 70},
            "70",
            id="cloudflare_wan3",
        ),
        pytest.param(
            "WAN3",
            "cloudflare_wan3",
            "16",
            2,
            {},
            STATE_UNKNOWN,
            id="cloudflare_wan3_no_response",
        ),
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_wan_monitor_latency(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    wan: str,
    monitor_id: str,
    state: str,
    index_to_update: int,
    monitor_update: dict[str, Any],
    updated_state: str,
) -> None:
    """Verify that wan latency sensors are working as expected."""
    entity_id = f"sensor.mock_name_{monitor_id}_latency"

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    latency_entry = entity_registry.async_get(entity_id)
    assert latency_entry.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    entity_registry.async_update_entity(entity_id=entity_id, disabled_by=None)

    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 7
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 3

    # Verify sensor state
    assert hass.states.get(entity_id).state == state

    # Update state
    device = deepcopy(device_payload[0])
    monitor = device["uptime_stats"][wan]["monitors"][index_to_update]
    monitor.pop("latency_average")
    monitor.update(monitor_update)
    mock_websocket_message(message=MessageKey.DEVICE, data=device)

    # Verify state update
    assert hass.states.get(entity_id).state == updated_state


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "device_id": "mock-id",
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
                "temperatures": [{"name": "CPU", "type": "cpu", "value": 54000.0}],
            }
        ]
    ],
)
@pytest.mark.parametrize(
    ("updated_value", "updated_state"),
    [
        pytest.param(55500.0, "55.5", id="millidegrees"),
        pytest.param("55500", "55.5", id="string-millidegrees"),
        pytest.param(1000.0, "1000.0", id="at-threshold"),
        pytest.param(1001.0, "1.001", id="above-threshold"),
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_temperature_conversion(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
    updated_value: float | str,
    updated_state: str,
) -> None:
    """Verify large temperature readings are converted to degrees."""
    device = deepcopy(device_payload[0])

    entity_id = "sensor.device_cpu_temperature"
    entity_registry.async_update_entity(entity_id=entity_id, disabled_by=None)
    await hass.async_block_till_done()
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "54.0"

    freezer.tick(TELEMETRY_UPDATE_INTERVAL)
    device["temperatures"][0]["value"] = updated_value
    mock_websocket_message(message=MessageKey.DEVICE, data=device)

    assert hass.states.get(entity_id).state == updated_state


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "uptime_stats": {
                    "WAN": {
                        "monitors": [
                            {
                                "availability": 100.0,
                                "latency_average": 30,
                                "target": "1.2.3.4",
                                "type": "icmp",
                            },
                        ],
                    },
                    "WAN2": {
                        "monitors": [
                            {
                                "availability": 0.0,
                                "target": "www.microsoft.com",
                                "type": "icmp",
                            },
                            {
                                "availability": 0.0,
                                "target": "google.com",
                                "type": "icmp",
                            },
                            {"availability": 0.0, "target": "1.1.1.1", "type": "icmp"},
                        ],
                    },
                },
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_wan_monitor_latency_with_no_entries(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify that wan latency sensors is not created if there is no data."""

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    latency_entry = entity_registry.async_get("sensor.mock_name_google_wan_latency")
    assert latency_entry is None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_wan_monitor_latency_with_no_uptime(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify that wan latency sensors is not created if there is no data."""

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    latency_entry = entity_registry.async_get("sensor.mock_name_google_wan_latency")
    assert latency_entry is None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                # A cellular/5G WAN reports uptime stats without a "monitors" key.
                "uptime_stats": {
                    "WAN": {
                        "availability": 100.0,
                        "latency_average": 39,
                    },
                },
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_wan_monitor_latency_without_monitors_key(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify setup succeeds when a WAN's uptime stats omit the 'monitors' key."""

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    latency_entry = entity_registry.async_get("sensor.mock_name_google_wan_latency")
    assert latency_entry is None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 3,
                "device_id": "mock-id",
                "has_fan": True,
                "fan_level": 0,
                "ip": "10.0.1.1",
                "last_seen": 1562600145,
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "next_interval": 20,
                "overheating": True,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
                "temperatures": [
                    {"name": "CPU", "type": "cpu", "value": 66.0},
                    {"name": "Local", "type": "board", "value": 48.75},
                    {"name": "PHY", "type": "board", "value": 50.25},
                ],
            }
        ]
    ],
)
@pytest.mark.parametrize(
    ("temperature_id", "state", "updated_state", "index_to_update"),
    [
        ("cpu", "66.0", "20", 0),
        ("local", "48.75", "90.64", 1),
        ("phy", "50.25", "80", 2),
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_temperatures(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message,
    device_payload: list[dict[str, Any]],
    temperature_id: str,
    state: str,
    updated_state: str,
    index_to_update: int,
) -> None:
    """Verify that device temperatures sensors are working as expected."""

    entity_id = f"sensor.device_{temperature_id}_temperature"

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    temperature_entity = entity_registry.async_get(entity_id)
    assert temperature_entity.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    entity_registry.async_update_entity(entity_id=entity_id, disabled_by=None)

    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 7
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 3

    # Verify sensor state
    assert hass.states.get(entity_id).state == state

    # # Verify state update
    freezer.tick(TELEMETRY_UPDATE_INTERVAL)
    device = device_payload[0]
    device["temperatures"][index_to_update]["value"] = updated_state

    mock_websocket_message(message=MessageKey.DEVICE, data=device)

    assert hass.states.get(entity_id).state == updated_state


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "device_id": "mock-id",
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
                "temperatures": [{"name": "CPU", "type": "cpu", "value": 66.0}],
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_temperature_update_interval(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify device temperature sensors limit how often their value changes."""
    entity_id = "sensor.device_cpu_temperature"
    entity_registry.async_update_entity(entity_id=entity_id, disabled_by=None)
    await hass.async_block_till_done()
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "66.0"

    device = device_payload[0]
    freezer.tick(timedelta(seconds=1))
    device["temperatures"][0]["value"] = 70.0
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "66.0"

    freezer.tick(TELEMETRY_UPDATE_INTERVAL - timedelta(seconds=1))
    device["temperatures"][0]["value"] = 72.0
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "72.0"


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 3,
                "device_id": "mock-id",
                "has_fan": True,
                "fan_level": 0,
                "ip": "10.0.1.1",
                "last_seen": 1562600145,
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "next_interval": 20,
                "overheating": True,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
                "temperatures": [
                    {"name": "CPU", "type": "cpu", "value": 66.0},
                ],
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_temperature_with_missing_value(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that device temperatures sensors are working as expected."""
    entity_id = "sensor.device_cpu_temperature"

    temperature_entity = entity_registry.async_get(entity_id)
    assert temperature_entity.disabled_by == RegistryEntryDisabler.INTEGRATION

    # Enable entity
    entity_registry.async_update_entity(entity_id=entity_id, disabled_by=None)

    await hass.async_block_till_done()

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # Verify sensor state
    assert hass.states.get(entity_id).state == "66.0"

    # Remove temperature value from payload
    device = deepcopy(device_payload[0])
    device["temperatures"][0].pop("value")

    mock_websocket_message(message=MessageKey.DEVICE, data=device)

    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    # Send original payload again to verify sensor recovers
    mock_websocket_message(message=MessageKey.DEVICE, data=device_payload[0])

    assert hass.states.get(entity_id).state == "66.0"


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_with_no_temperature(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify that device temperature sensors is not created if there is no data."""

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    temperature_entity = entity_registry.async_get("sensor.device_cpu_temperature")

    assert temperature_entity is None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 2,
                "device_id": "mock-id",
                "ip": "10.0.1.1",
                "mac": "10:00:00:00:01:01",
                "last_seen": 1562600145,
                "model": "US16P150",
                "name": "mock-name",
                "port_overrides": [],
                "state": 1,
                "type": "usw",
                "version": "4.0.42.10433",
                "temperatures": [
                    {"name": "MEM", "type": "mem", "value": 66.0},
                ],
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_with_no_matching_temperatures(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify device temperature sensors are not created without matching data."""

    assert len(hass.states.async_all()) == 6
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 2

    temperature_entity = entity_registry.async_get("sensor.device_cpu_temperature")

    assert temperature_entity is None


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                "board_rev": 3,
                "device_id": "device-with-uplink",
                "ip": "10.0.1.1",
                "last_seen": 1562600145,
                "mac": "00:00:00:00:01:01",
                "model": "US16P150",
                "name": "Device",
                "next_interval": 20,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
                "uplink": {
                    "uplink_mac": "00:00:00:00:00:02",
                    "port_idx": 1,
                },
            },
            {
                "board_rev": 3,
                "device_id": "device-without-uplink",
                "ip": "10.0.1.2",
                "last_seen": 1562600145,
                "mac": "00:00:00:00:01:02",
                "model": "US16P150",
                "name": "Other Device",
                "next_interval": 20,
                "state": 1,
                "type": "usw",
                "upgradable": True,
                "uptime": 60,
                "version": "4.0.42.10433",
                "uplink": {},
            },
        ],
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_uplink(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify that uplink sensors are working as expected."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 5
    assert hass.states.get("sensor.device_uplink_mac").state == "00:00:00:00:00:02"
    assert (
        entity_registry.async_get("sensor.device_uplink_mac").entity_category
        is EntityCategory.DIAGNOSTIC
    )

    # Verify new event change temperature
    device = device_payload[0]
    device["uplink"]["uplink_mac"] = "00:00:00:00:00:03"
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    assert hass.states.get("sensor.device_uplink_mac").state == "00:00:00:00:00:03"


WIRELESS_UPLINK_DEVICE = {
    "board_rev": 18,
    "device_id": "wireless-uplink",
    "ip": "10.0.1.1",
    "last_seen": 1562600145,
    "mac": "00:00:00:00:01:01",
    "model": "UDBA69F",
    "name": "Bridge",
    "next_interval": 20,
    "state": 1,
    "type": "udb",
    "upgradable": False,
    "uptime": 60,
    "version": "8.8.14.20179",
    "uplink": {
        "type": "wireless",
        "uplink_mac": "00:00:00:00:00:02",
        "rx_rate": 3422800,
        "tx_rate": 3314800,
        "mlo_links": [
            {"radio": "6e", "channel": 49, "rx_rate": 2882400, "tx_rate": 2594200},
            {"radio": "na", "channel": 157, "rx_rate": 540400, "tx_rate": 720600},
        ],
    },
}

WIRED_UPLINK_DEVICE = {
    "board_rev": 3,
    "device_id": "wired-uplink",
    "ip": "10.0.1.2",
    "last_seen": 1562600145,
    "mac": "00:00:00:00:01:02",
    "model": "US16P150",
    "name": "Switch",
    "next_interval": 20,
    "state": 1,
    "type": "usw",
    "upgradable": False,
    "uptime": 60,
    "version": "4.0.42.10433",
    "uplink": {"type": "wire", "uplink_mac": "00:00:00:00:00:02", "speed": 10000},
}


@pytest.mark.parametrize(
    "device_payload",
    [
        [
            {
                **WIRELESS_UPLINK_DEVICE,
                "uplink": {
                    "type": "wireless",
                    "uplink_mac": "00:00:00:00:00:02",
                    "rx_rate": 1200900,
                    "tx_rate": 1080600,
                },
            }
        ]
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_wireless_uplink_without_mlo(hass: HomeAssistant) -> None:
    """Verify a wireless uplink without MLO only gets the rate sensors."""
    assert hass.states.get("sensor.bridge_uplink_rx_rate").state == "1200.9"
    assert hass.states.get("sensor.bridge_uplink_tx_rate").state == "1080.6"
    assert hass.states.get("sensor.bridge_uplink_mlo_links") is None


@pytest.mark.parametrize(
    "device_payload", [[deepcopy(WIRELESS_UPLINK_DEVICE), WIRED_UPLINK_DEVICE]]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "config_entry_setup")
async def test_device_wireless_uplink(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_websocket_message: WebsocketMessageMock,
    device_payload: list[dict[str, Any]],
) -> None:
    """Verify wireless uplink rate and MLO link sensors follow a degraded uplink."""
    assert hass.states.get("sensor.bridge_uplink_rx_rate").state == "3422.8"
    assert hass.states.get("sensor.bridge_uplink_tx_rate").state == "3314.8"
    assert hass.states.get("sensor.bridge_uplink_mlo_links").state == "2"
    for entity_id in (
        "sensor.bridge_uplink_rx_rate",
        "sensor.bridge_uplink_tx_rate",
        "sensor.bridge_uplink_mlo_links",
    ):
        assert (
            entity_registry.async_get(entity_id).entity_category
            is EntityCategory.DIAGNOSTIC
        )

    # Wired uplinks are covered by the port speed sensors of the parent switch
    assert hass.states.get("sensor.switch_uplink_rx_rate") is None
    assert hass.states.get("sensor.switch_uplink_tx_rate") is None
    assert hass.states.get("sensor.switch_uplink_mlo_links") is None

    # Normal Wi-Fi rate jitter within the update interval is held
    device = device_payload[0]
    device["uplink"]["rx_rate"] = 3412800
    device["uplink"]["tx_rate"] = 3324800
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.bridge_uplink_rx_rate").state == "3422.8"
    assert hass.states.get("sensor.bridge_uplink_tx_rate").state == "3314.8"

    # The 6 GHz link drops, the device falls back to its 5 GHz link only
    device["uplink"]["mlo_links"] = device["uplink"]["mlo_links"][1:]
    device["uplink"]["rx_rate"] = 540400
    device["uplink"]["tx_rate"] = 720600
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.bridge_uplink_mlo_links").state == "1"
    assert hass.states.get("sensor.bridge_uplink_rx_rate").state == "540.4"
    assert hass.states.get("sensor.bridge_uplink_tx_rate").state == "720.6"

    # A link rate of 0 and no active MLO links are valid values, not missing data
    device["uplink"]["mlo_links"] = []
    device["uplink"]["rx_rate"] = 0
    device["uplink"]["tx_rate"] = 0
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.bridge_uplink_mlo_links").state == "0"
    assert hass.states.get("sensor.bridge_uplink_rx_rate").state == "0.0"
    assert hass.states.get("sensor.bridge_uplink_tx_rate").state == "0.0"

    # Data the device no longer reports is unknown, not 0
    del device["uplink"]["mlo_links"]
    mock_websocket_message(message=MessageKey.DEVICE, data=device)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.bridge_uplink_mlo_links").state == STATE_UNKNOWN


@pytest.mark.parametrize("device_payload", [[deepcopy(WIRELESS_UPLINK_DEVICE)]])
@pytest.mark.usefixtures("config_entry_setup")
async def test_device_wireless_uplink_rate_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify the noisy rate sensors are disabled by default, MLO links is not."""
    for entity_id in ("sensor.bridge_uplink_rx_rate", "sensor.bridge_uplink_tx_rate"):
        assert entity_registry.async_get(entity_id).disabled_by is (
            er.RegistryEntryDisabler.INTEGRATION
        )
    assert hass.states.get("sensor.bridge_uplink_mlo_links").state == "2"


@pytest.mark.parametrize("firewall_policy_payload", [[FIREWALL_POLICY]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_firewall_policy_schedule_status(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """The status follows the controller's clock across a schedule window.

    The controller is in Europe/Stockholm (UTC+1 in January) and Home Assistant
    in US/Pacific, so a 21:00 to 08:00 window opens at 20:00 UTC.
    """
    freezer.move_to("2026-01-15 19:30:00+00:00")
    await config_entry_factory()
    assert hass.states.get(SCHEDULE_STATUS_ENTITY).state == "inactive"

    for now, expected in (
        ("2026-01-15 20:00:00+00:00", "active"),
        ("2026-01-16 06:59:00+00:00", "active"),
        ("2026-01-16 07:00:00+00:00", "inactive"),
    ):
        freezer.move_to(now)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(SCHEDULE_STATUS_ENTITY).state == expected, now


@pytest.mark.parametrize(
    "system_information_payload",
    [
        pytest.param(
            [{"anonymous_controller_id": "1", "version": "7.4.162"}], id="missing"
        ),
        pytest.param(
            [
                {
                    "anonymous_controller_id": "1",
                    "version": "7.4.162",
                    "timezone": "Mars/Olympus_Mons",
                }
            ],
            id="unknown",
        ),
        pytest.param(
            [
                {
                    "anonymous_controller_id": "1",
                    "version": "7.4.162",
                    "timezone": "../../etc/passwd",
                }
            ],
            id="path",
        ),
        pytest.param(
            [{"anonymous_controller_id": "1", "version": "7.4.162", "timezone": 3600}],
            id="not_a_string",
        ),
    ],
)
@pytest.mark.parametrize("firewall_policy_payload", [[FIREWALL_POLICY]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_firewall_policy_schedule_status_time_zone_fallback(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Without a usable controller time zone, Home Assistant's is used.

    20:00 UTC is 21:00 in Stockholm but noon in US/Pacific.
    """
    freezer.move_to("2026-01-15 20:00:00+00:00")
    await config_entry_factory()
    assert hass.states.get(SCHEDULE_STATUS_ENTITY).state == "inactive"


@pytest.mark.parametrize(
    ("firewall_policy_payload", "expected"),
    [
        pytest.param(
            [{**FIREWALL_POLICY, "enabled": False}], "disabled", id="disabled"
        ),
        pytest.param(
            [{**FIREWALL_POLICY, "schedule": {"mode": "ALWAYS"}}],
            "active",
            id="always",
        ),
        pytest.param(
            [{**FIREWALL_POLICY, "schedule": {"mode": "SUNRISE"}}],
            STATE_UNKNOWN,
            id="unknown_mode",
        ),
        pytest.param(
            [{k: v for k, v in FIREWALL_POLICY.items() if k != "schedule"}],
            STATE_UNKNOWN,
            id="no_schedule",
        ),
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_firewall_policy_schedule_status_by_policy(
    hass: HomeAssistant, expected: str
) -> None:
    """Disabled policies, always-on schedules and unknown modes."""
    assert hass.states.get(SCHEDULE_STATUS_ENTITY).state == expected


@pytest.mark.parametrize(
    "firewall_policy_payload",
    [
        pytest.param([{**FIREWALL_POLICY, "predefined": True}], id="predefined"),
        pytest.param([{**FIREWALL_POLICY, "name": ""}], id="unnamed"),
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_firewall_policy_schedule_status_unsupported(
    hass: HomeAssistant,
) -> None:
    """Predefined and unnamed policies get no status sensor."""
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 0


@pytest.mark.parametrize(
    "firewall_policy_payload", [[{**FIREWALL_POLICY, "schedule": {"mode": "ALWAYS"}}]]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_firewall_policy_schedule_status_follows_polling(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    config_entry_factory: ConfigEntryFactoryType,
    mock_requests: Callable[[str, str], None],
    firewall_policy_payload: list[dict[str, Any]],
) -> None:
    """A policy disabled on the controller shows as disabled after a poll."""
    await config_entry_factory()
    assert hass.states.get(SCHEDULE_STATUS_ENTITY).state == "active"

    firewall_policy_payload[0]["enabled"] = False
    aioclient_mock.clear_requests()
    mock_requests()

    freezer.tick(FIREWALL_POLICY_POLL_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(SCHEDULE_STATUS_ENTITY).state == "disabled"


@pytest.mark.parametrize("firewall_policy_payload", [[FIREWALL_POLICY]])
@pytest.mark.usefixtures("config_entry_setup")
async def test_firewall_policy_schedule_status_disabled_by_default(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """The status sensor is created disabled."""
    entry = entity_registry.async_get(SCHEDULE_STATUS_ENTITY)
    assert entry.disabled_by is RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(SCHEDULE_STATUS_ENTITY) is None


@pytest.mark.parametrize("firewall_policy_payload", [[FIREWALL_POLICY]])
@pytest.mark.freeze_time("2021-01-01 01:01:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_firewall_policy_schedule_status_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
    snapshot: SnapshotAssertion,
) -> None:
    """Validate the schedule status entity's registry entry and state."""
    with patch("homeassistant.components.unifi.PLATFORMS", [Platform.SENSOR]):
        config_entry = await config_entry_factory()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)
