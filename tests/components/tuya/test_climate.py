"""Test Tuya climate platform."""

import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props
from tuya_sharing import CustomerDevice, DeviceFunction, DeviceStatusRange, Manager

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceNotSupported
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import initialize_entry


def _add_humidity_set_datapoint(
    device: CustomerDevice, *, step: int, min_value: int = 35, max_value: int = 80
) -> None:
    """Add the target humidity datapoint reported by a real Tuya AC."""
    # Values match the step-5 datapoint reported in home-assistant/core#95445.
    values = json.dumps(
        {"unit": "%", "min": min_value, "max": max_value, "scale": 0, "step": step}
    )
    device.function["humidity_set"] = DeviceFunction(
        code="humidity_set", type="Integer", values=values
    )
    device.status_range["humidity_set"] = DeviceStatusRange(
        code="humidity_set", report_type=None, type="Integer", values=values
    )
    device.status["humidity_set"] = 50


@pytest.fixture(autouse=True)
def platform_autouse():
    """Platform fixture."""
    with patch("homeassistant.components.tuya.PLATFORMS", [Platform.CLIMATE]):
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


async def test_us_customary_system(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[CustomerDevice],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test platform setup and discovery."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    await initialize_entry(hass, mock_manager, mock_config_entry, mock_devices)

    for entity in entity_registry.entities.values():
        state = hass.states.get(entity.entity_id)
        assert state.attributes == snapshot(
            name=entity.entity_id,
            include=props(
                ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
                ClimateEntityCapabilityAttribute.MAX_TEMP,
                ClimateEntityCapabilityAttribute.MIN_TEMP,
                ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP,
                ClimateEntityStateAttribute.TARGET_TEMPERATURE,
            ),
        )


@pytest.mark.parametrize(
    ("mock_device_code", "entity_id", "service", "service_data", "expected_commands"),
    [
        (
            "kt_5wnlzekkstwcdsvm",
            "climate.air_conditioner",
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 22.7},
            [{"code": "temp_set", "value": 23}],
        ),
        (
            "kt_5wnlzekkstwcdsvm",
            "climate.air_conditioner",
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: 2},
            [{"code": "windspeed", "value": "2"}],
        ),
        (
            "kt_5wnlzekkstwcdsvm",
            "climate.air_conditioner",
            ClimateService.TURN_ON,
            {},
            [{"code": "switch", "value": True}],
        ),
        (
            "kt_5wnlzekkstwcdsvm",
            "climate.air_conditioner",
            ClimateService.TURN_OFF,
            {},
            [{"code": "switch", "value": False}],
        ),
        (
            "kt_ibmmirhhq62mmf1g",
            "climate.master_bedroom_ac",
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [{"code": "switch", "value": True}, {"code": "mode", "value": "cold"}],
        ),
        (
            "wk_gc1bxoq2hafxpa35",
            "climate.polotentsosushitel",
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "holiday"},
            [{"code": "mode", "value": "holiday"}],
        ),
        (
            "kt_wxqdp6ecfkd78zzz",
            "climate.mini_split",
            ClimateService.SET_SWING_MODE,
            {ClimateServiceArgument.SWING_MODE: "horizontal"},
            [{"code": "switch_horizontal", "value": True}],
        ),
    ],
)
async def test_action(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_id: str,
    service: str,
    service_data: dict[str, Any],
    expected_commands: list[dict[str, Any]],
) -> None:
    """Test climate action."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: entity_id,
            **service_data,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, expected_commands
    )


@pytest.mark.parametrize(
    "mock_device_code",
    ["kt_ibmmirhhq62mmf1g"],
)
async def test_target_humidity_step(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test target humidity step and rounding."""
    _add_humidity_set_datapoint(mock_device, step=5)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("climate.master_bedroom_ac")
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_HUMIDITY_STEP] == 5

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HUMIDITY,
        {
            TargetKey.ENTITY_ID: "climate.master_bedroom_ac",
            ClimateServiceArgument.HUMIDITY: 38,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id,
        [{"code": "humidity_set", "value": 40}],
    )


@pytest.mark.parametrize("mock_device_code", ["kt_ibmmirhhq62mmf1g"])
@pytest.mark.parametrize(
    ("humidity", "expected_value"),
    [
        pytest.param(32, 32, id="minimum"),
        pytest.param(80, 77, id="above-highest-step"),
    ],
)
async def test_target_humidity_step_offset_minimum(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    humidity: int,
    expected_value: int,
) -> None:
    """Test rounding when the minimum is not aligned with the step."""
    _add_humidity_set_datapoint(mock_device, step=5, min_value=32, max_value=80)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("climate.master_bedroom_ac")
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_HUMIDITY_STEP] == 5

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HUMIDITY,
        {
            TargetKey.ENTITY_ID: "climate.master_bedroom_ac",
            ClimateServiceArgument.HUMIDITY: humidity,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id,
        [{"code": "humidity_set", "value": expected_value}],
    )


