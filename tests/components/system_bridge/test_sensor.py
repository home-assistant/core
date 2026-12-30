"""Tests for the System Bridge sensor platform."""

from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from systembridgeconnector.exceptions import ConnectionClosedException
from systembridgeconnector.models.fixtures.modules.battery import FIXTURE_BATTERY
from systembridgeconnector.models.fixtures.modules.cpu import FIXTURE_CPU
from systembridgeconnector.models.fixtures.modules.disks import FIXTURE_DISKS
from systembridgeconnector.models.fixtures.modules.displays import FIXTURE_DISPLAYS
from systembridgeconnector.models.fixtures.modules.gpus import FIXTURE_GPUS
from systembridgeconnector.models.fixtures.modules.memory import FIXTURE_MEMORY
from systembridgeconnector.models.fixtures.modules.networks import FIXTURE_NETWORKS
from systembridgeconnector.models.fixtures.modules.services import FIXTURE_SERVICES
from systembridgeconnector.models.fixtures.modules.system import FIXTURE_SYSTEM
from systembridgeconnector.models.modules import Module
from systembridgeconnector.models.modules.battery import (
    BatteryInfo,
    BatteryScope,
    BatteryState,
)
from systembridgeconnector.models.modules.disks import (
    Disk,
    DiskIOCounters,
    Disks,
    DiskUsage,
)
from systembridgeconnector.models.modules.displays import Display
from systembridgeconnector.models.modules.gpus import GPU
from systembridgeconnector.models.modules.memory import Memory
from systembridgeconnector.models.modules.networks import (
    Network,
    NetworkIO,
    Networks,
    NetworkStats,
    NetworkWifi,
)
from systembridgeconnector.models.modules.services import (
    ServiceHealth,
    ServiceProvider,
    Services,
)

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.system_bridge.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import FIXTURE_UUID, setup_integration

SECOND_DISPLAY = replace(
    FIXTURE_DISPLAYS[0], id="def456", resolution_horizontal=2560, is_primary=False
)
SECOND_GPU = replace(FIXTURE_GPUS[0], id="def456", name="other", core_load=50.0)
SECOND_DISK = Disk(
    name="other",
    partitions=[
        replace(
            FIXTURE_DISKS.devices[0].partitions[0],
            mount_point="other",
            usage=DiskUsage(total=1, used=2, free=3, percent=75.0),
        )
    ],
)

SERVICE_ENTITY_ID = "sensor.hostname_off_site_backup"
SERVICE_ITEM = replace(FIXTURE_SERVICES.items[0], health=ServiceHealth.OK)
SERVICES = Services(providers=[ServiceProvider(id="dot")], items=[SERVICE_ITEM])


@pytest.fixture(autouse=True)
def sensor_only() -> Generator[None]:
    """Enable only the sensor platform."""
    with patch(
        "homeassistant.components.system_bridge.PLATFORMS",
        [Platform.SENSOR],
    ):
        yield


