"""Test Tuya number platform."""

from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from tuya_sharing import CustomerDevice, DeviceFunction, Manager

from homeassistant.components.climate import ClimateEntityStateAttribute
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, json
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
    with patch("homeassistant.components.tuya.PLATFORMS", [Platform.NUMBER]):
        yield


@pytest.mark.usefixtures("no_quirk")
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
    """Test multi-channel meter numbers are grouped in channel child devices."""
    # The meter datapoints are only provided by a quirk
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "mock_device_code",
    ["mal_gyitctrjj1kefxp2"],
)
@pytest.mark.parametrize(
    ("updates", "expected_state", "last_reported"),
    [
        # Update without dpcode - state should not change, last_reported stays
        # at available_reported
        ({"switch_alarm_sound": True}, "15.0", "2024-01-01T00:00:20+00:00"),
        # Update with dpcode - state should change, last_reported advances
        ({"delay_set": 17}, "17.0", "2024-01-01T00:01:00+00:00"),
        # Update with multiple properties including dpcode - state should change
        (
            {"switch_alarm_sound": True, "delay_set": 17},
            "17.0",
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
        entity_id="number.multifunction_alarm_arm_delay",
        dpcode="delay_set",
        initial_state="15.0",
        updates=updates,
        expected_state=expected_state,
        last_reported=last_reported,
    )


@pytest.mark.parametrize(
    "mock_device_code",
    ["mal_gyitctrjj1kefxp2"],
)
async def test_set_value(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test set value."""
    entity_id = "number.multifunction_alarm_arm_delay"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            NumberServiceArgument.VALUE: 18,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": "delay_set", "value": 18}]
    )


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
            "co2bj_yrr3eiyiacm31ski",
            "number.aqi_alarm_duration",
            "alarm_time",
            "invalid_uom",
            (
                "Incompatible unit invalid_uom replaced by entity description "
                "unit s for device class duration in number entity "
                "tuya.iks13mcaiyie3rryjb2ocalarm_time; use a quirk "
                "(https://github.com/home-assistant-libs/tuya-device-handlers) "
                "to override"
            ),
        ),
        (
            "znrb_gpzittzfnzhduquz",
            "number.inverter_pool_heat_pump_temperature",
            "temp_set",
            "invalid_uom",
            (
                "Device class temperature ignored for incompatible unit invalid_uom "
                "in number entity tuya.zuqudhznfzttizpgbrnztemp_set"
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
    mock_device.function[dpcode].values = json.json_dumps(values)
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
            "28.0",
            id="device_c_ha_c",
        ),
        pytest.param(
            "c",
            US_CUSTOMARY_SYSTEM,
            "82.4",
            id="device_c_ha_f",
        ),
        pytest.param(
            "f",
            METRIC_SYSTEM,
            "-2.2",
            id="device_f_ha_c",
        ),
        pytest.param(
            "f",
            US_CUSTOMARY_SYSTEM,
            "28.0",
            id="device_f_ha_f",
        ),
    ],
)
async def test_temp_unit_convert_number(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    temp_unit_convert: str,
    ha_unit_system: UnitSystem,
    expected_value: str,
) -> None:
    """Test temperature number entities respect TEMP_UNIT_CONVERT and HA unit system."""
    hass.config.units = ha_unit_system
    mock_device.status["temp_unit_convert"] = temp_unit_convert
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("number.inverter_pool_heat_pump_temperature")
    assert state is not None
    assert state.state == expected_value


@pytest.mark.parametrize("mock_device_code", ["znrb_gpzittzfnzhduquz"])
async def test_temp_unit_convert_number_invalid(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test that device class is removed when TEMP_UNIT_CONVERT is an invalid value."""
    mock_device.status["temp_unit_convert"] = "k"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("number.inverter_pool_heat_pump_temperature")
    assert state is not None
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("unit_of_measurement") is None


@pytest.mark.parametrize("mock_device_code", ["hwsb_ircs2n82vgrozoew"])
async def test_hwsb_number_with_quirk(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test HWSB outdoor equipment number with quirk applied."""
    mock_device.status["speed_set"] = 50
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    entity_id = "number.inverflow_speed"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "50.0"
    assert state.attributes["min"] == 30
    assert state.attributes["max"] == 120
    assert state.attributes["step"] == 5
    assert state.attributes["unit_of_measurement"] == "%"

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            NumberServiceArgument.VALUE: 75,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": "speed_set", "value": 75}]
    )


@pytest.mark.parametrize("mock_device_code", ["wk_IAYz2WK1th0cMLmL"])
@pytest.mark.parametrize(
    ("units", "expected"), [(METRIC_SYSTEM, 22.5), (US_CUSTOMARY_SYSTEM, 72)]
)
async def test_current_temperature_is_not_a_limit(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    units: UnitSystem,
    expected: float,
) -> None:
    """Do not expose a writable limit for the climate temperature source."""
    hass.config.units = units
    with patch(
        "homeassistant.components.tuya.PLATFORMS", [Platform.NUMBER, Platform.CLIMATE]
    ):
        await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    climate = hass.states.get("climate.el_termostato_de_la_cocina")
    assert climate is not None
    assert (
        climate.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == expected
    )
    assert (
        hass.states.get("number.el_termostato_de_la_cocina_upper_temperature_limit")
        is None
    )


@pytest.mark.parametrize("mock_device_code", ["wk_sk7zm4kmk7fdegzu"])
@pytest.mark.parametrize("invalid_type", [False, True])
async def test_thermostat_read_only_settings(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    invalid_type: bool,
) -> None:
    """A status alone must not create a control."""
    for code in (
        "brightness",
        "eco_cool_temp",
        "eco_heat_temp",
        "lower_temp",
        "upper_temp",
        "eco",
    ):
        if invalid_type:
            mock_device.function[code] = DeviceFunction(
                code=code, type="Enum", values='{"range":["low","high"]}'
            )
        else:
            del mock_device.function[code]
    with patch(
        "homeassistant.components.tuya.PLATFORMS", [Platform.NUMBER, Platform.SWITCH]
    ):
        await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    assert (
        hass.states.get("number.fu_zhi_thermostat_temperature_correction") is not None
    )
    assert hass.states.get("switch.fu_zhi_thermostat_eco_mode") is None
    for suffix in (
        "brightness",
        "eco_cooling_temperature",
        "eco_heating_temperature",
        "lower_temperature_limit",
        "upper_temperature_limit",
    ):
        assert hass.states.get(f"number.fu_zhi_thermostat_{suffix}") is None
    mock_manager.send_commands.assert_not_called()


@pytest.mark.parametrize("mock_device_code", ["wk_sk7zm4kmk7fdegzu"])
async def test_thermostat_missing_current_temperature(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Only the upper limit conflicts with the room temperature fallback."""
    del mock_device.status_range["temp_current"]
    del mock_device.status["temp_current"]
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    prefix = "number.fu_zhi_thermostat_"
    assert hass.states.get(f"{prefix}upper_temperature_limit") is None
    assert hass.states.get(f"{prefix}lower_temperature_limit") is not None


@pytest.mark.parametrize("mock_device_code", ["wk_sk7zm4kmk7fdegzu"])
async def test_thermostat_invalid_setpoint(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Only setpoint limits depend on a numeric temperature command."""
    mock_device.function["temp_set"] = DeviceFunction(
        code="temp_set", type="Enum", values='{"range":["low","high"]}'
    )
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    prefix = "number.fu_zhi_thermostat_"
    assert hass.states.get(f"{prefix}lower_temperature_limit") is None
    assert hass.states.get(f"{prefix}upper_temperature_limit") is None
    assert hass.states.get(f"{prefix}eco_heating_temperature") is not None


@pytest.mark.parametrize("mock_device_code", ["wk_ccpwojhalfxryigz"])
async def test_thermostat_without_setpoint(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Keep calibration without creating setpoint limits on a boiler controller."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    prefix = "number.boiler_temperature_controller_"
    assert hass.states.get(f"{prefix}temperature_correction") is not None
    assert hass.states.get(f"{prefix}lower_temperature_limit") is None
    assert hass.states.get(f"{prefix}upper_temperature_limit") is None
