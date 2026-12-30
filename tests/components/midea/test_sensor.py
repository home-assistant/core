"""Tests for Midea sensor.py."""

from collections.abc import Callable
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from midealocal.const import DeviceType
from midealocal.devices.ac import DeviceAttributes as ACAttributes
from midealocal.devices.ad import DeviceAttributes as ADAttributes
from midealocal.devices.b0 import DeviceAttributes as B0Attributes
from midealocal.devices.b1 import DeviceAttributes as B1Attributes
from midealocal.devices.c3 import DeviceAttributes as C3Attributes
from midealocal.devices.ca import DeviceAttributes as CAAttributes, MideaCADevice
from midealocal.devices.da import DeviceAttributes as DAAttributes
from midealocal.devices.db import DeviceAttributes as DBAttributes, MideaDBDevice
from midealocal.devices.dc import DeviceAttributes as DCAttributes
from midealocal.devices.e1 import DeviceAttributes as E1Attributes
from midealocal.devices.e8 import DeviceAttributes as E8Attributes
from midealocal.devices.ea import DeviceAttributes as EAAttributes, MideaEADevice
from midealocal.devices.ec import DeviceAttributes as ECAttributes, MideaECDevice
from midealocal.devices.ed import DeviceAttributes as EDAttributes
from midealocal.devices.x34 import DeviceAttributes as X34Attributes
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.midea.sensor import SENSOR_ENTITIES
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import DummyDevice, SetDeviceAttribute, entity_entries
from .const import TEST_DEVICE_ID


