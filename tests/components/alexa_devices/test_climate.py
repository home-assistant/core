"""Tests for the Alexa Devices climate platform."""

from copy import deepcopy
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, call, patch

from aioamazondevices.exceptions import CannotSetFeature
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import setup_integration
from .const import (
    TEST_DEVICE_THERMOSTAT,
    TEST_DEVICE_THERMOSTAT_SENSORS,
    TEST_DEVICE_THERMOSTAT_SN,
)

ENTITY_ID = "climate.thermostat_test"


@pytest.fixture(autouse=True)
def mock_thermostat_device(mock_amazon_devices_client: AsyncMock) -> None:
    """Return the thermostat as the only device."""
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_THERMOSTAT_SN: TEST_DEVICE_THERMOSTAT
    }


@pytest.mark.usefixtures("mock_amazon_devices_client")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.alexa_devices.PLATFORMS", [Platform.CLIMATE]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mode", "expected_attributes"),
    [
        pytest.param(
            "HEAT",
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 62.0,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW: None,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH: None,
                ClimateEntityCapabilityAttribute.MIN_TEMP: 40.0,
                ClimateEntityCapabilityAttribute.MAX_TEMP: 87.0,
            },
            id="heat",
        ),
        pytest.param(
            "COOL",
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 62.0,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW: None,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH: None,
                ClimateEntityCapabilityAttribute.MIN_TEMP: 43.0,
                ClimateEntityCapabilityAttribute.MAX_TEMP: 90.0,
            },
            id="cool",
        ),
        pytest.param(
            "AUTO",
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: None,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW: 65.0,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 72.0,
                ClimateEntityCapabilityAttribute.MIN_TEMP: 40.0,
                ClimateEntityCapabilityAttribute.MAX_TEMP: 90.0,
            },
            id="auto",
        ),
        pytest.param(
            "ECO",
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: None,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW: 65.0,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 72.0,
                ClimateEntityCapabilityAttribute.MIN_TEMP: 40.0,
                ClimateEntityCapabilityAttribute.MAX_TEMP: 90.0,
            },
            id="eco",
        ),
    ],
)
async def test_mode_state(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mode: str,
    expected_attributes: dict[str, Any],
) -> None:
    """Test the setpoints and limits shown in each mode."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN][
        "thermostatMode"
    ].value = mode
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 72.0
    assert {
        key: state.attributes.get(key) for key in expected_attributes
    } == expected_attributes


def _operation(
    operation: str,
    payload: dict[str, Any],
    feature_name: str = "thermostat",
    instance: str | None = None,
) -> Any:
    """Return the expected call of a feature operation."""
    return call(
        TEST_DEVICE_THERMOSTAT,
        feature_name,
        operation,
        command_payload=payload,
        instance=instance,
    )


@pytest.mark.parametrize(
    ("mode", "service", "service_data", "expected_calls", "expected_state"),
    [
        pytest.param(
            "AUTO",
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            [_operation("setThermostatMode", {"thermostatMode": "HEAT"})],
            (HVACMode.HEAT, {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 16.7}),
            id="hvac_mode",
        ),
        pytest.param(
            "ECO",
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL},
            [_operation("setThermostatMode", {"thermostatMode": "AUTO"})],
            (HVACMode.HEAT_COOL, {ClimateEntityStateAttribute.TARGET_TEMP_LOW: 18.3}),
            id="hvac_mode_heat_cool",
        ),
        pytest.param(
            "AUTO",
            ClimateService.TURN_OFF,
            {},
            [_operation("setThermostatMode", {"thermostatMode": "OFF"})],
            (HVACMode.OFF, {}),
            id="turn_off",
        ),
        pytest.param(
            "OFF",
            ClimateService.TURN_ON,
            {},
            [_operation("setThermostatMode", {"thermostatMode": "AUTO"})],
            (HVACMode.HEAT_COOL, {ClimateEntityStateAttribute.TARGET_TEMP_LOW: 18.3}),
            id="turn_on",
        ),
        pytest.param(
            "HEAT",
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20},
            [
                _operation(
                    "setTargetSetpoint",
                    {"targetSetpoint": {"value": 68, "scale": "FAHRENHEIT"}},
                )
            ],
            (HVACMode.HEAT, {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0}),
            id="temperature",
        ),
        pytest.param(
            "HEAT",
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20.3},
            [
                _operation(
                    "setTargetSetpoint",
                    {"targetSetpoint": {"value": 69, "scale": "FAHRENHEIT"}},
                )
            ],
            (HVACMode.HEAT, {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.6}),
            id="temperature_rounded",
        ),
        pytest.param(
            "HEAT",
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
                ClimateServiceArgument.TEMPERATURE: 20,
            },
            [
                _operation(
                    "setTargetSetpoint",
                    {"targetSetpoint": {"value": 68, "scale": "FAHRENHEIT"}},
                )
            ],
            (HVACMode.HEAT, {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0}),
            id="temperature_same_hvac_mode",
        ),
        pytest.param(
            "COOL",
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
                ClimateServiceArgument.TEMPERATURE: 20,
            },
            [
                _operation("setThermostatMode", {"thermostatMode": "HEAT"}),
                _operation(
                    "setTargetSetpoint",
                    {"targetSetpoint": {"value": 68, "scale": "FAHRENHEIT"}},
                ),
            ],
            (HVACMode.HEAT, {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0}),
            id="temperature_with_hvac_mode",
        ),
        pytest.param(
            "AUTO",
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TARGET_TEMP_LOW: 18,
                ClimateServiceArgument.TARGET_TEMP_HIGH: 24,
            },
            [
                _operation(
                    "setTargetSetpoint",
                    {
                        "lowerSetpoint": {"value": 64, "scale": "FAHRENHEIT"},
                        "upperSetpoint": {"value": 75, "scale": "FAHRENHEIT"},
                    },
                )
            ],
            (
                HVACMode.HEAT_COOL,
                {
                    ClimateEntityStateAttribute.TARGET_TEMP_LOW: 17.8,
                    ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.9,
                },
            ),
            id="temperature_range",
        ),
        pytest.param(
            "ECO",
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TARGET_TEMP_LOW: 18,
                ClimateServiceArgument.TARGET_TEMP_HIGH: 24,
            },
            [
                _operation(
                    "setTargetSetpoint",
                    {
                        "lowerSetpoint": {"value": 64, "scale": "FAHRENHEIT"},
                        "upperSetpoint": {"value": 75, "scale": "FAHRENHEIT"},
                    },
                )
            ],
            (
                HVACMode.HEAT_COOL,
                {
                    ClimateEntityStateAttribute.TARGET_TEMP_LOW: 17.8,
                    ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.9,
                },
            ),
            id="temperature_range_eco",
        ),
        pytest.param(
            "AUTO",
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: "circulate"},
            [_operation("setMode", {"mode": "3"}, "mode", "5")],
            (HVACMode.HEAT_COOL, {ClimateEntityStateAttribute.FAN_MODE: "circulate"}),
            id="fan_mode",
        ),
    ],
)
async def test_climate_services(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mode: str,
    service: str,
    service_data: dict[str, Any],
    expected_calls: list[Any],
    expected_state: tuple[HVACMode, dict[str, Any]],
) -> None:
    """Test climate services call the operation and store the new state."""
    mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN][
        "thermostatMode"
    ].value = mode
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    assert (
        mock_amazon_devices_client.call_feature_operation.call_args_list
        == expected_calls
    )
    expected_mode, expected_attributes = expected_state
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == expected_mode
    assert {
        key: state.attributes.get(key) for key in expected_attributes
    } == expected_attributes


async def test_set_temperature_rejected(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a single target temperature is rejected in heat/cool mode."""
    mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN][
        "thermostatMode"
    ].value = "AUTO"
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 20},
            blocking=True,
        )

    assert exc_info.value.translation_key == "missing_target_temperature_entity_feature"
    mock_amazon_devices_client.call_feature_operation.assert_not_called()


