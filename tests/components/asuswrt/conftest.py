"""Fixtures for Asuswrt component."""

from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

from aioasuswrt.asuswrt import AsusWrt as AsusWrtLegacy
from aioasuswrt.connection import TelnetConnection
from asusrouter import AsusRouter, AsusRouterError
from asusrouter.modules.clients import ARClientsSource
from asusrouter.modules.clock import ARClockField, ARClockSource
from asusrouter.modules.common.metrics import ARMetricType
from asusrouter.modules.led import ARLedField, ARLedSource
from asusrouter.modules.sysinfo import ARSysInfoSource, ARSysInfoType
from asusrouter.modules.system_status import ARSystemStatusSource, ARSystemType
from asusrouter.modules.temperature import ARTemperatureSource, ARTemperatureType
from asusrouter.modules.traffic import ARTrafficSource, ARTrafficType
import pytest

from .common import (
    ASUSWRT_BASE,
    HOST,
    MOCK_MACS,
    PROTOCOL_HTTP,
    PROTOCOL_SSH,
    ROUTER_MAC_ADDR,
    make_client,
    new_device,
)

ASUSWRT_HTTP_LIB = f"{ASUSWRT_BASE}.bridge.AsusRouter"
ASUSWRT_LEGACY_LIB = f"{ASUSWRT_BASE}.bridge.AsusWrtLegacy"

MOCK_BYTES_TOTAL = 60000000000, 50000000000
MOCK_BYTES_TOTAL_HTTP = dict(enumerate(MOCK_BYTES_TOTAL))
MOCK_CPU_USAGE = {
    "cpu1_usage": 0.1,
    "cpu2_usage": 0.2,
    "cpu3_usage": 0.3,
    "cpu4_usage": 0.4,
    "cpu5_usage": 0.5,
    "cpu6_usage": 0.6,
    "cpu7_usage": 0.7,
    "cpu8_usage": 0.8,
    "cpu_total_usage": 0.9,
}
MOCK_CURRENT_TRANSFER_RATES = 20000000, 10000000
MOCK_CURRENT_TRANSFER_RATES_HTTP = dict(enumerate(MOCK_CURRENT_TRANSFER_RATES))
# Mock of both rates and total bytes
MOCK_CURRENT_NETWORK = {
    "sensor_rx_rates": MOCK_CURRENT_TRANSFER_RATES[0] * 8,  # AR works with bits
    "sensor_tx_rates": MOCK_CURRENT_TRANSFER_RATES[1] * 8,  # AR works with bits
    "sensor_rx_bytes": MOCK_BYTES_TOTAL[0],
    "sensor_tx_bytes": MOCK_BYTES_TOTAL[1],
}
MOCK_LOAD_AVG_HTTP = {"load_avg_1": 1.1, "load_avg_5": 1.2, "load_avg_15": 1.3}
MOCK_LOAD_AVG = list(MOCK_LOAD_AVG_HTTP.values())
MOCK_SYSINFO = {
    "sensor_load_avg1": MOCK_LOAD_AVG[0],
    "sensor_load_avg5": MOCK_LOAD_AVG[1],
    "sensor_load_avg15": MOCK_LOAD_AVG[2],
}
MOCK_MEMORY_USAGE = {
    "mem_usage_perc": 52.4,
    "mem_total": 1048576,
    "mem_free": 393216,
    "mem_used": 655360,
}
MOCK_TEMPERATURES = {"2.4GHz": 40.2, "5.0GHz": 0, "CPU": 71.2}
MOCK_TEMPERATURES_HTTP = {
    **MOCK_TEMPERATURES,
    "5.0GHz_2": 40.3,
    "6.0GHz": 40.4,
    "6.0GHz_2": 40.5,
}
MOCK_UPTIME = {"last_boot": "2024-08-02T00:47:00+00:00", "uptime": 1625927}
MOCK_BOOTTIME = {
    "sensor_last_boot": datetime.fromisoformat(MOCK_UPTIME["last_boot"]),
    "sensor_uptime": MOCK_UPTIME["uptime"],
}