@pytest.mark.parametrize(
    "device",
    [
        pytest.param(
            DummyDevice(
                DeviceType.AC,
                attributes={
                    ACAttributes.power: True,
                    ACAttributes.mode: 1,
                    ACAttributes.target_temperature: 22.0,
                    ACAttributes.indoor_temperature: 21.0,
                    ACAttributes.comfort_mode: False,
                    ACAttributes.eco_mode: False,
                    ACAttributes.boost_mode: False,
                    ACAttributes.sleep_mode: False,
                    ACAttributes.frost_protect: False,
                    ACAttributes.fan_speed: 103,
                    ACAttributes.swing_vertical: True,
                    ACAttributes.swing_horizontal: True,
                    ACAttributes.indoor_humidity: 50,
                    ACAttributes.error_code: 0,
                },
            ),
            id="ac",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.AD,
                attributes={
                    ADAttributes.temperature: 23.5,
                    ADAttributes.humidity: 55.0,
                    ADAttributes.tvoc: 120,
                    ADAttributes.co2: 450,
                    ADAttributes.pm25: 12,
                    ADAttributes.hcho: 20,
                    ADAttributes.temperature_raw: 24.0,
                    ADAttributes.humidity_raw: 54.0,
                    ADAttributes.temperature_compensate: -0.5,
                    ADAttributes.humidity_compensate: 1.0,
                },
            ),
            id="ad",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.B0,
                attributes={
                    B0Attributes.door: False,
                    B0Attributes.status: "working",
                    B0Attributes.time_remaining: 1.5,
                    B0Attributes.mode: "microwave",
                    B0Attributes.fire_power: "medium_high",
                    B0Attributes.child_lock: False,
                },
            ),
            id="b0",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.B0,
                attributes={
                    B0Attributes.door: False,
                    B0Attributes.status: "default",
                    B0Attributes.time_remaining: 0,
                    B0Attributes.mode: "none",
                    B0Attributes.fire_power: None,
                    B0Attributes.child_lock: False,
                },
            ),
            id="b0_idle",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.B1,
                attributes={
                    B1Attributes.status: "working",
                    B1Attributes.time_remaining: 45,
                    B1Attributes.current_temperature: 175,
                    B1Attributes.target_temperature: 180,
                },
            ),
            id="b1",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.C3,
                attributes={
                    C3Attributes.zone_temp_type: [True, False],
                    C3Attributes.temperature_min: [16, 17],
                    C3Attributes.temperature_max: [30, 29],
                    C3Attributes.mode: 1,
                    C3Attributes.zone1_power: True,
                    C3Attributes.zone2_power: False,
                    C3Attributes.target_temperature: [22, 23],
                    C3Attributes.temp_tw_out: 21.5,
                },
            ),
            id="c3",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.CA,
                attributes={
                    CAAttributes.energy_consumption: 350,
                    CAAttributes.refrigerator_actual_temp: 5,
                    CAAttributes.freezer_actual_temp: 1,
                    CAAttributes.flex_zone_actual_temp: 4,
                    CAAttributes.right_flex_zone_actual_temp: 3,
                    CAAttributes.humidity: "high",
                },
            ),
            id="ca",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.E1,
                attributes={
                    E1Attributes.temperature: 55,
                    E1Attributes.humidity: 60,
                    E1Attributes.time_remaining: 45,
                },
            ),
            id="e1",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.E8,
                attributes={
                    E8Attributes.status: 1,
                    E8Attributes.time_remaining: 60,
                    E8Attributes.keep_warm_remaining: 1800,
                    E8Attributes.working_time: 7200,
                    E8Attributes.target_temperature: 22.0,
                    E8Attributes.current_temperature: 21.0,
                    E8Attributes.finished: False,
                    E8Attributes.water_shortage: False,
                },
            ),
            id="e8",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DA,
                attributes={
                    DAAttributes.progress: "weight",
                    DAAttributes.program: "wool",
                    DAAttributes.dehydration_speed: "low",
                    DAAttributes.detergent: "no",
                    DAAttributes.softener: "default",
                    DAAttributes.wash_strength: "weak",
                },
            ),
            id="da",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DB,
                attributes={
                    DBAttributes.power: True,
                    DBAttributes.mode: "normal",
                    DBAttributes.temperature: "60",
                    DBAttributes.wash_time: 65,
                    DBAttributes.dehydration_time: 30,
                    DBAttributes.program: "cotton",
                    DBAttributes.status: "pause",
                    DBAttributes.dehydration_speed: "1400",
                    DBAttributes.water_level: "low",
                    DBAttributes.progress: "rinse",
                },
            ),
            id="db",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DC,
                attributes={
                    DCAttributes.power: True,
                    DCAttributes.status: "prevent_wrinkle_end",
                    DCAttributes.program: "bedsheet",
                },
            ),
            id="dc",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.DB,
                attributes={
                    DBAttributes.power: False,
                    DBAttributes.mode: "unknown",
                    DBAttributes.temperature: "70",
                    DBAttributes.wash_time: 65,
                    DBAttributes.dehydration_time: 30,
                    DBAttributes.program: "unknown",
                },
            ),
            id="db_unknown_attributes",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.EA,
                attributes={
                    EAAttributes.bottom_temperature: 180,
                    EAAttributes.cooking: 1,
                    EAAttributes.keep_warm: True,
                    EAAttributes.mode: "heat_rice",
                    EAAttributes.progress: 50,
                    EAAttributes.keep_warm_time: 30,
                    EAAttributes.time_remaining: 5,
                    EAAttributes.top_temperature: 200,
                },
            ),
            id="ea",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.EC,
                attributes={
                    ECAttributes.cooking: 1,
                    ECAttributes.mode: "diy",
                    ECAttributes.progress: 50,
                    ECAttributes.keep_warm_time: 30,
                    ECAttributes.time_remaining: 5,
                    ECAttributes.top_temperature: 200,
                    ECAttributes.with_pressure: True,
                },
            ),
            id="ec",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.ED,
                attributes={
                    EDAttributes.keep_warm: True,
                    EDAttributes.boil_temperature: 100,
                    EDAttributes.boiling: True,
                    EDAttributes.keep_warm_time: 30,
                    EDAttributes.child_lock: True,
                    EDAttributes.cl_sterilization: True,
                    EDAttributes.cooling: True,
                    EDAttributes.current_temperature: 150,
                    EDAttributes.dispensing: True,
                    EDAttributes.error: 3,
                    EDAttributes.filter1: 30,
                    EDAttributes.filter2: 20,
                    EDAttributes.filter3: 100,
                    EDAttributes.flushing_days: 50,
                    EDAttributes.heating: True,
                    EDAttributes.hot_water_dispensing: True,
                    EDAttributes.in_tds: 200,
                    EDAttributes.keep_warm_remaining: 20,
                    EDAttributes.lack_water: True,
                    EDAttributes.leak_water: True,
                    EDAttributes.out_tds: 100,
                    EDAttributes.power: True,
                    EDAttributes.water_consumption: 500,
                    EDAttributes.water_consumption_big: 6000,
                    EDAttributes.water_consumption_average: 30,
                },
            ),
            id="ed",
        ),
        pytest.param(
            DummyDevice(
                DeviceType.X34,
                attributes={
                    X34Attributes.temperature: 50,
                    X34Attributes.humidity: 65,
                    X34Attributes.time_remaining: 30,
                },
            ),
            id="x34",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device: DummyDevice,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensor entities are created."""
    freezer.move_to("2026-01-09 12:00:00+00:00")
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry, device)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_e1_working_mode(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    set_device_attribute: SetDeviceAttribute,
) -> None:
    """Distinguish the initial mode from a reported neutral program."""
    device = DummyDevice(DeviceType.E1, attributes={E1Attributes.mode: 0})
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry, device)

    entity_id = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_mode"].entity_id
    assert hass.states.is_state(entity_id, "unknown")

    await set_device_attribute(device, E1Attributes.mode, "none")
    assert hass.states.is_state(entity_id, "none")

    await set_device_attribute(device, E1Attributes.mode, "glass_wash")
    assert hass.states.is_state(entity_id, "glass_wash")

    await set_device_attribute(device, E1Attributes.mode, "cloud_wash")
    assert hass.states.is_state(entity_id, "cloud_wash")

    await set_device_attribute(device, E1Attributes.mode, None)
    assert hass.states.is_state(entity_id, "unknown")


async def test_sensor_state_update(
    hass: HomeAssistant,
    set_device_attribute: SetDeviceAttribute,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test sensor state follows push updates from the device."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.indoor_humidity: 45,
            ACAttributes.full_dust: False,
            ACAttributes.outdoor_temperature: "unknown",
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry, device)

    assert len(entity_entries(hass, config_entry)) == 3
    entity_entry = entity_entries(hass, config_entry)[
        f"{TEST_DEVICE_ID}_indoor_temperature"
    ]

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "21.0"

    await set_device_attribute(device, ACAttributes.indoor_temperature, 19.5)

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "19.5"

    entity_entry = entity_entries(hass, config_entry)[
        f"{TEST_DEVICE_ID}_outdoor_temperature"
    ]
    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "unknown"

    entity_entry = entity_entries(hass, config_entry)[
        f"{TEST_DEVICE_ID}_indoor_humidity"
    ]
    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "45"

    await set_device_attribute(device, ACAttributes.indoor_humidity, None)
    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "unknown"


@pytest.mark.parametrize(
    ("attribute", "name", "value"),
    [
        pytest.param(
            ACAttributes.outdoor_temperature, "Outdoor temperature", 1.0, id="outdoor"
        ),
        pytest.param(
            ACAttributes.outdoor_ambient_temperature,
            "Outdoor ambient temperature",
            2.0,
            id="ambient",
        ),
        pytest.param(
            ACAttributes.outdoor_coil_temperature,
            "Outdoor coil temperature",
            -3.0,
            id="coil",
        ),
    ],
)
async def test_outdoor_temperature_sensors(
    hass: HomeAssistant,
    set_device_attribute: SetDeviceAttribute,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    attribute: str,
    name: str,
    value: float,
) -> None:
    """Test distinct outdoor temperature sensors and their updates."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.outdoor_temperature: 1.0,
            ACAttributes.outdoor_ambient_temperature: 2.0,
            ACAttributes.outdoor_coil_temperature: -3.0,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry, device)

    entries = entity_entries(hass, config_entry)
    assert len(entries) == 3
    entity_entry = entries[f"{TEST_DEVICE_ID}_{attribute}"]
    assert entity_entry.translation_key == attribute
    assert entity_entry.original_name == name

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == str(value)

    await set_device_attribute(device, attribute, 5.5)

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "5.5"