async def test_command_replaces_errored_setpoint(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a command stores its setpoint even if Amazon reported it as not found."""
    sensors = mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN]
    sensors["thermostatMode"].value = "HEAT"
    target = sensors["targetSetpoint"]
    target.value = None
    target.error = True
    target.error_type = "NOT_FOUND"
    target.error_msg = "NOT_FOUND"
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 20},
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20.0


async def test_celsius_command_replaces_errored_setpoint(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test replacing an errored setpoint keeps the thermostat in Celsius."""
    sensors = mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN]
    for sensor in sensors.values():
        sensor.scale = "CELSIUS" if sensor.scale else None
    sensors["thermostatMode"].value = "HEAT"
    target = sensors["targetSetpoint"]
    target.value = None
    target.scale = None
    target.error = True
    target.error_type = "NOT_FOUND"
    target.error_msg = "NOT_FOUND"
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 21.5},
        blocking=True,
    )

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21.5
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 0.5


async def test_thermostat_with_instance_not_added(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a thermostat feature reported with an instance creates no entity."""
    device = deepcopy(TEST_DEVICE_THERMOSTAT)
    thermostat = device.features["thermostat"][""]
    # the library suffixes the sensor keys of a feature with an instance
    device.features["thermostat"] = {
        "1": replace(
            thermostat,
            sensor_keys={key: f"{key}-1" for key in thermostat.sensor_keys},
        )
    }
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_THERMOSTAT_SN: device
    }
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is None


async def test_thermostat_without_temperature_sensor(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a thermostat without a temperature sensor has no current temperature."""
    device = deepcopy(TEST_DEVICE_THERMOSTAT)
    del device.features["temperatureSensor"]
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_THERMOSTAT_SN: device
    }
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.HEAT_COOL
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None


