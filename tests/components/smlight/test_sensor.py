"""Tests for the SMLIGHT sensor platform."""

from unittest.mock import MagicMock

from pysmlight import Info, Radio, Sensors
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.smlight.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import setup_integration

pytestmark = [
    pytest.mark.usefixtures(
        "mock_smlight_client",
    )
]


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms, which should be loaded during the test."""
    return [Platform.SENSOR]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2024-07-01 00:00:00+00:00")
async def test_sensors(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the SMLIGHT sensors."""
    entry = await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_disabled_by_default_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the disabled by default SMLIGHT sensors."""
    await setup_integration(hass, mock_config_entry)

    for sensor in (
        "core_uptime",
        "filesystem_usage",
        "ram_usage",
        "radio_1_socket_uptime",
    ):
        assert not hass.states.get(f"sensor.mock_title_{sensor}")

        assert (entry := entity_registry.async_get(f"sensor.mock_title_{sensor}"))
        assert entry.disabled
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zigbee_uptime_disconnected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test for uptime when zigbee socket is disconnected.

    In this case zigbee uptime state should be unknown.
    """
    mock_smlight_client.get_sensors.return_value = Sensors(socket_uptime=0)
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.mock_title_radio_1_socket_uptime")
    assert state.state == STATE_UNKNOWN


async def test_zigbee2_temp_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
) -> None:
    """Test for zb_temp2 if device has second radio."""
    mock_smlight_client.get_sensors.return_value = Sensors(zb_temp2=20.45)
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.mock_title_radio_2_chip_temp")
    assert state
    assert state.state == "20.45"


@pytest.mark.usefixtures("mock_ultima_client")
async def test_zigbee_type_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for zigbee type sensor with multiple radios."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.mock_title_radio_1_type")
    assert state
    assert state.state == "coordinator"

    state = hass.states.get("sensor.mock_title_radio_2_type")
    assert state
    assert state.state == "router"

    state = hass.states.get("sensor.mock_title_radio_3_type")
    assert state
    assert state.state == "zwave_eu"