async def test_db_sensor_with_invalid_dehydration_speed(
    hass: HomeAssistant,
    set_device_attribute: SetDeviceAttribute,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test DB sensor with invalid dehydration_speed."""
    device = DummyDevice(
        DeviceType.DB,
        attributes={
            DBAttributes.power: True,
            DBAttributes.mode: "normal",
            DBAttributes.temperature: "40",
            DBAttributes.wash_time: 65,
            DBAttributes.dehydration_time: 30,
            DBAttributes.program: "cotton",
            DBAttributes.status: "pause",
            DBAttributes.dehydration_speed: "-",
            DBAttributes.water_level: "low",
            DBAttributes.progress: "rinse",
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[
        f"{TEST_DEVICE_ID}_dehydration_speed"
    ]
    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "unknown"


async def test_time_remaining_sensor_as_timestamp(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    set_device_attribute: SetDeviceAttribute,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test time_remaining is reported as an absolute timestamp in minutes."""
    freezer.move_to("2026-01-09 12:00:00+00:00")
    device = DummyDevice(
        DeviceType.E8,
        attributes={E8Attributes.time_remaining: 90},
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[
        f"{TEST_DEVICE_ID}_time_remaining"
    ]

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "2026-01-09T13:30:00+00:00"

    await set_device_attribute(device, E8Attributes.time_remaining, 0)
    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "unknown"

    await set_device_attribute(device, E8Attributes.time_remaining, None)
    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "unknown"


@pytest.mark.parametrize(
    ("model", "expected_options"),
    [
        pytest.param(DeviceType.DB, MideaDBDevice.mode_options(), id="db"),
        pytest.param(DeviceType.EA, MideaEADevice.mode_options(), id="ea"),
        pytest.param(DeviceType.EC, MideaECDevice.mode_options(), id="ec"),
    ],
)
def test_mode_options_match_library(
    model: DeviceType,
    expected_options: list[str],
) -> None:
    """Guard against drift between the hardcoded mode options and midealocal's tables."""
    description = next(
        description
        for description in SENSOR_ENTITIES
        if description.key == "mode" and description.models == [model]
    )
    assert description.options == expected_options


def test_variable_mode_options_match_library() -> None:
    """Guard against drift between the hardcoded variable_mode options and midealocal's table."""
    description = next(
        description
        for description in SENSOR_ENTITIES
        if description.key == "variable_mode"
    )
    assert description.options == MideaCADevice.mode_options()
