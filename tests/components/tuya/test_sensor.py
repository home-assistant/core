"""Test Tuya sensor platform."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from tuya_sharing import CustomerDevice, Manager

from homeassistant.components.sensor import SensorStateClass
from homeassistant.components.tuya.const import DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, json
from homeassistant.util import json as json_util
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import TuyaNotificationHelper, check_selective_state_update, initialize_entry


@pytest.fixture(autouse=True)
def platform_autouse():
    """Platform fixture."""
    with patch("homeassistant.components.tuya.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "no_quirk")
async def test_platform_setup_and_discovery(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[CustomerDevice],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test platform setup and discovery."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_devices)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("mock_device_code", ["cz_dhto3y4uachr1wll"])
async def test_meter_channel_child_devices(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test multi-channel meter sensors are grouped in channel child devices."""
    # The meter datapoints are only provided by a quirk
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("mock_device_code", ["sp_8zrzjldq07tlxnlv"])
async def test_camera_pet_feeder(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test pet feeder sensors on a camera (sp) device."""
    # The feeder datapoints are only provided by a quirk
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mock_device_code", "expected_children", "expected_parent_phase_entities"),
    [
        pytest.param("zndb_qxlwffgv8avf5rrw", 20, 0, id="multi_channel"),
        pytest.param("zndb_uqzhc4bx5zqwpg2m", 0, 6, id="single_channel"),
    ],
)
async def test_indexed_phase_child_devices(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    expected_children: int,
    expected_parent_phase_entities: int,
) -> None:
    """Test indexed phase sensors only move to child devices for multi-channel meters."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_device.id), mock_config_entry.entry_id
    )
    assert parent is not None
    assert (
        len(dr.async_entries_for_parent_device(device_registry, parent.id))
        == expected_children
    )
    assert (
        sum(
            "phase_s" in entry.unique_id
            for entry in er.async_entries_for_device(entity_registry, parent.id)
        )
        == expected_parent_phase_entities
    )


@pytest.mark.usefixtures("no_quirk")
@pytest.mark.parametrize("mock_device_code", ["zndb_qxlwffgv8avf5rrw"])
async def test_indexed_energy_child_devices(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that imported and exported energy join their phase channels."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    for index in range(1, 21):
        channel = device_registry.async_get_child_device_by_identifier(
            (DOMAIN, f"{mock_device.id}_channel_{index}"), mock_config_entry.entry_id
        )
        assert channel is not None
        unique_ids = {
            entry.unique_id
            for entry in er.async_entries_for_device(entity_registry, channel.id)
        }
        assert {
            f"tuya.{mock_device.id}phase_s{index}power",
            f"tuya.{mock_device.id}forward_energy_{index}",
            f"tuya.{mock_device.id}reverse_energy_{index}",
        } <= unique_ids


@pytest.mark.usefixtures("no_quirk")
@pytest.mark.parametrize("mock_device_code", ["zndb_4z5h9tewp1vdhyff"])
async def test_three_phase_energy_on_parent_device(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that three-phase power and energy are on the meter itself."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    parent = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_device.id), mock_config_entry.entry_id
    )
    assert parent is not None
    unique_ids = {
        entry.unique_id
        for entry in er.async_entries_for_device(entity_registry, parent.id)
    }
    assert {f"tuya.{mock_device.id}phase_{phase}power" for phase in "abc"} <= unique_ids
    assert {
        f"tuya.{mock_device.id}{direction}_energy_{index}"
        for direction in ("forward", "reverse")
        for index in range(1, 4)
    } <= unique_ids
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)