@pytest.mark.usefixtures(
    "mock_version", "mock_websocket_client", "entity_registry_enabled_by_default"
)
@pytest.mark.freeze_time("1970-01-01 00:00:00")
async def test_sensor_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup of the sensor platform."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_version")
async def test_sensor_memory_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test memory sensors are unknown when there is no memory data."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, memory=None
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("sensor.hostname_memory_usage")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "memory",
    [
        pytest.param(None, id="no_memory_data"),
        pytest.param(replace(FIXTURE_MEMORY, swap=None), id="no_swap_data"),
    ],
)
@pytest.mark.parametrize(
    "entity_id", ["sensor.hostname_swap_usage", "sensor.hostname_swap_used"]
)
async def test_sensor_swap_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    memory: Memory | None,
    entity_id: str,
) -> None:
    """Test swap sensors are unknown when there is no swap data."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, memory=memory
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_version")
async def test_sensor_load_average_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test load average sensors are not added when they are not reported."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value,
        cpu=replace(
            FIXTURE_CPU, load_average=None, load_average_5=None, load_average_15=None
        ),
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.hostname_load") is not None
    assert hass.states.get("sensor.hostname_load_average_1_min") is None


@pytest.mark.usefixtures("mock_version")
async def test_sensor_battery_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup of the sensor platform without battery data."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, battery=None
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.hostname_memory_free")
    assert hass.states.get("sensor.hostname_battery") is None
    assert hass.states.get("sensor.hostname_mouse_battery") is None
    # Entities are added before the battery sensors, so check the setup didn't fail
    assert "Error while setting up system_bridge platform for sensor" not in caplog.text


@pytest.mark.parametrize(
    "entity_id",
    [
        "sensor.hostname_battery",
        "sensor.hostname_battery_power",
        "sensor.hostname_battery_state",
        "sensor.hostname_battery_time_remaining",
        "sensor.hostname_battery_voltage",
        "sensor.hostname_mouse_battery",
        "sensor.hostname_mouse_battery_state",
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_sensor_battery_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
) -> None:
    """Test battery sensors are unknown when the battery data goes missing."""
    await mock_config_entry.runtime_data.async_handle_module(Module.BATTERY, None)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_version")
async def test_sensor_battery_empty(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test battery sensors are added when setup happens at 0% charge."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value,
        battery=replace(FIXTURE_BATTERY, percentage=0, state=BatteryState.EMPTY),
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("sensor.hostname_battery")
    assert state
    assert state.state == "0"
    state = hass.states.get("sensor.hostname_battery_state")
    assert state
    assert state.state == BatteryState.EMPTY


@pytest.mark.usefixtures("mock_version")
@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param("sensor.hostname_battery_state", id="system"),
        pytest.param("sensor.hostname_mouse_battery_state", id="device"),
    ],
)
@pytest.mark.parametrize(
    "unknown_state",
    [
        pytest.param(BatteryState.UNKNOWN, id="enum"),
        pytest.param("unknown", id="raw"),
    ],
)
async def test_sensor_battery_state_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_id: str,
    unknown_state: BatteryState | str,
) -> None:
    """Test an unknown battery state is reported as unknown, not as an option."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value,
        battery=replace(
            FIXTURE_BATTERY,
            state=unknown_state,
            batteries=[
                replace(battery, state=unknown_state)
                for battery in FIXTURE_BATTERY.batteries
            ],
        ),
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN
    assert BatteryState.UNKNOWN not in state.attributes["options"]