# Library data, in the format of the library
MOCK_DATA_TRAFFIC = {
    ARTrafficType.WAN: {
        ARMetricType.DOWNLOAD: MOCK_BYTES_TOTAL[0],
        ARMetricType.UPLOAD: MOCK_BYTES_TOTAL[1],
        # The library reports bits/s
        ARMetricType.DOWNLOAD_SPEED: MOCK_CURRENT_TRANSFER_RATES[0] * 8,
        ARMetricType.UPLOAD_SPEED: MOCK_CURRENT_TRANSFER_RATES[1] * 8,
    }
}
MOCK_DATA_SYSINFO = {
    ARSysInfoType.LOAD_AVERAGE: dict(zip((1, 5, 15), MOCK_LOAD_AVG, strict=True))
}
MOCK_DATA_SYSTEM_STATUS = {
    ROUTER_MAC_ADDR: {
        ARSystemType.CPU: {ARMetricType.USAGE: MOCK_CPU_USAGE["cpu_total_usage"]},
        **{
            ARSystemType(f"core_{core}"): {
                ARMetricType.USAGE: MOCK_CPU_USAGE[f"cpu{core}_usage"]
            }
            for core in range(1, 9)
        },
        ARSystemType.RAM: {
            ARMetricType.USAGE: MOCK_MEMORY_USAGE["mem_usage_perc"],
            # The library reports bytes
            ARMetricType.FREE: MOCK_MEMORY_USAGE["mem_free"] * 1024,
            ARMetricType.USED: MOCK_MEMORY_USAGE["mem_used"] * 1024,
            ARMetricType.TOTAL: MOCK_MEMORY_USAGE["mem_total"] * 1024,
        },
    }
}
MOCK_DATA_TEMPERATURE = {
    ARTemperatureType.RADIO_2G1: MOCK_TEMPERATURES_HTTP["2.4GHz"],
    ARTemperatureType.CPU: MOCK_TEMPERATURES_HTTP["CPU"],
    ARTemperatureType.RADIO_5G2: MOCK_TEMPERATURES_HTTP["5.0GHz_2"],
    ARTemperatureType.RADIO_6G1: MOCK_TEMPERATURES_HTTP["6.0GHz"],
    ARTemperatureType.RADIO_6G2: MOCK_TEMPERATURES_HTTP["6.0GHz_2"],
}
MOCK_DATA_CLOCK = {
    ARClockField.BOOTTIME: MOCK_BOOTTIME["sensor_last_boot"],
    ARClockField.UPTIME: MOCK_BOOTTIME["sensor_uptime"],
}


@pytest.fixture(name="patch_setup_entry")
def mock_controller_patch_setup_entry():
    """Mock setting up a config entry."""
    with patch(
        f"{ASUSWRT_BASE}.async_setup_entry", return_value=None
    ) as setup_entry_mock:
        yield setup_entry_mock


@pytest.fixture(name="mock_devices_legacy")
def mock_devices_legacy_fixture():
    """Mock a list of devices."""
    return {
        MOCK_MACS[0]: new_device(PROTOCOL_SSH, MOCK_MACS[0], "192.168.1.2", "Test"),
        MOCK_MACS[1]: new_device(PROTOCOL_SSH, MOCK_MACS[1], "192.168.1.3", "TestTwo"),
    }


@pytest.fixture(name="mock_devices_http")
def mock_devices_http_fixture():
    """Mock a list of AsusRouter client devices for HTTP backend."""
    return {
        MOCK_MACS[0]: new_device(
            PROTOCOL_HTTP, MOCK_MACS[0], "192.168.1.2", "Test", "node1"
        ),
        MOCK_MACS[1]: new_device(
            PROTOCOL_HTTP, MOCK_MACS[1], "192.168.1.3", "TestTwo", "node2"
        ),
        # Offline clients are not connected devices
        MOCK_MACS[4]: make_client(
            MOCK_MACS[4], "192.168.1.6", "TestOffline", "node1", online=False
        ),
    }


@pytest.fixture(name="mock_available_temps")
def mock_available_temps_fixture():
    """Mock a list of available temperature sensors."""
    return [True, False, True]


@pytest.fixture(name="connect_legacy")
def mock_controller_connect_legacy(mock_devices_legacy, mock_available_temps):
    """Mock a successful connection with legacy library."""
    with patch(ASUSWRT_LEGACY_LIB, spec=AsusWrtLegacy) as service_mock:
        service_mock.return_value.connection = Mock(spec=TelnetConnection)
        service_mock.return_value.is_connected = True
        service_mock.return_value.async_get_nvram.return_value = {
            "label_mac": ROUTER_MAC_ADDR,
            "model": "abcd",
            "firmver": "efg",
            "buildno": "123",
        }
        service_mock.return_value.async_get_connected_devices.return_value = (
            mock_devices_legacy
        )
        service_mock.return_value.async_get_bytes_total.return_value = MOCK_BYTES_TOTAL
        service_mock.return_value.async_get_current_transfer_rates.return_value = (
            MOCK_CURRENT_TRANSFER_RATES
        )
        service_mock.return_value.async_get_loadavg.return_value = MOCK_LOAD_AVG
        service_mock.return_value.async_get_temperature.return_value = MOCK_TEMPERATURES
        service_mock.return_value.async_find_temperature_commands.return_value = (
            mock_available_temps
        )
        yield service_mock