@pytest.mark.parametrize(
    "mock_device_code",
    ["mcs_8yhypbo7"],
)
@pytest.mark.parametrize(
    ("updates", "expected_state", "last_reported"),
    [
        # Update without dpcode - state should not change, last_reported stays
        # at available_reported
        ({"doorcontact_state": True}, "62.0", "2024-01-01T00:00:20+00:00"),
        # Update with dpcode - state should change, last_reported advances
        ({"battery_percentage": 50}, "50.0", "2024-01-01T00:01:00+00:00"),
        # Update with multiple properties including dpcode - state should change
        (
            {"doorcontact_state": True, "battery_percentage": 50},
            "50.0",
            "2024-01-01T00:01:00+00:00",
        ),
    ],
)
@pytest.mark.freeze_time("2024-01-01")
async def test_selective_state_update(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    freezer: FrozenDateTimeFactory,
    updates: dict[str, Any],
    expected_state: str,
    last_reported: str,
) -> None:
    """Test skip_update/last_reported."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    await check_selective_state_update(
        hass,
        mock_device,
        notification_helper,
        freezer,
        entity_id="sensor.boite_aux_lettres_arriere_battery",
        dpcode="battery_percentage",
        initial_state="62.0",
        updates=updates,
        expected_state=expected_state,
        last_reported=last_reported,
    )


@pytest.mark.parametrize("mock_device_code", ["cz_guitoc9iylae4axs"])
async def test_delta_report_sensor(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
) -> None:
    """Test delta report sensor behavior."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    entity_id = "sensor.ha_socket_delta_test_total_energy"
    timestamp = 1000

    # Delta sensors start from zero and accumulate values
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"
    assert state.attributes["state_class"] == SensorStateClass.TOTAL_INCREASING

    # Send delta update
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": 200},
        {"add_ele": timestamp},
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.2)

    # Send delta update (multiple dpcode)
    timestamp += 100
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": 300, "switch_1": True},
        {"add_ele": timestamp, "switch_1": timestamp},
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.5)

    # Send delta update (timestamp not incremented)
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": 500},
        {"add_ele": timestamp},  # same timestamp
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.5)  # unchanged

    # Send delta update (unrelated dpcode)
    await notification_helper.async_send_device_update(
        mock_device,
        {"switch_1": False},
        {"switch_1": timestamp + 100},
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.5)  # unchanged

    # Send delta update
    timestamp += 100
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": 100},
        {"add_ele": timestamp},
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.6)

    # Send delta update (None value)
    timestamp += 100
    mock_device.status["add_ele"] = None
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": None},
        {"add_ele": timestamp},
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.6)  # unchanged

    # Send delta update (no timestamp - skipped)
    mock_device.status["add_ele"] = 200
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": 200},
        None,
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == pytest.approx(0.6)  # unchanged