@pytest.mark.parametrize("mock_device_code", ["kt_ibmmirhhq62mmf1g"])
async def test_target_humidity_step_one(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test humidity is unchanged for a step-one device."""
    _add_humidity_set_datapoint(mock_device, step=1, min_value=0, max_value=100)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("climate.master_bedroom_ac")
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_HUMIDITY_STEP] == 1

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HUMIDITY,
        {
            TargetKey.ENTITY_ID: "climate.master_bedroom_ac",
            ClimateServiceArgument.HUMIDITY: 33,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id,
        [{"code": "humidity_set", "value": 33}],
    )


@pytest.mark.parametrize(
    ("mock_device_code", "entity_id", "status_updates", "expected_state"),
    [
        pytest.param(
            "wk_cpmgn2cf",
            "climate.bathroom_radiator",
            {"mode": "eco"},
            HVACMode.HEAT_COOL,
            id="preset_without_switch",
        ),
        pytest.param(
            "wk_6kijc7nd",
            "climate.kabinet",
            {"mode": "program", "switch": True},
            HVACMode.HEAT_COOL,
            id="preset_switch_on",
        ),
        pytest.param(
            "wk_6kijc7nd",
            "climate.kabinet",
            {"mode": "program", "switch": False},
            HVACMode.OFF,
            id="preset_switch_off",
        ),
        pytest.param(
            "wk_t94pit6zjbask9qo",
            "climate.floor_thermostat_kitchen",
            {"mode": "off", "switch": True},
            HVACMode.OFF,
            id="hvac_mode_value",
        ),
    ],
)
async def test_hvac_mode_with_preset(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_id: str,
    status_updates: dict[str, Any],
    expected_state: HVACMode,
) -> None:
    """Test the HVAC mode while the mode DP holds a preset."""
    mock_device.status.update(status_updates)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("mock_device_code", "entity_id", "status_updates", "expected_commands"),
    [
        pytest.param(
            "wk_t94pit6zjbask9qo",
            "climate.floor_thermostat_kitchen",
            {"mode": "off", "switch": True},
            [{"code": "switch", "value": True}, {"code": "mode", "value": "auto"}],
            id="from_hvac_mode_value",
        ),
        pytest.param(
            "wk_t94pit6zjbask9qo",
            "climate.floor_thermostat_kitchen",
            {"mode": "manual", "switch": False},
            [{"code": "switch", "value": True}],
            id="keep_active_preset",
        ),
    ],
)
async def test_set_switch_only_hvac_mode_with_preset(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_id: str,
    status_updates: dict[str, Any],
    expected_commands: list[dict[str, Any]],
) -> None:
    """Test setting the switch-only HVAC mode on a device with presets."""
    mock_device.status.update(status_updates)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, expected_commands
    )


@pytest.mark.parametrize(
    "mock_device_code",
    ["kt_5wnlzekkstwcdsvm"],
)
@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: 2},
        ),
        (
            ClimateService.SET_HUMIDITY,
            {ClimateServiceArgument.HUMIDITY: 50},
        ),
    ],
)
async def test_action_not_supported(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test service action not supported."""
    # Remove windspeed DPCode to simulate a device with no valid fan mode
    mock_device.function.pop("windspeed", None)
    mock_device.status_range.pop("windspeed", None)
    mock_device.status.pop("windspeed", None)

    entity_id = "climate.air_conditioner"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) is None
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: entity_id,
                **service_data,
            },
            blocking=True,
        )


def _override_temperature_unit(
    device: CustomerDevice, *, temp_set: str, temp_current: str
) -> None:
    """Override the unit of the temp_set/temp_current DPCodes."""
    units = {"temp_set": temp_set, "temp_current": temp_current}
    for container in (device.function, device.status_range):
        for code, unit in units.items():
            if code in container:
                values = json.loads(container[code].values)
                values["unit"] = unit
                container[code].values = json.dumps(values)


@pytest.mark.parametrize("mock_device_code", ["kt_5wnlzekkstwcdsvm"])
@pytest.mark.parametrize(
    (
        "units",
        "temp_current_native_unit",
        "expected_current",
        "temp_set_native_unit",
        "expected_target",
        "service_temperature",
        "expected_set_value",
    ),
    # Note: status in the fixture "temp_set": 23 / "temp_current": 22,
    [
        pytest.param(
            METRIC_SYSTEM, "℉", -5.6, "℉", -5, 25, 77, id="metric-both-fahrenheit"
        ),
        pytest.param(
            METRIC_SYSTEM, "℃", 22.0, "℃", 23.0, 25, 25, id="metric-both-celsius"
        ),
        pytest.param(
            METRIC_SYSTEM,
            "℃",
            22.0,
            "℉",
            -5,
            25,
            77,
            id="metric-set-fahrenheit-current-celsius",
        ),
        pytest.param(
            METRIC_SYSTEM,
            "℉",
            -5.6,
            "℃",
            23.0,
            25,
            25,
            id="metric-set-celsius-current-fahrenheit",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM, "℉", 22, "℉", 23, 70, 70, id="us-both-fahrenheit"
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM, "℃", 72, "℃", 73, 70, 21, id="us-both-celsius"
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            "℃",
            72,
            "℉",
            23,
            70,
            70,
            id="us-set-fahrenheit-current-celsius",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            "℉",
            22,
            "℃",
            73,
            70,
            21,
            id="us-set-celsius-current-fahrenheit",
        ),
    ],
)
async def test_temperature_unit_conversion(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    units: UnitSystem,
    temp_current_native_unit: str,
    expected_current: float,
    temp_set_native_unit: str,
    expected_target: float,
    service_temperature: float,
    expected_set_value: int,
) -> None:
    """Test current/target temperature conversion from the device native unit.

    The kt_5wnlzekkstwcdsvm fixture reports its temperatures with the combined
    "℃ ℉" unit, so the definition falls back to the system unit. Overriding the
    DPCode units exercises the conversion between the device native unit and the
    entity unit, independently for temp_set/temp_current and per unit system.
    """
    hass.config.units = units
    _override_temperature_unit(
        mock_device,
        temp_set=temp_set_native_unit,
        temp_current=temp_current_native_unit,
    )

    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get("climate.air_conditioner")
    assert state is not None
    assert (
        state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE]
        == expected_current
    )
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_target
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.air_conditioner",
            ClimateServiceArgument.TEMPERATURE: service_temperature,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": "temp_set", "value": expected_set_value}]
    )