@pytest.mark.usefixtures("mock_version", "mock_websocket_client")
@pytest.mark.parametrize(
    ("entity_id", "disabled_by"),
    [
        pytest.param(
            "sensor.hostname_model_battery",
            er.RegistryEntryDisabler.INTEGRATION,
            id="system_level",
        ),
        pytest.param(
            "sensor.hostname_model_battery_state",
            er.RegistryEntryDisabler.INTEGRATION,
            id="system_state",
        ),
        pytest.param("sensor.hostname_mouse_battery", None, id="device_level"),
        pytest.param("sensor.hostname_mouse_battery_state", None, id="device_state"),
    ],
)
async def test_sensor_battery_info_enabled_default(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test only peripheral battery sensors are enabled by default."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.disabled_by is disabled_by


@pytest.mark.usefixtures("mock_version")
async def test_sensor_memory_free_uses_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test free memory counts reclaimable cache, not only unused memory."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value,
        memory=replace(
            FIXTURE_MEMORY,
            virtual=replace(
                FIXTURE_MEMORY.virtual,
                free=1_500_000_000,
                available=73_000_000_000,
            ),
        ),
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert (state := hass.states.get("sensor.hostname_memory_free"))
    assert state.state == "73.0"


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "networks",
    [
        pytest.param(None, id="no_network_data"),
        pytest.param(
            replace(
                FIXTURE_NETWORKS,
                io=None,
                networks=[Network(name="name", stats=NetworkStats(flags=["up"]))],
            ),
            id="no_io_or_wifi_data",
        ),
    ],
)
async def test_sensor_network_data_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    networks: Networks | None,
) -> None:
    """Test network sensors are unknown when their data goes missing."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await mock_config_entry.runtime_data.async_handle_module(Module.NETWORKS, networks)
    await hass.async_block_till_done()

    for entity_id in (
        "sensor.hostname_network_download_rate",
        "sensor.hostname_network_upload_rate",
        "sensor.hostname_name_download_rate",
        "sensor.hostname_name_upload_rate",
        "sensor.hostname_name_ssid",
        "sensor.hostname_name_signal_strength",
        "sensor.hostname_name_link_rate",
    ):
        assert (state := hass.states.get(entity_id)), entity_id
        assert state.state == STATE_UNKNOWN, entity_id


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
async def test_sensor_network_interface_added(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test sensors are added for interfaces that appear after setup."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.hostname_eth0_download_rate") is None

    networks = FIXTURE_NETWORKS.networks
    assert networks is not None
    await mock_config_entry.runtime_data.async_handle_module(
        Module.NETWORKS,
        replace(
            FIXTURE_NETWORKS,
            networks=[
                *networks,
                Network(
                    name="lo",
                    stats=NetworkStats(flags=["up", "loopback"]),
                    io=NetworkIO(bytes_recv_rate=1000.0),
                ),
                Network(
                    name="eth0",
                    stats=NetworkStats(flags=["up"]),
                    io=NetworkIO(bytes_recv_rate=125000.0),
                ),
            ],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.hostname_eth0_download_rate"))
    assert state.state == "1.0"
    assert hass.states.get("sensor.hostname_eth0_ssid") is None
    assert hass.states.get("sensor.hostname_lo_download_rate") is None


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
async def test_sensor_network_interface_wifi_added(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test Wi-Fi sensors are added when a known interface gets Wi-Fi data."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    networks = FIXTURE_NETWORKS.networks
    assert networks is not None
    wlan1 = Network(
        name="wlan1",
        stats=NetworkStats(flags=["up"]),
        io=NetworkIO(bytes_recv_rate=125000.0),
    )
    coordinator = mock_config_entry.runtime_data

    await coordinator.async_handle_module(
        Module.NETWORKS, replace(FIXTURE_NETWORKS, networks=[*networks, wlan1])
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.hostname_wlan1_download_rate")
    assert hass.states.get("sensor.hostname_wlan1_ssid") is None

    await coordinator.async_handle_module(
        Module.NETWORKS,
        replace(
            FIXTURE_NETWORKS,
            networks=[*networks, replace(wlan1, wifi=NetworkWifi(ssid="Home"))],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.hostname_wlan1_ssid"))
    assert state.state == "Home"


@pytest.mark.usefixtures("mock_version")
async def test_sensor_battery_added(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensors are added for batteries that appear, and removed when they go."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.hostname_headset_battery") is None

    await mock_config_entry.runtime_data.async_handle_module(
        Module.BATTERY,
        replace(
            FIXTURE_BATTERY,
            batteries=[
                *FIXTURE_BATTERY.batteries,
                BatteryInfo(
                    name="hidpp_battery_2",
                    model="headset",
                    scope=BatteryScope.DEVICE,
                    state=BatteryState.CHARGING,
                    percentage=40,
                ),
            ],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.hostname_headset_battery"))
    assert state.state == "40"
    assert (state := hass.states.get("sensor.hostname_headset_battery_state"))
    assert state.state == BatteryState.CHARGING

    await mock_config_entry.runtime_data.async_handle_module(
        Module.BATTERY, FIXTURE_BATTERY
    )
    await hass.async_block_till_done()

    for entity_id in (
        "sensor.hostname_headset_battery",
        "sensor.hostname_headset_battery_state",
    ):
        assert hass.states.get(entity_id) is None, entity_id
        assert entity_registry.async_get(entity_id) is None, entity_id
    assert hass.states.get("sensor.hostname_mouse_battery")


@pytest.mark.usefixtures("mock_version")
async def test_sensor_battery_renamed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test a battery with a serial keeps its sensors when it reconnects renamed."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    system_battery, mouse_battery = FIXTURE_BATTERY.batteries
    await mock_config_entry.runtime_data.async_handle_module(
        Module.BATTERY,
        replace(
            FIXTURE_BATTERY,
            batteries=[
                system_battery,
                replace(mouse_battery, name="hidpp_battery_2", percentage=50),
            ],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.hostname_mouse_battery"))
    assert state.state == "50"
    assert hass.states.get("sensor.hostname_mouse_battery_2") is None


@pytest.mark.usefixtures("mock_version")
async def test_sensor_battery_serial_reported_later(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a battery's sensors move to its serial when it's first reported."""
    mock_websocket_client.listen.side_effect = None
    system_battery, mouse_battery = FIXTURE_BATTERY.batteries
    modules_data = mock_websocket_client.get_data.return_value
    mock_websocket_client.get_data.return_value = replace(
        modules_data,
        battery=replace(
            FIXTURE_BATTERY,
            batteries=[system_battery, replace(mouse_battery, serial=None)],
        ),
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (entry := entity_registry.async_get("sensor.hostname_mouse_battery"))
    assert entry.unique_id == f"{FIXTURE_UUID}_battery_hidpp_battery_1"
    entity_registry.async_update_entity(
        "sensor.hostname_mouse_battery", new_entity_id="sensor.my_mouse"
    )
    entity_registry.async_update_entity(
        "sensor.hostname_mouse_battery_state",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()

    battery = replace(
        FIXTURE_BATTERY,
        batteries=[system_battery, replace(mouse_battery, percentage=50)],
    )
    mock_websocket_client.get_data.return_value = replace(modules_data, battery=battery)
    await mock_config_entry.runtime_data.async_handle_module(Module.BATTERY, battery)
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.my_mouse"))
    assert state.state == "50"
    assert (entry := entity_registry.async_get("sensor.my_mouse"))
    assert entry.unique_id == f"{FIXTURE_UUID}_battery_9b-9a-d4-1b"
    assert (entry := entity_registry.async_get("sensor.hostname_mouse_battery_state"))
    assert entry.unique_id == f"{FIXTURE_UUID}_battery_9b-9a-d4-1b_state"
    assert entry.disabled_by is er.RegistryEntryDisabler.USER
    assert hass.states.get("sensor.hostname_mouse_battery") is None


@pytest.mark.usefixtures("mock_version")
async def test_sensor_battery_removed_while_moving_to_serial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a battery gone before its sensors finish moving isn't added back."""
    mock_websocket_client.listen.side_effect = None
    system_battery, mouse_battery = FIXTURE_BATTERY.batteries
    modules_data = mock_websocket_client.get_data.return_value
    mock_websocket_client.get_data.return_value = replace(
        modules_data,
        battery=replace(
            FIXTURE_BATTERY,
            batteries=[system_battery, replace(mouse_battery, serial=None)],
        ),
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.hostname_mouse_battery")

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_handle_module(Module.BATTERY, FIXTURE_BATTERY)
    await coordinator.async_handle_module(
        Module.BATTERY, replace(FIXTURE_BATTERY, batteries=[system_battery])
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.hostname_mouse_battery") is None
    assert not entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{FIXTURE_UUID}_battery_9b-9a-d4-1b"
    )


@pytest.mark.usefixtures("mock_version", "mock_websocket_client")
async def test_sensor_battery_migrated_to_serial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensors keyed on a battery's name move to its serial, and stale ones go."""
    mock_config_entry.add_to_hass(hass)
    for name, object_id in (
        ("hidpp_battery_1", "hostname_mouse_battery"),
        ("hidpp_battery_0", "hostname_mouse_battery_2"),
    ):
        for suffix, translation_key in (
            ("", "battery_info"),
            ("_state", "battery_info_state"),
        ):
            entity_registry.async_get_or_create(
                SENSOR_DOMAIN,
                DOMAIN,
                f"{FIXTURE_UUID}_battery_{name}{suffix}",
                config_entry=mock_config_entry,
                suggested_object_id=f"{object_id}{suffix}",
                translation_key=translation_key,
            )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    for entity_id, unique_id in (
        ("sensor.hostname_mouse_battery", f"{FIXTURE_UUID}_battery_9b-9a-d4-1b"),
        (
            "sensor.hostname_mouse_battery_state",
            f"{FIXTURE_UUID}_battery_9b-9a-d4-1b_state",
        ),
    ):
        assert (entry := entity_registry.async_get(entity_id)), entity_id
        assert entry.unique_id == unique_id
        assert hass.states.get(entity_id), entity_id
    for entity_id in (
        "sensor.hostname_mouse_battery_2",
        "sensor.hostname_mouse_battery_2_state",
    ):
        assert entity_registry.async_get(entity_id) is None, entity_id


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "disks",
    [
        pytest.param(None, id="no_disk_data"),
        pytest.param(
            replace(
                FIXTURE_DISKS,
                io_counters=None,
                devices=[Disk(name="name", partitions=[])],
            ),
            id="no_io_data",
        ),
    ],
)
async def test_sensor_disk_data_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    disks: Disks | None,
) -> None:
    """Test disk sensors are unknown when their data goes missing."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await mock_config_entry.runtime_data.async_handle_module(Module.DISKS, disks)
    await hass.async_block_till_done()

    for entity_id in (
        "sensor.hostname_disk_read_rate",
        "sensor.hostname_disk_write_rate",
        "sensor.hostname_name_read_rate",
        "sensor.hostname_name_write_rate",
    ):
        assert (state := hass.states.get(entity_id)), entity_id
        assert state.state == STATE_UNKNOWN, entity_id


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
async def test_sensor_disk_added(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test sensors are added for disks that appear after setup."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.hostname_dev_sdb1_read_rate") is None

    await mock_config_entry.runtime_data.async_handle_module(
        Module.DISKS,
        replace(
            FIXTURE_DISKS,
            devices=[
                *FIXTURE_DISKS.devices,
                Disk(name="/dev/sdc1", partitions=[]),
                Disk(
                    name="/dev/sdb1",
                    partitions=[],
                    io_counters=DiskIOCounters(
                        read_count=1,
                        write_count=1,
                        read_bytes=1,
                        write_bytes=1,
                        read_time=1,
                        write_time=1,
                        read_bytes_rate=2_000_000.0,
                    ),
                ),
            ],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.hostname_dev_sdb1_read_rate"))
    assert state.state == "2.0"
    assert hass.states.get("sensor.hostname_dev_sdc1_read_rate") is None


@pytest.mark.usefixtures("mock_version")
async def test_sensor_display_gpu_partition_added(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test sensors are added for displays, GPUs and partitions found later."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    new_states = {
        "sensor.hostname_display_def456_resolution_x": "2560",
        "sensor.hostname_other_usage": "50.0",
        "sensor.hostname_other_space_used": "75.0",
    }
    for entity_id in new_states:
        assert hass.states.get(entity_id) is None, entity_id

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_handle_module(
        Module.DISPLAYS, [*FIXTURE_DISPLAYS, SECOND_DISPLAY]
    )
    await coordinator.async_handle_module(Module.GPUS, [*FIXTURE_GPUS, SECOND_GPU])
    await coordinator.async_handle_module(
        Module.DISKS,
        replace(FIXTURE_DISKS, devices=[*FIXTURE_DISKS.devices, SECOND_DISK]),
    )
    await hass.async_block_till_done()

    for entity_id, expected in new_states.items():
        assert (state := hass.states.get(entity_id)), entity_id
        assert state.state == expected, entity_id


@pytest.mark.usefixtures("mock_version")
@pytest.mark.parametrize(
    ("displays", "gpus", "disks", "first_state"),
    [
        pytest.param(
            [SECOND_DISPLAY, *FIXTURE_DISPLAYS],
            [SECOND_GPU, *FIXTURE_GPUS],
            [SECOND_DISK, *FIXTURE_DISKS.devices],
            {
                "sensor.hostname_display_abc123_resolution_x": "1920",
                "sensor.hostname_name_usage": "100.0",
                "sensor.hostname_mountpoint_space_used": "40.2",
            },
            id="reordered",
        ),
        pytest.param(
            [SECOND_DISPLAY],
            [SECOND_GPU],
            [SECOND_DISK],
            {
                # Displays stay until a reconnect
                "sensor.hostname_display_abc123_resolution_x": STATE_UNKNOWN,
                "sensor.hostname_name_usage": None,
                "sensor.hostname_mountpoint_space_used": None,
            },
            id="first_removed",
        ),
    ],
)
async def test_sensor_device_found_by_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
    displays: list[Display],
    gpus: list[GPU],
    disks: list[Disk],
    first_state: dict[str, str | None],
) -> None:
    """Test display, GPU and partition sensors follow their device by its ID."""
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value,
        displays=[*FIXTURE_DISPLAYS, SECOND_DISPLAY],
        gpus=[*FIXTURE_GPUS, SECOND_GPU],
        disks=replace(FIXTURE_DISKS, devices=[*FIXTURE_DISKS.devices, SECOND_DISK]),
    )
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_handle_module(Module.DISPLAYS, displays)
    await coordinator.async_handle_module(Module.GPUS, gpus)
    await coordinator.async_handle_module(
        Module.DISKS, replace(FIXTURE_DISKS, devices=disks)
    )
    await hass.async_block_till_done()

    for entity_id, expected in {
        **first_state,
        "sensor.hostname_display_def456_resolution_x": "2560",
        "sensor.hostname_other_usage": "50.0",
        "sensor.hostname_other_space_used": "75.0",
    }.items():
        if expected is None:
            assert hass.states.get(entity_id) is None, entity_id
            assert entity_registry.async_get(entity_id) is None, entity_id
            continue
        assert (state := hass.states.get(entity_id)), entity_id
        assert state.state == expected, entity_id


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
async def test_sensor_reads_own_item(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
) -> None:
    """Test each core, disk and network interface sensor reads its own item."""
    assert (cores := FIXTURE_CPU.per_cpu)
    disk = FIXTURE_DISKS.devices[0]
    assert (io_counters := disk.io_counters)
    mock_websocket_client.listen.side_effect = None
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value,
        cpu=replace(
            FIXTURE_CPU,
            per_cpu=[cores[0], replace(cores[0], id=1, usage=75.0, power=5.0)],
        ),
        disks=replace(
            FIXTURE_DISKS,
            devices=[
                replace(
                    disk,
                    name=name,
                    io_counters=replace(io_counters, read_bytes_rate=rate),
                )
                for name, rate in (("sda", 1_000_000.0), ("sdb", 2_000_000.0))
            ],
        ),
        networks=replace(
            FIXTURE_NETWORKS,
            networks=[
                Network(name="eth0", io=NetworkIO(bytes_recv_rate=125_000.0)),
                Network(name="eth1", io=NetworkIO(bytes_recv_rate=250_000.0)),
            ],
        ),
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for entity_id, expected in {
        "sensor.hostname_load_cpu_0": "20.0",
        "sensor.hostname_load_cpu_1": "75.0",
        "sensor.hostname_cpu_core_0_power": "50.0",
        "sensor.hostname_cpu_core_1_power": "5.0",
        "sensor.hostname_sda_read_rate": "1.0",
        "sensor.hostname_sdb_read_rate": "2.0",
        "sensor.hostname_eth0_download_rate": "1.0",
        "sensor.hostname_eth1_download_rate": "2.0",
    }.items():
        assert (state := hass.states.get(entity_id)), entity_id
        assert state.state == expected, entity_id


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
async def test_sensor_removed_device_restored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a GPU or partition that goes is removed, and restored when it's back."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_ids = ("sensor.hostname_name_usage", "sensor.hostname_mountpoint_space_used")
    for entity_id in entity_ids:
        entity_registry.async_update_entity(entity_id, name="Custom")

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_handle_module(Module.GPUS, [])
    # The partition is unmounted while its disk stays
    await coordinator.async_handle_module(
        Module.DISKS,
        replace(
            FIXTURE_DISKS,
            devices=[replace(FIXTURE_DISKS.devices[0], partitions=[])],
        ),
    )
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id) is None, entity_id
        assert entity_registry.async_get(entity_id) is None, entity_id
    assert hass.states.get("sensor.hostname_name_read_rate")

    await coordinator.async_handle_module(Module.GPUS, FIXTURE_GPUS)
    await coordinator.async_handle_module(Module.DISKS, FIXTURE_DISKS)
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id), entity_id
        assert (entry := entity_registry.async_get(entity_id)), entity_id
        assert entry.name == "Custom"


@pytest.mark.usefixtures("mock_version", "entity_registry_enabled_by_default")
async def test_sensor_removed_while_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a GPU that went while unloaded is removed, and restored when it's back."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "sensor.hostname_name_usage"
    entity_registry.async_update_entity(entity_id, name="Custom")

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, gpus=[]
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id) is None
    assert entity_registry.async_get(entity_id) is None

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_handle_module(Module.GPUS, FIXTURE_GPUS)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)
    assert (entry := entity_registry.async_get(entity_id))
    assert entry.name == "Custom"


@pytest.mark.usefixtures("mock_version")
async def test_sensor_removed_without_system_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test GPUs are removed without system data, and added once it's back."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "sensor.hostname_name_usage"
    coordinator = mock_config_entry.runtime_data
    system = coordinator.data.system
    await coordinator.async_handle_module(Module.SYSTEM, None)
    await coordinator.async_handle_module(Module.GPUS, [])
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None

    # The GPU's entities wait for the system data, which names them
    await coordinator.async_handle_module(Module.GPUS, FIXTURE_GPUS)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None

    await coordinator.async_handle_module(Module.SYSTEM, system)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)
    assert entity_registry.async_get(entity_id)


@pytest.mark.usefixtures("mock_version")
async def test_sensor_display_removed_on_reconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a display's sensors stay until it's still gone after reconnecting."""
    mock_websocket_client.listen.side_effect = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    entity_id = "sensor.hostname_display_abc123_resolution_x"
    coordinator = mock_config_entry.runtime_data
    # Unplugged before the first pushed display list
    await coordinator.async_handle_module(Module.DISPLAYS, [])
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    # System Bridge reconnects, here after a lost connection
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await coordinator.async_handle_module(Module.DISPLAYS, [])
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) is None
    assert entity_registry.async_get(entity_id) is None