@pytest.mark.parametrize(
    ("radio_type", "expected_state"),
    [(2, "thread"), (8, "thread_border_router")],
)
async def test_thread_radio_type(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
    radio_type: int,
    expected_state: str,
) -> None:
    """Report Thread radio modes without changing existing entity IDs."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-MR3U",
        radios=[Radio(chip_index=0, zb_type=radio_type)],
    )
    entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "aa:bb:cc:dd:ee:ff_zigbee_type",
        suggested_object_id="mock_title_zigbee_type",
    )

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(entry.entity_id)
    assert state is not None
    assert state.state == expected_state
    assert state.name == "Mock Title Radio 1 type"


async def test_mixed_zwave_and_thread_radio_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep the Thread radio's index when a Z-Wave radio comes first."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-MRW10U",
        radios=[Radio(chip_index=0, zb_type=5), Radio(chip_index=1, zb_type=2)],
    )

    await setup_integration(hass, mock_config_entry)

    zwave_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "aa:bb:cc:dd:ee:ff_zigbee_type"
    )
    assert zwave_id is not None
    zwave = hass.states.get(zwave_id)
    assert zwave is not None
    assert zwave.state == "zwave_eu"
    assert zwave.name == "Mock Title Radio 1 type"
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "aa:bb:cc:dd:ee:ff_zigbee_type_1"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "thread"
    assert state.name == "Mock Title Radio 2 type"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_psram_usage_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test PSRAM usage sensor creation for u-devices."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-MR3U",
        u_device=True,
    )
    mock_smlight_client.get_sensors.return_value = Sensors(psram_usage=156)

    await setup_integration(hass, mock_config_entry)

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "aa:bb:cc:dd:ee:ff_psram_usage"
    )
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "156"
    assert state.attributes["unit_of_measurement"] == "kB"


async def test_psram_usage_sensor_not_created(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test PSRAM usage sensor is not created for non-u devices."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-MR3",
        u_device=False,
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.mock_title_psram_usage") is None

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "aa:bb:cc:dd:ee:ff_psram_usage"
    )
    assert entity_id is None


@pytest.mark.parametrize(
    ("radio_type", "type_state"),
    [
        (0, "coordinator"),
        (1, "router"),
        (2, "thread"),
        (4, "zigbee_hub"),
        (5, "zwave_eu"),
        (6, "zwave_us"),
        (7, "zwave_anz"),
        (8, "thread_border_router"),
        (-1, STATE_UNKNOWN),
        (99, STATE_UNKNOWN),
    ],
)
async def test_single_radio_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
    radio_type: int,
    type_state: str,
) -> None:
    """Expose known modes and preserve unknown values for a single radio."""
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        radios=[Radio(chip_index=0, zb_type=radio_type, zb_hw="TEST")],
    )
    await setup_integration(hass, mock_config_entry)
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "aa:bb:cc:dd:ee:ff_zigbee_type"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == type_state


async def test_single_radio_type_name_stays_stable_on_mode_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep the indexed name and entity ID while its radio mode changes."""
    info = Info(MAC="AA:BB:CC:DD:EE:FF", radios=[Radio(chip_index=0, zb_type=8)])
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = info
    entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "aa:bb:cc:dd:ee:ff_zigbee_type",
        suggested_object_id="existing_zigbee_type",
    )
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get(entry.entity_id)
    assert state.name == "Mock Title Radio 1 type"
    assert state.state == "thread_border_router"

    info.radios[0].zb_type = 0
    coordinator = mock_config_entry.runtime_data.data
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    state = hass.states.get(entry.entity_id)
    assert state.name == "Mock Title Radio 1 type"
    assert state.state == "coordinator"
    assert entity_registry.async_get(entry.entity_id).unique_id == entry.unique_id


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_single_radio_sensor_names_stay_stable_on_mode_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep old IDs and neutral temperature and socket-uptime names."""
    info = Info(MAC="AA:BB:CC:DD:EE:FF", radios=[Radio(chip_index=0, zb_type=0)])
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = info
    mock_smlight_client.get_sensors.return_value = Sensors(zb_temp=42, socket_uptime=60)
    temp = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "aa:bb:cc:dd:ee:ff_zigbee_temperature",
        suggested_object_id="existing_zigbee_temperature",
    )
    uptime = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        "aa:bb:cc:dd:ee:ff_socket_uptime",
        suggested_object_id="existing_zigbee_uptime",
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(temp.entity_id).name == "Mock Title Radio 1 chip temp"
    assert hass.states.get(uptime.entity_id).name == "Mock Title Radio 1 socket uptime"

    info.radios[0].zb_type = 2
    coordinator = mock_config_entry.runtime_data.data
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    assert hass.states.get(temp.entity_id).name == "Mock Title Radio 1 chip temp"
    assert hass.states.get(uptime.entity_id).name == "Mock Title Radio 1 socket uptime"
    assert entity_registry.async_get(temp.entity_id).unique_id == temp.unique_id
    assert entity_registry.async_get(uptime.entity_id).unique_id == uptime.unique_id


async def test_radio_type_handles_removed_and_returned_radio(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_smlight_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """An add-on radio can disappear and return without an index error."""
    radios = [
        Radio(chip_index=0, zb_type=0),
        Radio(chip_index=1, zb_type=2),
        Radio(chip_index=2, zb_type=5),
    ]
    info = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-Ultima3",
        addons={"zwave": True},
        radios=radios,
    )
    mock_smlight_client.get_info.side_effect = None
    mock_smlight_client.get_info.return_value = info
    await setup_integration(hass, mock_config_entry)
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "aa:bb:cc:dd:ee:ff_zigbee_type_2"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "zwave_eu"

    coordinator = mock_config_entry.runtime_data.data
    coordinator.data.info = Info(
        MAC="AA:BB:CC:DD:EE:FF",
        model="SLZB-Ultima3",
        addons={"zwave": False},
        radios=radios,
    )
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    coordinator.data.info = info
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "zwave_eu"