async def test_command_without_known_setpoint(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a command is sent even when its setpoint was never reported."""
    sensors = mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN]
    sensors["thermostatMode"].value = "HEAT"
    del sensors["targetSetpoint"]
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 20},
        blocking=True,
    )

    mock_amazon_devices_client.call_feature_operation.assert_called_once()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None


@pytest.mark.parametrize(
    ("unit_system", "target", "expected_step", "expected_value"),
    [
        pytest.param(METRIC_SYSTEM, 21.5, 0.5, 21.5, id="metric"),
        pytest.param(US_CUSTOMARY_SYSTEM, 70, 1.0, 21.0, id="us_customary"),
    ],
)
async def test_celsius_thermostat(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    unit_system: UnitSystem,
    target: float,
    expected_step: float,
    expected_value: float,
) -> None:
    """Test a thermostat using Celsius sends half degrees in Celsius."""
    hass.config.units = unit_system
    sensors = mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN]
    for sensor in sensors.values():
        sensor.scale = "CELSIUS" if sensor.scale else None
    sensors["thermostatMode"].value = "HEAT"
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP]
        == expected_step
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: target},
        blocking=True,
    )

    mock_amazon_devices_client.call_feature_operation.assert_called_once_with(
        TEST_DEVICE_THERMOSTAT,
        "thermostat",
        "setTargetSetpoint",
        command_payload={
            "targetSetpoint": {"value": expected_value, "scale": "CELSIUS"}
        },
        instance=None,
    )


@pytest.mark.parametrize(
    ("unit_system", "expected_step"),
    [
        pytest.param(METRIC_SYSTEM, 0.5, id="metric"),
        pytest.param(US_CUSTOMARY_SYSTEM, 1.0, id="us_customary"),
    ],
)
async def test_fahrenheit_thermostat_step(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    unit_system: UnitSystem,
    expected_step: float,
) -> None:
    """Test a thermostat using Fahrenheit shows the step of the display unit."""
    hass.config.units = unit_system
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP]
        == expected_step
    )


async def test_pushed_sensor_update(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the thermostat reflects sensor values pushed by the Amazon API."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.HEAT_COOL

    mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN][
        "thermostatMode"
    ].value = "OFF"
    event_handler = mock_amazon_devices_client.on_sensor_event.append.call_args.args[0]
    await event_handler()
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.OFF


async def test_unknown_state(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the thermostat state is unknown when its sensors are missing."""
    mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN] = {}
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None