@pytest.mark.parametrize(
    "without_item",
    [
        pytest.param(replace(SERVICES, items=[]), id="item_gone"),
        pytest.param(Services(), id="provider_gone"),
    ],
)
@pytest.mark.usefixtures("mock_version")
async def test_service_health_follows_items(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
    without_item: Services,
) -> None:
    """Test a service's sensor is added, renamed, removed and restored live."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    assert not hass.states.get(SERVICE_ENTITY_ID)

    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == "ok"
    assert state.name == "hostname Off-site backup"

    await callback(
        Module.SERVICES,
        replace(SERVICES, items=[replace(SERVICE_ITEM, label="Cloud backup")]),
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.name == "hostname Cloud backup"

    await callback(Module.SERVICES, without_item)
    await hass.async_block_till_done()
    assert not hass.states.get(SERVICE_ENTITY_ID)
    assert not entity_registry.async_get(SERVICE_ENTITY_ID)

    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == "ok"


@pytest.mark.usefixtures("mock_version")
async def test_service_health_removed_while_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a service that went while unloaded is removed once a report shows it."""
    mock_config_entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{FIXTURE_UUID}_service_dot:gone_health",
        config_entry=mock_config_entry,
        translation_key="service_health",
    )
    mock_websocket_client.listen.side_effect = None
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(entry.entity_id)

    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert not entity_registry.async_get(entry.entity_id)
    assert hass.states.get(SERVICE_ENTITY_ID)


