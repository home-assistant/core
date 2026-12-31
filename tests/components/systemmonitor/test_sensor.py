"""Test System Monitor sensor."""

from datetime import timedelta
import socket
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
from psutil import POWER_TIME_UNLIMITED
from psutil._ntuples import sdiskpart, sdiskusage, sfan, shwtemp, snetio, snicaddr
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.components.systemmonitor.const import DOMAIN
from homeassistant.components.systemmonitor.coordinator import VirtualMemory
from homeassistant.components.systemmonitor.sensor import get_cpu_icon
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import MockProcess


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_ip_addresses_missing_during_initial_setup(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Missing initial IP address data must not abort sensor setup."""
    interfaces = mock_psutil.net_if_addrs.return_value
    mock_psutil.net_if_addrs.side_effect = [{}, interfaces]

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.system_monitor_ipv4_address_eth0") is None
    memory_sensor = hass.states.get("sensor.system_monitor_memory_free")
    assert memory_sensor is not None
    assert memory_sensor.state == "40.0"

    # The network interfaces are added when they are read
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    ipv4_sensor = hass.states.get("sensor.system_monitor_ipv4_address_eth0")
    assert ipv4_sensor is not None
    assert ipv4_sensor.state == "192.168.1.1"


@pytest.mark.freeze_time("2024-02-24 15:00:00", tz_offset=0)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensor."""
    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={
            "binary_sensor": {"process": ["python3", "pip"]},
            "resources": [
                "disk_use_percent_/",
                "disk_use_percent_/home/notexist/",
                "memory_free_",
                "network_out_eth0",
                "process_python3",
            ],
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    memory_sensor = hass.states.get("sensor.system_monitor_memory_free")
    assert memory_sensor is not None
    assert memory_sensor.state == "40.0"
    assert memory_sensor.attributes == {
        "state_class": "measurement",
        "unit_of_measurement": "MiB",
        "device_class": "data_size",
        "friendly_name": "System Monitor Memory free",
    }

    for entity in er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    ):
        if entity.domain == SENSOR_DOMAIN and "pressure" not in entity.entity_id:
            state = hass.states.get(entity.entity_id)
            assert state.state == snapshot(name=f"{entity.entity_id} - state")
            assert state.attributes == snapshot(name=f"{entity.entity_id} - attributes")

    # Check PSI sensors explicitly as snapshots are not effective for them
    # Check CPU pressure
    state = hass.states.get("sensor.system_monitor_cpu_pressure_some_10s_average")
    assert state.state == "1.1"
    state = hass.states.get("sensor.system_monitor_cpu_pressure_some_60s_average")
    assert state.state == "2.2"
    state = hass.states.get("sensor.system_monitor_cpu_pressure_some_300s_average")
    assert state.state == "3.3"
    state = hass.states.get("sensor.system_monitor_cpu_pressure_some_total")
    assert state.state == "12345"
    assert state.attributes["device_class"] == SensorDeviceClass.DURATION

    # Check Memory pressure some
    state = hass.states.get("sensor.system_monitor_memory_pressure_some_10s_average")
    assert state.state == "4.4"
    state = hass.states.get("sensor.system_monitor_memory_pressure_some_60s_average")
    assert state.state == "5.5"
    state = hass.states.get("sensor.system_monitor_memory_pressure_some_300s_average")
    assert state.state == "6.6"
    state = hass.states.get("sensor.system_monitor_memory_pressure_some_total")
    assert state.state == "54321"
    assert state.attributes["device_class"] == SensorDeviceClass.DURATION

    # Check Memory pressure full
    state = hass.states.get("sensor.system_monitor_memory_pressure_full_10s_average")
    assert state.state == "0.4"
    state = hass.states.get("sensor.system_monitor_memory_pressure_full_60s_average")
    assert state.state == "0.5"
    state = hass.states.get("sensor.system_monitor_memory_pressure_full_300s_average")
    assert state.state == "0.6"
    state = hass.states.get("sensor.system_monitor_memory_pressure_full_total")
    assert state.state == "432"
    assert state.attributes["device_class"] == SensorDeviceClass.DURATION

    # Check IO pressure some
    state = hass.states.get("sensor.system_monitor_io_pressure_some_10s_average")
    assert state.state == "7.7"
    state = hass.states.get("sensor.system_monitor_io_pressure_some_60s_average")
    assert state.state == "8.8"
    state = hass.states.get("sensor.system_monitor_io_pressure_some_300s_average")
    assert state.state == "9.9"
    state = hass.states.get("sensor.system_monitor_io_pressure_some_total")
    assert state.state == "67890"
    assert state.attributes["device_class"] == SensorDeviceClass.DURATION

    # Check IO pressure full
    state = hass.states.get("sensor.system_monitor_io_pressure_full_10s_average")
    assert state.state == "0.7"
    state = hass.states.get("sensor.system_monitor_io_pressure_full_60s_average")
    assert state.state == "0.8"
    state = hass.states.get("sensor.system_monitor_io_pressure_full_300s_average")
    assert state.state == "0.9"
    state = hass.states.get("sensor.system_monitor_io_pressure_full_total")
    assert state.state == "789"
    assert state.attributes["device_class"] == SensorDeviceClass.DURATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_process_sensor_not_loaded(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the process sensor is not loaded once migrated."""
    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={
            "binary_sensor": {"process": ["python3", "pip"]},
            "resources": [
                "disk_use_percent_/",
                "disk_use_percent_/home/notexist/",
                "memory_free_",
                "network_out_eth0",
                "process_python3",
            ],
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    process_sensor = hass.states.get("sensor.system_monitor_process_python3")
    assert process_sensor is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_not_loading_veth_networks(
    hass: HomeAssistant,
    mock_added_config_entry: ConfigEntry,
) -> None:
    """Test the sensor."""
    network_sensor_1 = hass.states.get("sensor.system_monitor_network_out_eth1")
    network_sensor_2 = hass.states.get(
        "sensor.sensor.system_monitor_network_out_vethxyzxyz"
    )
    assert network_sensor_1 is not None
    assert network_sensor_1.state == "200.0"
    assert network_sensor_2 is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_icon(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor icon for 32bit/64bit system."""

    get_cpu_icon.cache_clear()
    with patch("sys.maxsize", 2**32):
        assert get_cpu_icon() == "mdi:cpu-32-bit"
    get_cpu_icon.cache_clear()
    with patch("sys.maxsize", 2**64):
        assert get_cpu_icon() == "mdi:cpu-64-bit"


async def test_sensor_updating(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor."""
    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={
            "binary_sensor": {"process": ["python3", "pip"]},
            "resources": [
                "disk_use_percent_/",
                "disk_use_percent_/home/notexist/",
                "memory_free_",
                "network_out_eth0",
                "process_python3",
            ],
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    memory_sensor = hass.states.get("sensor.system_monitor_memory_free")
    assert memory_sensor is not None
    assert memory_sensor.state == "40.0"

    mock_psutil.virtual_memory.side_effect = Exception("Failed to update")
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    memory_sensor = hass.states.get("sensor.system_monitor_memory_free")
    assert memory_sensor is not None
    assert memory_sensor.state == STATE_UNAVAILABLE

    mock_psutil.virtual_memory.side_effect = None
    mock_psutil.virtual_memory.return_value = VirtualMemory(
        100 * 1024**2,
        25 * 1024**2,
        25.0,
        60 * 1024**2,
        30 * 1024**2,
    )
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    memory_sensor = hass.states.get("sensor.system_monitor_memory_free")
    assert memory_sensor is not None
    assert memory_sensor.state == "25.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_network_sensors(
    freezer: FrozenDateTimeFactory,
    hass: HomeAssistant,
    mock_added_config_entry: ConfigEntry,
    mock_psutil: Mock,
) -> None:
    """Test process not exist failure."""
    network_out_sensor = hass.states.get("sensor.system_monitor_network_out_eth1")
    packets_out_sensor = hass.states.get("sensor.system_monitor_packets_out_eth1")
    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )

    assert network_out_sensor is not None
    assert packets_out_sensor is not None
    assert throughput_network_out_sensor is not None
    assert network_out_sensor.state == "200.0"
    assert packets_out_sensor.state == "150"
    assert throughput_network_out_sensor.state == STATE_UNKNOWN

    mock_psutil.net_io_counters.return_value = {
        "eth0": snetio(200 * 1024**2, 200 * 1024**2, 100, 100, 0, 0, 0, 0),
        "eth1": snetio(400 * 1024**2, 400 * 1024**2, 300, 300, 0, 0, 0, 0),
    }

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    network_out_sensor = hass.states.get("sensor.system_monitor_network_out_eth1")
    packets_out_sensor = hass.states.get("sensor.system_monitor_packets_out_eth1")
    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )

    assert network_out_sensor is not None
    assert packets_out_sensor is not None
    assert throughput_network_out_sensor is not None
    assert network_out_sensor.state == "400.0"
    assert packets_out_sensor.state == "300"
    assert float(throughput_network_out_sensor.state) == pytest.approx(3.493, rel=0.1)

    # An idle interface (counter unchanged) has a throughput of 0, not unknown
    mock_psutil.net_io_counters.return_value = {
        "eth0": snetio(300 * 1024**2, 300 * 1024**2, 150, 150, 0, 0, 0, 0),
        "eth1": snetio(400 * 1024**2, 400 * 1024**2, 300, 300, 0, 0, 0, 0),
    }
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )
    assert throughput_network_out_sensor is not None
    assert float(throughput_network_out_sensor.state) == 0.0

    # A counter that drops (e.g. interface reset) to exactly 0 gives unknown once
    mock_psutil.net_io_counters.return_value = {
        "eth0": snetio(301 * 1024**2, 301 * 1024**2, 150, 150, 0, 0, 0, 0),
        "eth1": snetio(0, 0, 300, 300, 0, 0, 0, 0),
    }
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )
    assert throughput_network_out_sensor is not None
    assert throughput_network_out_sensor.state == STATE_UNKNOWN

    # A counter that stays at exactly 0 is reported as 0, also when none of the
    # coordinator data changed since the previous update
    mock_psutil.net_io_counters.return_value = {
        "eth0": snetio(301 * 1024**2, 301 * 1024**2, 150, 150, 0, 0, 0, 0),
        "eth1": snetio(0, 0, 300, 300, 0, 0, 0, 0),
    }
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )
    assert throughput_network_out_sensor is not None
    assert float(throughput_network_out_sensor.state) == 0.0

    # Growth from a counter of 0 is reported as a rate
    mock_psutil.net_io_counters.return_value = {
        "eth0": snetio(301 * 1024**2, 301 * 1024**2, 150, 150, 0, 0, 0, 0),
        "eth1": snetio(60 * 1000**2, 60 * 1000**2, 300, 300, 0, 0, 0, 0),
    }
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )
    assert throughput_network_out_sensor is not None
    assert float(throughput_network_out_sensor.state) == pytest.approx(1.0)

    # Counters that stop growing give 0 again, even though the coordinator data
    # is identical to the previous update
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )
    assert throughput_network_out_sensor is not None
    assert float(throughput_network_out_sensor.state) == 0.0

    mock_psutil.net_io_counters.return_value = {
        "eth0": snetio(100 * 1024**2, 100 * 1024**2, 50, 50, 0, 0, 0, 0),
    }
    mock_psutil.net_if_addrs.return_value = {
        "eth0": [
            snicaddr(
                socket.AF_INET,
                "192.168.1.1",
                "255.255.255.0",
                "255.255.255.255",
                None,
            )
        ],
    }

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    network_out_sensor = hass.states.get("sensor.system_monitor_network_out_eth1")
    packets_out_sensor = hass.states.get("sensor.system_monitor_packets_out_eth1")
    throughput_network_out_sensor = hass.states.get(
        "sensor.system_monitor_network_throughput_out_eth1"
    )

    assert network_out_sensor is not None
    assert packets_out_sensor is not None
    assert throughput_network_out_sensor is not None
    assert network_out_sensor.state == STATE_UNAVAILABLE
    assert packets_out_sensor.state == STATE_UNAVAILABLE
    assert throughput_network_out_sensor.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_missing_cpu_temperature(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the sensor when temperature missing."""
    mock_psutil.sensors_temperatures.return_value = {
        "not_exist": [shwtemp("not_exist", 50.0, 60.0, 70.0)]
    }
    mock_psutil.sensors_temperatures.return_value = {
        "not_exist": [shwtemp("not_exist", 50.0, 60.0, 70.0)]
    }
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # assert "Cannot read CPU / processor temperature information" in caplog.text
    temp_sensor = hass.states.get("sensor.system_monitor_processor_temperature")
    assert temp_sensor is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_processor_temperature(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the disk failures."""

    with patch("sys.platform", "linux"):
        mock_psutil.sensors_temperatures.return_value = {
            "cpu0-thermal": [shwtemp("cpu0-thermal", 50.0, 60.0, 70.0)]
        }
        mock_psutil.sensors_temperatures.side_effect = None
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        temp_entity = hass.states.get("sensor.system_monitor_processor_temperature")
        assert temp_entity.state == "50.0"
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with patch("sys.platform", "darwin"):
        mock_psutil.sensors_temperatures.return_value = {
            "cpu0-thermal": [shwtemp("cpu0-thermal", 50.0, 60.0, 70.0)]
        }
        mock_psutil.sensors_temperatures.side_effect = None
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        temp_entity = hass.states.get("sensor.system_monitor_processor_temperature")
        assert temp_entity.state == "50.0"
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_exception_handling_disk_sensor(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_added_config_entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor."""
    disk_sensor = hass.states.get("sensor.system_monitor_disk_free")
    assert disk_sensor is not None
    assert disk_sensor.state == "200.0"  # GiB

    mock_psutil.disk_usage.return_value = None
    mock_psutil.disk_usage.side_effect = OSError("Could not update /")

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "OS error for /" in caplog.text

    disk_sensor = hass.states.get("sensor.system_monitor_disk_free")
    assert disk_sensor is not None
    assert disk_sensor.state == STATE_UNAVAILABLE

    mock_psutil.disk_usage.return_value = None
    mock_psutil.disk_usage.side_effect = PermissionError("No access to /")

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "OS error for /" in caplog.text

    disk_sensor = hass.states.get("sensor.system_monitor_disk_free")
    assert disk_sensor is not None
    assert disk_sensor.state == STATE_UNAVAILABLE

    mock_psutil.disk_usage.return_value = sdiskusage(
        500 * 1024**3, 350 * 1024**3, 150 * 1024**3, 70.0
    )
    mock_psutil.disk_usage.side_effect = None

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    disk_sensor = hass.states.get("sensor.system_monitor_disk_free")
    assert disk_sensor is not None
    assert disk_sensor.state == "150.0"
    assert disk_sensor.attributes["unit_of_measurement"] == "GiB"

    disk_sensor = hass.states.get("sensor.system_monitor_disk_usage")
    assert disk_sensor is not None
    assert disk_sensor.state == "70.0"
    assert disk_sensor.attributes["unit_of_measurement"] == "%"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            OSError("Could not update /"),
            "OS error for /, error Could not update /",
            id="os_error",
        ),
        pytest.param(
            PermissionError("No access to /"),
            "No permission to access /, error No access to /",
            id="permission_error",
        ),
    ],
)
async def test_disk_error_logged_once(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_added_config_entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    error: OSError,
    message: str,
) -> None:
    """Test a disk error is logged once and the recovery is logged once."""
    usage = mock_psutil.disk_usage.return_value
    mock_psutil.disk_usage.side_effect = error

    for _ in range(3):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [(record.levelname, record.getMessage()) for record in caplog.records].count(
        ("INFO", message)
    ) == 1
    disk_sensor = hass.states.get("sensor.system_monitor_disk_free")
    assert disk_sensor is not None
    assert disk_sensor.state == STATE_UNAVAILABLE

    mock_psutil.disk_usage.side_effect = None
    mock_psutil.disk_usage.return_value = usage

    for _ in range(2):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [record.getMessage() for record in caplog.records].count(
        "Disk / is available again"
    ) == 1
    disk_sensor = hass.states.get("sensor.system_monitor_disk_free")
    assert disk_sensor is not None
    assert disk_sensor.state == "200.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2024-02-24 15:00:00", tz_offset=0)