@pytest.fixture(name="connect_legacy_sens_fail")
def mock_controller_connect_legacy_sens_fail(connect_legacy):
    """Mock a successful connection using legacy library with sensors fail."""
    connect_legacy.return_value.async_get_nvram.side_effect = OSError
    connect_legacy.return_value.async_get_connected_devices.side_effect = OSError
    connect_legacy.return_value.async_get_bytes_total.side_effect = OSError
    connect_legacy.return_value.async_get_current_transfer_rates.side_effect = OSError
    connect_legacy.return_value.async_get_loadavg.side_effect = OSError
    connect_legacy.return_value.async_get_temperature.side_effect = OSError
    connect_legacy.return_value.async_find_temperature_commands.return_value = [
        True,
        True,
        True,
    ]


@pytest.fixture(name="connect_http")
def mock_controller_connect_http(mock_devices_http):
    """Mock a successful connection with http library."""
    with patch(ASUSWRT_HTTP_LIB, spec_set=AsusRouter) as service_mock:
        instance = service_mock.return_value

        # Simulate connection status
        instance.connected = True

        # Set the webpanel address
        instance.webpanel = f"http://{HOST}:80"

        # Identity
        instance.async_connect.return_value = True
        instance.description = MagicMock(
            mac=ROUTER_MAC_ADDR,
            model="FAKE_MODEL",
            model_original=None,
            firmware="FAKE_FIRMWARE",
            serial=None,
        )
        instance.description.aimesh.get.return_value = None

        # Data fetches via async_fetch_data
        data = {
            ARClientsSource: mock_devices_http,
            ARTrafficSource: MOCK_DATA_TRAFFIC,
            ARSysInfoSource: MOCK_DATA_SYSINFO,
            ARTemperatureSource: MOCK_DATA_TEMPERATURE,
            ARSystemStatusSource: MOCK_DATA_SYSTEM_STATUS,
            ARClockSource: MOCK_DATA_CLOCK,
            # Routers without LED control report no state
            ARLedSource: {},
        }
        instance.async_fetch_data.side_effect = lambda source, *args, **kwargs: {
            source: data[type(source)]
        }
        instance.async_run_action.return_value = True

        yield service_mock


def make_async_fetch_data_side_effect(fail_types=None):
    """Return a side effect for async_fetch_data that fails for source types."""
    fail_types = set(fail_types or [])

    # Other sources return no data
    def side_effect(source, *args, **kwargs):
        if type(source) in fail_types:
            raise AsusRouterError(f"{source} unavailable")

    return side_effect


@pytest.fixture(name="connect_http_led")
def mock_controller_connect_http_led(connect_http):
    """Mock a successful connection with http library to a router with LEDs."""
    fetch_data = connect_http.return_value.async_fetch_data.side_effect

    def side_effect(source, *args, **kwargs):
        if isinstance(source, ARLedSource):
            return {source: {ARLedField.STATE: True}}
        return fetch_data(source, *args, **kwargs)

    connect_http.return_value.async_fetch_data.side_effect = side_effect
    return connect_http


@pytest.fixture(name="connect_http_sens_fail")
def mock_controller_connect_http_sens_fail(connect_http):
    """Universal fixture to fail specified source types."""

    def _set_fail_types(fail_types):
        connect_http.return_value.async_fetch_data.side_effect = (
            make_async_fetch_data_side_effect(fail_types)
        )
        return connect_http

    return _set_fail_types


@pytest.fixture(name="connect_http_sens_detect")
def mock_controller_connect_http_sens_detect():
    """Mock a successful sensor detection using http library."""

    async def _get_sensors_side_effect(method):
        return {
            "_get_temperatures": list(MOCK_TEMPERATURES_HTTP),
            "_get_cpu_usage_fresh": list(MOCK_CPU_USAGE),
            "_get_load_avg": list(MOCK_SYSINFO),
        }.get(method.__name__, [])

    with patch(
        f"{ASUSWRT_BASE}.bridge.AsusWrtHttpBridge._get_sensors",
        side_effect=_get_sensors_side_effect,
    ) as mock_sens_detect:
        yield mock_sens_detect