@pytest.mark.usefixtures("init_integration")
async def test_service_health_same_item_id(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
) -> None:
    """Test two providers can use the same item ID."""
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(
        Module.SERVICES,
        Services(
            providers=[ServiceProvider(id="dot"), ServiceProvider(id="other")],
            items=[
                SERVICE_ITEM,
                replace(
                    SERVICE_ITEM,
                    provider="other",
                    label="Other backup",
                    health=ServiceHealth.FAILED,
                ),
            ],
        ),
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == "ok"
    assert (state := hass.states.get("sensor.hostname_other_backup"))
    assert state.state == "failed"


@pytest.mark.parametrize(
    "unreadable",
    [
        pytest.param(
            Services(providers=[ServiceProvider(id="dot", error="timed out")]),
            id="provider_error",
        ),
        pytest.param(
            replace(SERVICES, items=[], errors=FIXTURE_SERVICES.errors),
            id="item_error",
        ),
    ],
)
@pytest.mark.usefixtures("mock_version")
async def test_service_health_kept_while_unreadable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
    unreadable: Services,
) -> None:
    """Test a sensor is kept while its item can't be read, also after a reload."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    entity_registry.async_update_entity(SERVICE_ENTITY_ID, name="Custom")

    await callback(Module.SERVICES, unreadable)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, unreadable)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE
    assert entity_registry.async_get(SERVICE_ENTITY_ID)

    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == "ok"
    assert (entry := entity_registry.async_get(SERVICE_ENTITY_ID))
    assert entry.name == "Custom"


@pytest.mark.parametrize(
    ("services", "expected_state"),
    [
        pytest.param(
            Services(
                providers=[ServiceProvider(id="dot", error="timed out")],
                items=[replace(SERVICE_ITEM, health=ServiceHealth.STALE)],
            ),
            "stale",
            id="provider_failed_later",
        ),
        pytest.param(
            replace(SERVICES, items=[replace(SERVICE_ITEM, health="new")]),
            STATE_UNKNOWN,
            id="unknown_health",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_service_health_state(
    hass: HomeAssistant,
    mock_websocket_client: MagicMock,
    services: Services,
    expected_state: str,
) -> None:
    """Test the health of a failed provider's items and one that isn't known."""
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, services)
    await hass.async_block_till_done()

    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == expected_state


@pytest.mark.usefixtures("mock_version")
async def test_service_health_after_reconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a sensor waits for new services data after reconnecting."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()

    mock_websocket_client.listen.side_effect = ConnectionClosedException
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_websocket_client.listen.side_effect = None
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.hostname_kernel"))
    assert state.state != STATE_UNAVAILABLE
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE
    assert entity_registry.async_get(SERVICE_ENTITY_ID)

    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert (state := hass.states.get(SERVICE_ENTITY_ID))
    assert state.state == "ok"


@pytest.mark.usefixtures("mock_version")
async def test_service_health_without_system_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensors are removed without system data, and added once it's back."""
    mock_websocket_client.listen.side_effect = None
    await setup_integration(hass, mock_config_entry)
    callback = mock_websocket_client.listen.call_args.kwargs["callback"]
    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert hass.states.get(SERVICE_ENTITY_ID)

    await callback(Module.SYSTEM, None)
    await callback(Module.SERVICES, replace(SERVICES, items=[]))
    await hass.async_block_till_done()
    assert not entity_registry.async_get(SERVICE_ENTITY_ID)

    await callback(Module.SERVICES, SERVICES)
    await hass.async_block_till_done()
    assert not hass.states.get(SERVICE_ENTITY_ID)

    await callback(Module.SYSTEM, FIXTURE_SYSTEM)
    await hass.async_block_till_done()
    assert hass.states.get(SERVICE_ENTITY_ID)