async def test_feature_operation_error(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed feature operation raises an error."""
    await setup_integration(hass, mock_config_entry)

    mock_amazon_devices_client.call_feature_operation.side_effect = CannotSetFeature(
        "rejected"
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "cannot_set_feature_with_error"


async def test_partial_state(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setpoints are unset when only the mode is known."""
    sensors = mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN]
    mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN] = {
        "thermostatMode": sensors["thermostatMode"]
    }
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.HEAT_COOL
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] is None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] is None


@pytest.mark.parametrize(
    ("mode", "stages", "expected_action"),
    [
        pytest.param(
            "AUTO",
            {"coolerStage": "OFF", "primaryHeaterStage": "OFF", "fanStage": "OFF"},
            HVACAction.IDLE,
            id="idle",
        ),
        pytest.param(
            "COOL",
            {
                "coolerStage": "STAGE_1",
                "primaryHeaterStage": "OFF",
                "fanStage": "STAGE_1",
            },
            HVACAction.COOLING,
            id="cooling",
        ),
        pytest.param(
            "HEAT",
            {
                "coolerStage": "OFF",
                "primaryHeaterStage": "STAGE_1",
                "fanStage": "STAGE_1",
            },
            HVACAction.HEATING,
            id="heating",
        ),
        pytest.param(
            "AUTO",
            {"coolerStage": "OFF", "primaryHeaterStage": "OFF", "fanStage": "STAGE_1"},
            HVACAction.FAN,
            id="fan",
        ),
        pytest.param(
            "OFF",
            {"coolerStage": "OFF", "primaryHeaterStage": "OFF", "fanStage": "OFF"},
            HVACAction.OFF,
            id="off",
        ),
        pytest.param(
            "OFF",
            {"coolerStage": "OFF", "primaryHeaterStage": "OFF", "fanStage": "STAGE_1"},
            HVACAction.FAN,
            id="off_fan_running",
        ),
        pytest.param(
            "HEAT",
            {"primaryHeaterStage": "STAGE_1"},
            HVACAction.HEATING,
            id="heater_only",
        ),
        pytest.param(
            "OFF",
            {"fanStage": "STAGE_1"},
            HVACAction.FAN,
            id="fan_only",
        ),
    ],
)
async def test_hvac_action(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mode: str,
    stages: dict[str, str],
    expected_action: HVACAction,
) -> None:
    """Test the HVAC action follows the cooler, heater and fan stages."""
    sensors = mock_amazon_devices_client.sensors[TEST_DEVICE_THERMOSTAT_SN]
    sensors["thermostatMode"].value = mode
    del sensors["coolerStage"], sensors["primaryHeaterStage"], sensors["fanStage"]
    sensors.update(
        {
            key: replace(TEST_DEVICE_THERMOSTAT_SENSORS[key], value=value)
            for key, value in stages.items()
        }
    )
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == expected_action


async def test_hvac_action_unknown(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a thermostat without HVAC stages has no HVAC action."""
    device = deepcopy(TEST_DEVICE_THERMOSTAT)
    del device.features["hvac"]
    mock_amazon_devices_client.get_devices_data.return_value = {
        TEST_DEVICE_THERMOSTAT_SN: device
    }
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ENTITY_ID))
    assert ClimateEntityStateAttribute.HVAC_ACTION not in state.attributes