async def test_exception_handling_battery_sensor(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the battery sensors recover after a permission error."""
    mock_psutil.sensors_battery.side_effect = PermissionError(
        "[Errno 13] Permission denied: '/sys/class/power_supply'"
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (temp_entity := hass.states.get("sensor.system_monitor_battery"))
    assert temp_entity.state == STATE_UNAVAILABLE
    assert (temp_entity := hass.states.get("sensor.system_monitor_battery_empty"))
    assert temp_entity.state == STATE_UNAVAILABLE

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        record.levelname
        for record in caplog.records
        if record.getMessage().startswith("OS error when accessing battery sensors")
    ] == ["INFO"]

    mock_psutil.sensors_battery.side_effect = None
    for _ in range(2):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [(record.levelname, record.getMessage()) for record in caplog.records].count(
        ("INFO", "Battery sensors are available again")
    ) == 1

    assert (temp_entity := hass.states.get("sensor.system_monitor_battery"))
    assert temp_entity.state == "93"
    assert (temp_entity := hass.states.get("sensor.system_monitor_battery_empty"))
    assert temp_entity.state == "2024-02-24T19:40:00+00:00"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_recovery_not_logged_without_battery(
    hass: HomeAssistant,
    mock_psutil: Mock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no recovery is logged when the battery is gone after an error."""
    mock_psutil.sensors_battery.side_effect = PermissionError("No access")
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_psutil.sensors_battery.side_effect = None
    mock_psutil.sensors_battery.return_value = None
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Battery sensors are available again" not in caplog.text


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cpu_percentage_is_zero_returns_unknown(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_added_config_entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor."""
    cpu_sensor = hass.states.get("sensor.system_monitor_processor_use")
    assert cpu_sensor is not None
    assert cpu_sensor.state == "10"

    mock_psutil.cpu_percent.return_value = 0.0

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    cpu_sensor = hass.states.get("sensor.system_monitor_processor_use")
    assert cpu_sensor is not None
    assert cpu_sensor.state == STATE_UNKNOWN

    mock_psutil.cpu_percent.return_value = 15.0

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    cpu_sensor = hass.states.get("sensor.system_monitor_processor_use")
    assert cpu_sensor is not None
    assert cpu_sensor.state == "15"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_python3_num_fds(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test python3 open file descriptors sensor."""
    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={
            "binary_sensor": {"process": ["python3", "pip"]},
            "resources": [
                "disk_use_percent_/",
                "disk_use_percent_/home/notexist/",
                "memory_free_",
                "network_out_eth0",
                "process_num_fds_python3",
            ],
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    num_fds_sensor = hass.states.get(
        "sensor.system_monitor_open_file_descriptors_python3"
    )
    assert num_fds_sensor is not None
    assert num_fds_sensor.state == "42"
    assert num_fds_sensor.attributes == {
        "state_class": "measurement",
        "friendly_name": "System Monitor Open file descriptors python3",
    }

    _process = MockProcess("python3", num_fds=5)
    assert _process.num_fds() == 5
    mock_psutil.process_iter.return_value = [_process]

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    num_fds_sensor = hass.states.get(
        "sensor.system_monitor_open_file_descriptors_python3"
    )
    assert num_fds_sensor is not None
    assert num_fds_sensor.state == "5"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_python3_num_fds_os_error(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test python3 open file descriptors sensor handles OSError gracefully."""
    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={
            "binary_sensor": {"process": ["python3", "pip"]},
            "resources": [
                "process_num_fds_python3",
            ],
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    num_fds_sensor = hass.states.get(
        "sensor.system_monitor_open_file_descriptors_python3"
    )
    assert num_fds_sensor is not None
    assert num_fds_sensor.state == "42"

    _process = MockProcess("python3", raise_os_error=True)
    mock_psutil.process_iter.return_value = [_process]

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Sensor should still exist but have no data (unavailable or previous value)
    num_fds_sensor = hass.states.get(
        "sensor.system_monitor_open_file_descriptors_python3"
    )
    assert num_fds_sensor is not None
    assert num_fds_sensor.state == STATE_UNKNOWN
    # Check that warning was logged
    assert "OS error getting file descriptor count for process 1" in caplog.text


async def test_remove_obsolete_entities(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_added_config_entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we remove sensors that are not actual and disabled."""
    cpu_sensor = hass.states.get("sensor.system_monitor_processor_use")
    assert cpu_sensor is None
    cpu_sensor_entity = entity_registry.async_get("sensor.system_monitor_processor_use")
    assert cpu_sensor_entity.disabled is True

    assert (
        len(
            entity_registry.entities.get_entries_for_config_entry_id(
                mock_added_config_entry.entry_id
            )
        )
        == 64
    )

    entity_registry.async_update_entity(
        "sensor.system_monitor_processor_use", disabled_by=None
    )
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Fake an entity which should be removed as not supported and disabled
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "network_out_veth12345",
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
        config_entry=mock_added_config_entry,
        has_entity_name=True,
        device_id=cpu_sensor_entity.device_id,
        translation_key="network_out",
        suggested_object_id="systemmonitor_network_out_veth12345",
    )
    # Fake an entity which should not be removed as not supported but not disabled
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "network_out_veth54321",
        disabled_by=None,
        config_entry=mock_added_config_entry,
        has_entity_name=True,
        device_id=cpu_sensor_entity.device_id,
        translation_key="network_out",
        suggested_object_id="systemmonitor_network_out_veth54321",
    )
    await hass.config_entries.async_reload(mock_added_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        len(
            entity_registry.entities.get_entries_for_config_entry_id(
                mock_added_config_entry.entry_id
            )
        )
        == 65
    )

    assert (
        entity_registry.async_get("sensor.systemmonitor_network_out_veth12345") is None
    )
    assert (
        entity_registry.async_get("sensor.systemmonitor_network_out_veth54321")
        is not None
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_no_duplicate_disk_entities(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the sensor."""
    mock_psutil.disk_usage.return_value = sdiskusage(
        500 * 1024**3, 300 * 1024**3, 200 * 1024**3, 60.0
    )
    mock_psutil.disk_partitions.return_value = [
        sdiskpart("test", "/", "ext4", ""),
        sdiskpart("test2", "/media/share", "ext4", ""),
        sdiskpart("test3", "/incorrect", "", ""),
        sdiskpart("test4", "/media/frigate", "ext4", ""),
        sdiskpart("test4", "/media/FRIGATE", "ext4", ""),
        sdiskpart("hosts", "/etc/hosts", "bind", ""),
        sdiskpart("proc", "/proc/run", "proc", ""),
    ]

    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={
            "binary_sensor": {"process": ["python3", "pip"]},
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    disk_sensor = hass.states.get("sensor.system_monitor_disk_usage_media_frigate")
    assert disk_sensor is not None
    assert disk_sensor.state == "60.0"

    assert "Platform systemmonitor does not generate unique IDs." not in caplog.text


@pytest.mark.parametrize(
    ("psutil_attr", "exception", "entity_id"),
    [
        (
            "sensors_fans",
            AttributeError,
            "sensor.system_monitor_cpu_fan_fan_speed",
        ),
        (
            "sensors_temperatures",
            AttributeError,
            "sensor.system_monitor_processor_temperature",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_with_param_exception(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_psutil: Mock,
    psutil_attr: str,
    exception: Exception,
    entity_id: str,
) -> None:
    """Test the sensor."""
    setattr(mock_psutil, psutil_attr, Mock(side_effect=exception))
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_fan_speed_sensor_unavailable_when_fan_removed(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_added_config_entry: ConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the fan speed sensor is unavailable while the fan is removed."""
    entity_id = "sensor.system_monitor_cpu_fan_fan_speed"
    assert (state := hass.states.get(entity_id))
    assert state.state == "1200"

    mock_psutil.sensors_fans.return_value = {"asus": [sfan("another-fan", 1300)]}
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE

    mock_psutil.sensors_fans.return_value = {
        "asus": [sfan("cpu-fan", 1250), sfan("another-fan", 1300)]
    }
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == "1250"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(None, id="no_battery"),
        pytest.param(FileNotFoundError, id="no_power_supply_class"),
        pytest.param(AttributeError, id="not_supported"),
    ],
)
async def test_battery_sensors_not_loaded_without_battery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_psutil: Mock,
    side_effect: type[Exception] | None,
) -> None:
    """Test the battery sensors are not created when the host has no battery."""
    mock_psutil.sensors_battery.return_value = None
    mock_psutil.sensors_battery.side_effect = side_effect
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.system_monitor_processor_use")
    assert hass.states.get("sensor.system_monitor_battery") is None
    assert hass.states.get("sensor.system_monitor_battery_empty") is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_empty_unknown_without_estimate(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the battery empty sensor is unknown when psutil has no estimate."""
    mock_psutil.sensors_battery.return_value = (
        mock_psutil.sensors_battery.return_value._replace(
            secsleft=POWER_TIME_UNLIMITED, power_plugged=True
        )
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    battery_empty_sensor = hass.states.get("sensor.system_monitor_battery_empty")
    assert battery_empty_sensor is not None
    assert battery_empty_sensor.state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_psi_sensor_unavailable(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the PSI sensor when data is unavailable."""
    mock_config_entry = MockConfigEntry(
        title="System Monitor",
        domain=DOMAIN,
        data={},
        options={},
    )

    with patch(
        "homeassistant.components.systemmonitor.coordinator.get_all_pressure_info",
        return_value={},
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get("sensor.system_monitor_cpu_pressure_some_10s_average")
        assert state.state == STATE_UNKNOWN
        state = hass.states.get(
            "sensor.system_monitor_memory_pressure_full_60s_average"
        )
        assert state.state == STATE_UNKNOWN
        state = hass.states.get("sensor.system_monitor_io_pressure_some_total")
        assert state.state == STATE_UNKNOWN


async def test_dynamic_network_interface_recovery(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test previously enabled network sensors recover when interface appears."""
    entry = MockConfigEntry(title="System Monitor", domain=DOMAIN, data={}, options={})
    entry.add_to_hass(hass)

    ppp0_in = entity_registry.async_get_or_create(
        SENSOR_DOMAIN, DOMAIN, "network_in_ppp0", config_entry=entry
    )
    ppp0_ip = entity_registry.async_get_or_create(
        SENSOR_DOMAIN, DOMAIN, "ipv4_address_ppp0", config_entry=entry
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ppp0_in.entity_id) is None
    assert hass.states.get(ppp0_ip.entity_id) is None

    # ppp0 connects alongside a new tun0 interface
    mock_psutil.net_io_counters.return_value["ppp0"] = snetio(
        50 * 1024**2, 100 * 1024**2, 25, 50, 0, 0, 0, 0
    )
    mock_psutil.net_io_counters.return_value["tun0"] = snetio(
        10 * 1024**2, 10 * 1024**2, 5, 5, 0, 0, 0, 0
    )
    mock_psutil.net_if_addrs.return_value["ppp0"] = [
        snicaddr(socket.AF_INET, "192.0.2.10", "255.255.255.0", "192.0.2.255", None)
    ]
    mock_psutil.net_if_addrs.return_value["tun0"] = [
        snicaddr(socket.AF_INET, "198.51.100.2", "255.255.255.0", None, None)
    ]
    # Docker creates a bridge with a new name for each network
    mock_psutil.net_if_addrs.return_value["br-0123456789ab"] = [
        snicaddr(socket.AF_INET, "172.18.0.1", "255.255.0.0", None, None)
    ]
    mock_psutil.net_if_addrs.return_value["br-lan"] = [
        snicaddr(socket.AF_INET, "192.168.1.1", "255.255.255.0", None, None)
    ]

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ppp0_in.entity_id).state == "100.0"
    assert hass.states.get(ppp0_ip.entity_id).state == "192.0.2.10"
    # A new interface gets entities, disabled by default
    tun0_in = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "network_in_tun0"
    )
    assert tun0_in is not None
    assert entity_registry.async_get(tun0_in).disabled
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, "ipv4_address_br_0123456789ab"
        )
        is None
    )
    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "ipv4_address_br_lan"
    )


async def test_network_interface_removed(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabled entities are removed and enabled kept when an interface is gone."""
    entry = MockConfigEntry(title="System Monitor", domain=DOMAIN, data={}, options={})
    entry.add_to_hass(hass)
    eth1_in = entity_registry.async_get_or_create(
        SENSOR_DOMAIN, DOMAIN, "network_in_eth1", config_entry=entry
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(eth1_in.entity_id).state == "200.0"
    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "network_out_eth1"
    )

    counters = mock_psutil.net_io_counters.return_value
    addresses = mock_psutil.net_if_addrs.return_value
    mock_psutil.net_io_counters.return_value = {
        name: value for name, value in counters.items() if name != "eth1"
    }
    mock_psutil.net_if_addrs.return_value = {
        name: value for name, value in addresses.items() if name != "eth1"
    }
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(eth1_in.entity_id).state == STATE_UNAVAILABLE
    assert (
        entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, "network_out_eth1")
        is None
    )

    mock_psutil.net_io_counters.return_value = counters
    mock_psutil.net_if_addrs.return_value = addresses
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(eth1_in.entity_id).state == "200.0"
    eth1_out = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "network_out_eth1"
    )
    assert eth1_out is not None
    assert entity_registry.async_get(eth1_out).disabled


async def test_disk_added_and_removed(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disk entities are added and removed when a disk is mounted and unmounted."""
    entry = MockConfigEntry(title="System Monitor", domain=DOMAIN, data={}, options={})
    entry.add_to_hass(hass)
    share_free = entity_registry.async_get_or_create(
        SENSOR_DOMAIN, DOMAIN, "disk_free_media_share", config_entry=entry
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(share_free.entity_id).state == "200.0"
    assert (
        entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, "disk_use_media_usb")
        is None
    )

    partitions = mock_psutil.disk_partitions.return_value
    mock_psutil.disk_partitions.return_value = [
        *partitions,
        sdiskpart("usb", "/media/usb", "ext4", ""),
    ]
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    usb_use = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "disk_use_media_usb"
    )
    assert usb_use is not None
    assert entity_registry.async_get(usb_use).disabled

    mock_psutil.disk_partitions.return_value = [
        partition for partition in partitions if partition.mountpoint != "/media/share"
    ]
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, "disk_use_media_usb")
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, "disk_use_media_share"
        )
        is None
    )
    assert hass.states.get(share_free.entity_id).state == STATE_UNAVAILABLE


async def test_disk_mounted_again_with_other_type(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a disk is added when a skipped mount is replaced at the same path."""
    partitions = mock_psutil.disk_partitions.return_value
    mock_psutil.disk_partitions.return_value = [
        *partitions,
        sdiskpart("tmpfs", "/media/usb", "tmpfs", ""),
    ]
    entry = MockConfigEntry(title="System Monitor", domain=DOMAIN, data={}, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, "disk_use_media_usb")
        is None
    )

    mock_psutil.disk_partitions.return_value = [
        *partitions,
        sdiskpart("usb", "/media/usb", "ext4", ""),
    ]
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "disk_use_media_usb"
    )


async def test_disk_removed_keeps_shared_unique_id(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a removed disk keeps the entity another disk with the same unique ID uses."""
    partitions = mock_psutil.disk_partitions.return_value
    mock_psutil.disk_partitions.return_value = [
        *partitions,
        sdiskpart("test4", "/media/frigate", "ext4", ""),
        sdiskpart("test4", "/media/FRIGATE", "ext4", ""),
    ]
    entry = MockConfigEntry(title="System Monitor", domain=DOMAIN, data={}, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "disk_use_media_frigate"
    )

    mock_psutil.disk_partitions.return_value = [
        *partitions,
        sdiskpart("test4", "/media/frigate", "ext4", ""),
    ]
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "disk_use_media_frigate"
    )


@pytest.mark.usefixtures("mock_psutil", "mock_os")
async def test_legacy_disk_with_underscore_in_path(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test legacy disk resources with an underscore in the path."""
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "binary_sensor": {"process": []},
            "resources": [
                "disk_free_/media/my_disk",
                "disk_use_/media/my_disk",
                "disk_use_percent_/media/my_disk",
            ],
        },
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    for unique_id in (
        "disk_free_media_my_disk",
        "disk_use_media_my_disk",
        "disk_use_percent_media_my_disk",
    ):
        entity_id = entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, unique_id
        )
        assert entity_id
        assert hass.states.get(entity_id).state != STATE_UNAVAILABLE