@pytest.mark.parametrize("mock_device_code", ["mjj_sbcafqr6tykxq4bm"])
@pytest.mark.freeze_time("2024-01-01T12:00:00+00:00")
async def test_countdown_end_sensor(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the remaining time is exposed as a stable end timestamp."""
    entity_id = "sensor.towel_rack_countdown_end"
    mock_device.status["countdown_left"] = 90
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T13:30:00+00:00"
    last_reported = state.last_reported

    # The device counts down, reported with some delay: the end time
    # stays stable instead of drifting
    freezer.tick(timedelta(seconds=80))
    await notification_helper.async_send_device_update(
        mock_device, {"countdown_left": 89}
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T13:30:00+00:00"
    assert state.last_reported == last_reported

    # A new timer is set: the end time moves
    freezer.tick(timedelta(seconds=40))
    await notification_helper.async_send_device_update(
        mock_device, {"countdown_left": 240}
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T16:02:00+00:00"

    # The timer is cancelled
    await notification_helper.async_send_device_update(
        mock_device, {"countdown_left": 0}
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"

    # A new timer is started shortly after: the previous end time is not reused
    freezer.tick(timedelta(seconds=30))
    await notification_helper.async_send_device_update(
        mock_device, {"countdown_left": 240}
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T16:02:30+00:00"


@pytest.mark.parametrize(
    (
        "mock_device_code",
        "entity_id",
        "dpcode",
        "tuya_uom",
        "expected_msg",
    ),
    [
        (
            "dlq_0tnvg2xaisqdadcf",
            "sensor.yi_lu_dai_ji_liang_ci_bao_chi_tong_duan_qi_total_energy",
            "add_ele",
            "invalid_uom",
            (
                "Incompatible unit invalid_uom replaced by entity description "
                "unit kWh for device class energy in sensor entity "
                "tuya.fcdadqsiax2gvnt0qldadd_ele; use a quirk "
                "(https://github.com/home-assistant-libs/tuya-device-handlers) "
                "to override"
            ),
        ),
        (
            "hjjcy_9f8pjxsmaqnk2tzr",
            "sensor.mt15_mt29_temperature",
            "temp_current",
            "invalid_uom",
            (
                "Device class temperature ignored for incompatible unit invalid_uom "
                "in sensor entity tuya.rzt2knqamsxjp8f9ycjjhtemp_current"
            ),
        ),
        (
            "qxj_xbwbniyt6bgws9ia",
            "sensor.sws_16600_wifi_sh_air_pressure",
            "atmospheric_pressture",
            "invalid_uom",
            (
                "Device class pressure ignored for incompatible unit invalid_uom "
                "in sensor entity tuya.ai9swgb6tyinbwbxjxqatmospheric_pressture"
            ),
        ),
    ],
)
async def test_invalid_uom(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_id: str,
    dpcode: str,
    tuya_uom: str,
    expected_msg: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid unit of measurement."""
    values = json_util.json_loads_object(mock_device.status_range[dpcode].values)
    values["unit"] = tuya_uom
    mock_device.status_range[dpcode].values = json.json_dumps(values)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    assert expected_msg in caplog.text


@pytest.mark.parametrize("mock_device_code", ["znrb_gpzittzfnzhduquz"])
@pytest.mark.parametrize(
    ("temp_unit_convert", "ha_unit_system", "expected_value"),
    [
        pytest.param(
            "c",
            METRIC_SYSTEM,
            "14.0",
            id="device_c_ha_c",
        ),
        pytest.param(
            "c",
            US_CUSTOMARY_SYSTEM,
            "57.2",
            id="device_c_ha_f",
        ),
        pytest.param(
            "f",
            METRIC_SYSTEM,
            "-10.0",
            id="device_f_ha_c",
        ),
        pytest.param(
            "f",
            US_CUSTOMARY_SYSTEM,
            "14.0",
            id="device_f_ha_f",
        ),
    ],
)
async def test_temp_unit_convert_sensor(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    temp_unit_convert: str,
    ha_unit_system: UnitSystem,
    expected_value: str,
) -> None:
    """Test temperature sensors respect TEMP_UNIT_CONVERT and HA unit system."""
    hass.config.units = ha_unit_system
    mock_device.status["temp_unit_convert"] = temp_unit_convert
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("sensor.inverter_pool_heat_pump_outside_temperature")
    assert state is not None
    assert state.state == expected_value


@pytest.mark.parametrize("mock_device_code", ["znrb_gpzittzfnzhduquz"])
async def test_temp_unit_convert_sensor_invalid(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that device class is removed when TEMP_UNIT_CONVERT is an invalid value."""
    mock_device.status["temp_unit_convert"] = "k"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("sensor.inverter_pool_heat_pump_temperature")
    assert state is not None
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("unit_of_measurement") is None
    assert (
        "Device class temperature ignored for incompatible unit None in "
        "sensor entity tuya.zuqudhznfzttizpgbrnztemp_current"
    ) in caplog.text


@pytest.mark.parametrize("mock_device_code", ["hwsb_ircs2n82vgrozoew"])
async def test_hwsb_sensors_with_quirk(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
) -> None:
    """Test HWSB outdoor equipment sensors with quirk applied."""
    mock_device.status["speed_current"] = 80
    mock_device.status["flow_rate"] = 45
    mock_device.status["add_ele"] = 0
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state_flow = hass.states.get("sensor.inverflow_volume_flow_rate")
    assert state_flow is not None
    assert float(state_flow.state) == pytest.approx(170.34353028)
    assert state_flow.attributes["unit_of_measurement"] == "L/min"
    assert state_flow.attributes["device_class"] == "volume_flow_rate"

    state_speed = hass.states.get("sensor.inverflow_speed")
    assert state_speed is not None
    assert state_speed.state == "80.0"
    assert state_speed.attributes["unit_of_measurement"] == "%"

    state_energy = hass.states.get("sensor.inverflow_total_energy")
    assert state_energy is not None
    assert state_energy.state == "0"
    assert state_energy.attributes["unit_of_measurement"] == "kWh"
    assert state_energy.attributes["device_class"] == "energy"
    assert state_energy.attributes["state_class"] == SensorStateClass.TOTAL_INCREASING

    # Send energy delta update (1250 with scale 2 -> 12.5 kWh)
    await notification_helper.async_send_device_update(
        mock_device,
        {"add_ele": 1250},
        {"add_ele": 1000},
    )
    state_energy = hass.states.get("sensor.inverflow_total_energy")
    assert state_energy is not None
    assert float(state_energy.state) == pytest.approx(12.5)
