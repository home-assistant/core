"""Test the Z-Wave JS climate platform."""

import asyncio
import copy
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from zwave_js_server.const import CommandClass, NodeStatus, SetValueStatus
from zwave_js_server.const.command_class.thermostat import (
    THERMOSTAT_OPERATING_STATE_PROPERTY,
    ThermostatMode,
)
from zwave_js_server.event import Event
from zwave_js_server.exceptions import FailedZWaveCommand
from zwave_js_server.model.node import Node
from zwave_js_server.model.node.data_model import NodeDataType

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_NONE,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.zwave_js.climate import ATTR_FAN_STATE
from homeassistant.components.zwave_js.const import DOMAIN, ZWaveJSService
from homeassistant.components.zwave_js.helpers import ZwaveValueMatcher
from homeassistant.const import (
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityStateAttribute,
    Platform,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.state import async_reproduce_state
from homeassistant.util.unit_conversion import TemperatureConverter
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from .common import (
    CLIMATE_DANFOSS_LC13_ENTITY,
    CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
    CLIMATE_FLOOR_THERMOSTAT_ENTITY,
    CLIMATE_MAIN_HEAT_ACTIONNER,
    CLIMATE_RADIO_THERMOSTAT_ENTITY,
    replace_value_of_zwave_value,
)


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.CLIMATE]


async def test_thermostat_v2(
    hass: HomeAssistant,
    client,
    climate_radio_thermostat_ct100_plus,
    integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a thermostat v2 command class entity."""
    node = climate_radio_thermostat_ct100_plus
    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)

    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
        HVACMode.COOL,
        HVACMode.HEAT_COOL,
    ]
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_HUMIDITY] == 30
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 22.2
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22.2
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] is None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] is None
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "Auto low"
    assert state.attributes[ATTR_FAN_STATE] == "Idle / off"
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )

    client.async_send_command.reset_mock()

    # Check that turning the device on is a no-op because it is already on
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 0

    client.async_send_command.reset_mock()

    # Test setting hvac mode
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 1,
        "property": "mode",
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test setting temperature
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 1,
        "property": "mode",
    }
    assert args["value"] == 2
    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 77

    client.async_send_command.reset_mock()

    # Test cool mode update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 13,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 1,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 2,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state.state == HVACMode.COOL
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22.8
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] is None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] is None

    # Test heat_cool mode update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 13,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 1,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 3,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state.state == HVACMode.HEAT_COOL
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] == 22.8
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] == 22.2

    client.async_send_command.reset_mock()

    # Test setting temperature with heat_cool
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 30,
            ClimateServiceArgument.TARGET_TEMP_LOW: 25,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 77

    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 2,
    }
    assert args["value"] == 86

    client.async_send_command.reset_mock()

    # Test setting invalid hvac mode
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
                ClimateServiceArgument.HVAC_MODE: HVACMode.DRY,
            },
            blocking=True,
        )

    client.async_send_command.reset_mock()

    # Test setting fan mode
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.FAN_MODE: "Low",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "endpoint": 1,
        "commandClass": 68,
        "property": "mode",
    }
    assert args["value"] == 1

    client.async_send_command.reset_mock()

    # Test turning device off then on to see if the previous state is retained
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "endpoint": 1,
        "commandClass": 64,
        "property": "mode",
    }
    assert args["value"] == 0

    # Update state to off
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 13,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 1,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 0,
                "prevValue": 3,
            },
        },
    )
    node.receive_event(event)

    client.async_send_command.reset_mock()

    # Test turning device on
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "endpoint": 1,
        "commandClass": 64,
        "property": "mode",
    }
    assert args["value"] == 3

    client.async_send_command.reset_mock()

    # Test setting invalid fan mode
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
                ClimateServiceArgument.FAN_MODE: "fake value",
            },
            blocking=True,
        )

    # Refresh value should log an error when there is an issue
    client.async_send_command.reset_mock()
    client.async_send_command.side_effect = FailedZWaveCommand("test", 1, "test")
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "Error while refreshing value" in caplog.text


@pytest.mark.parametrize(
    ("requested_temperature", "sent_temperature"),
    [
        pytest.param(23.3, 74.0, id="whole_fahrenheit_below"),
        pytest.param(21.1, 70.0, id="whole_fahrenheit_above"),
        pytest.param(23.9, 75.0, id="long_float"),
        pytest.param(25, 77.0, id="exact"),
    ],
)
async def test_setpoint_thermostat_fahrenheit_rounding(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus: Node,
    integration: MockConfigEntry,
    requested_temperature: float,
    sent_temperature: float,
) -> None:
    """Test setpoints are rounded to a resolution the Fahrenheit device can encode.

    An unrounded unit conversion (e.g. 23.3 C -> 73.94 F) produces a Z-Wave
    payload some nodes mis-parse, so it must be rounded to the nearest half
    degree before being sent.
    """
    client.async_send_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TEMPERATURE: requested_temperature,
        },
        blocking=True,
    )

    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == sent_temperature


async def test_setpoint_thermostat_fahrenheit_range_rounding(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus: Node,
    integration: MockConfigEntry,
) -> None:
    """Test dual setpoints are rounded to a resolution the device can encode."""
    node = climate_radio_thermostat_ct100_plus

    # Switch the device into heat_cool mode so both setpoints are writable.
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 13,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 1,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 3,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TARGET_TEMP_LOW: 23.3,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 25.9,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 74.0

    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.set_value"
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 2,
    }
    assert args["value"] == 78.5


@pytest.mark.parametrize(
    ("setpoint_limit", "requested_temperature"),
    [
        pytest.param({"min": 60.2}, 60.2, id="min"),
        pytest.param({"max": 85.3}, 85.3, id="max"),
    ],
)
async def test_setpoint_thermostat_fahrenheit_rounding_clamped(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus: Node,
    integration: MockConfigEntry,
    setpoint_limit: dict[str, float],
    requested_temperature: float,
) -> None:
    """Test a rounded setpoint is clamped to the device's setpoint range."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    # A limit off the half-degree grid makes rounding push a valid request out of range.
    climate_radio_thermostat_ct100_plus.values[
        "13-67-1-setpoint-1"
    ].metadata.data.update(setpoint_limit)
    client.async_send_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TEMPERATURE: requested_temperature,
        },
        blocking=True,
    )

    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == requested_temperature


async def test_setpoint_thermostat_celsius_not_rounded(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm3: Node,
    integration: MockConfigEntry,
) -> None:
    """Test setpoints on a Celsius device are sent without rounding.

    Rounding Celsius values to the precision the device supports is left to
    Z-Wave JS.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    client.async_send_command.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_FLOOR_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 70,
        },
        blocking=True,
    )

    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["valueId"]["commandClass"] == 67
    assert args["value"] == TemperatureConverter.convert(
        70, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
    )


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    ("unit_system", "setpoint_metadata", "expected"),
    [
        # A freezer thermostat with max 0 C must not fall back to the 50 C default
        (METRIC_SYSTEM, {"unit": "°C", "min": -20, "max": 0}, (-20, 0)),
        # Min 0 F must not fall back to the 0 C (32 F) default
        (US_CUSTOMARY_SYSTEM, {"unit": "°F", "min": 0, "max": 90}, (0, 90)),
    ],
)
async def test_setpoint_zero_limit(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
    unit_system: UnitSystem,
    setpoint_metadata: dict[str, Any],
    expected: tuple[float, float],
) -> None:
    """Test a setpoint limit of zero is used instead of the default limit."""
    hass.config.units = unit_system
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    heating_setpoint = next(
        value_data
        for value_data in node_state["values"]
        if value_data["commandClass"] == CommandClass.THERMOSTAT_SETPOINT
        and value_data["propertyKey"] == 1
    )
    heating_setpoint["value"] = 0
    heating_setpoint["metadata"].update(setpoint_metadata)
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP],
        state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP],
    ) == expected


async def test_thermostat_v2_turn_on_after_off(
    hass: HomeAssistant, client, climate_radio_thermostat_ct100_plus, integration
) -> None:
    """Test thermostat v2 command class entity that is turned on after starting off."""
    node = climate_radio_thermostat_ct100_plus

    # Turn device off so we can test turning it back on to see if the turn on service
    # attempts to find a value to set
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 13,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 1,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 0,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    client.async_send_command.reset_mock()

    # Test turning device on
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "endpoint": 1,
        "commandClass": 64,
        "property": "mode",
    }
    assert args["value"] == 3

    client.async_send_command.reset_mock()


async def test_thermostat_turn_on_after_off_no_heat_cool_auto(
    hass: HomeAssistant, client, aeotec_radiator_thermostat_state, integration
) -> None:
    """Test thermostat that is turned on after starting off w/o heat, cool, or auto."""
    node_state = copy.deepcopy(aeotec_radiator_thermostat_state)
    # Only allow off and dry modes so we can test fallback logic when turning HVAC on
    # without a last mode stored.
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 64 and value["property"] == "mode"
    )
    value["metadata"]["states"] = {"0": "Off", "6": "Fan", "8": "Dry"}
    value["value"] = 0
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()
    entity_id = "climate.thermostat_hvac"
    assert hass.states.get(entity_id).state == HVACMode.OFF

    client.async_send_command.reset_mock()

    # Test turning device on sets it to first available mode (Energy heat)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 4
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 64,
        "property": "mode",
    }
    assert args["value"] == 6


async def test_thermostat_turn_on_after_off_with_resume(
    hass: HomeAssistant, client, aeotec_radiator_thermostat_state, integration
) -> None:
    """Test thermostat that is turned on after starting off with resume support."""
    node_state = copy.deepcopy(aeotec_radiator_thermostat_state)
    # Add resume thermostat mode so we can test that it prefers the resume mode
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 64 and value["property"] == "mode"
    )
    value["metadata"]["states"] = {
        "0": "Off",
        "5": "Resume (on)",
        "6": "Fan",
        "8": "Dry",
    }
    value["value"] = 0
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()
    entity_id = "climate.thermostat_hvac"
    assert hass.states.get(entity_id).state == HVACMode.OFF

    client.async_send_command.reset_mock()

    # Test turning device on sends resume command
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 4
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 64,
        "property": "mode",
    }
    assert args["value"] == 5


async def test_thermostat_different_endpoints(
    hass: HomeAssistant,
    client,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
) -> None:
    """Test an entity with values on a different endpoint from the primary value."""
    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)

    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 22.8
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "Auto low"
    assert state.attributes[ATTR_FAN_STATE] == "Idle / off"
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.COOLING
    )


async def test_setpoint_thermostat(
    hass: HomeAssistant, client, climate_danfoss_lc_13, integration
) -> None:
    """Test a setpoint thermostat command class entity."""
    node = climate_danfoss_lc_13
    state = hass.states.get(CLIMATE_DANFOSS_LC13_ENTITY)

    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 14
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.HEAT
    ]
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == ClimateEntityFeature.TARGET_TEMPERATURE
    )

    client.async_send_command_no_wait.reset_mock()

    # Test setting temperature
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_DANFOSS_LC13_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 21.5,
        },
        blocking=True,
    )

    # Test setting illegal mode raises an error
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_DANFOSS_LC13_ENTITY,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )

    # Test that setting HVACMode.HEAT works. If the no-op logic didn't work, this would
    # raise an error
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: CLIMATE_DANFOSS_LC13_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args_list[0][0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 67,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 21.5

    client.async_send_command_no_wait.reset_mock()

    # Test setpoint mode update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 5,
            "args": {
                "commandClassName": "Thermostat Setpoint",
                "commandClass": 67,
                "endpoint": 0,
                "property": "setpoint",
                "propertyKey": 1,
                "propertyKeyName": "Heating",
                "propertyName": "setpoint",
                "newValue": 23,
                "prevValue": 21.5,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(CLIMATE_DANFOSS_LC13_ENTITY)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23

    client.async_send_command_no_wait.reset_mock()


@pytest.fixture
def climate_node(request: pytest.FixtureRequest) -> Node:
    """Resolve the parametrized climate node fixture before integration setup."""
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize(
    ("climate_node", "target_temperature"),
    [
        pytest.param("climate_heatit_z_trm6", 19.0, id="z-trm6"),
        pytest.param("climate_heatit_z_trm7", 15.0, id="z-trm7"),
    ],
    indirect=["climate_node"],
)
async def test_thermostat_heatit_z_trm6_trm7(
    hass: HomeAssistant,
    client: MagicMock,
    climate_node: Node,
    integration: MockConfigEntry,
    target_temperature: float,
) -> None:
    """Test Heatit Z-TRM6/Z-TRM7 current_temperature follows config sensor mode."""
    node = climate_node
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)

    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
        HVACMode.COOL,
    ]
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 22.5
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == target_temperature
    )
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 5
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 40

    # External with floor limit → endpoint 3 (not connected so defaults to 0)
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 101,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 2,
                "propertyName": "Sensor mode",
                "newValue": 4,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 0

    # Floor → endpoint 4
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 101,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 2,
                "propertyName": "Sensor mode",
                "newValue": 0,
                "prevValue": 4,
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 21.9


async def test_thermostat_heatit_z_trm3_no_value(
    hass: HomeAssistant, client, climate_heatit_z_trm3_no_value, integration
) -> None:
    """Test a heatit Z-TRM3 entity that is missing a value."""
    # When the config parameter that specifies what sensor to use has no value, we fall
    # back to the first temperature sensor found on the device
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 22.5


async def test_thermostat_heatit_z_trm3(
    hass: HomeAssistant, client, climate_heatit_z_trm3, integration
) -> None:
    """Test a heatit Z-TRM3 entity."""
    node = climate_heatit_z_trm3
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)

    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
    ]
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 21
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 5
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 35

    # Try switching to external sensor
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 24,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 2,
                "propertyName": "Sensor mode",
                "newValue": 4,
                "prevValue": 0,
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 0

    # Try switching to room sensor
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 24,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 2,
                "propertyName": "Sensor mode",
                "newValue": 2,
                "prevValue": 4,
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 18.8


async def test_thermostat_heatit_z_trm2fx(
    hass: HomeAssistant, client, climate_heatit_z_trm2fx, integration
) -> None:
    """Test a heatit Z-TRM2fx entity."""
    node = climate_heatit_z_trm2fx
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)

    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
        HVACMode.COOL,
    ]
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 28.8
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 29
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 0
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 50

    # Try switching to external sensor
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 24,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 2,
                "propertyName": "Sensor mode",
                "newValue": 4,
                "prevValue": 2,
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 0


@pytest.mark.parametrize(
    "climate_node",
    [
        pytest.param("climate_heatit_z_trm6", id="z-trm6"),
        pytest.param("climate_heatit_z_trm7", id="z-trm7"),
        pytest.param("climate_heatit_z_trm3", id="z-trm3"),
        pytest.param("climate_heatit_z_trm3_no_value", id="z-trm3-no-value"),
        pytest.param("climate_heatit_z_trm2fx", id="z-trm2fx"),
        pytest.param("climate_thermostat_namron_16a_touch", id="namron-16a-touch"),
        pytest.param("climate_radio_thermostat_ct100_plus", id="ct100-plus"),
        pytest.param(
            "climate_radio_thermostat_ct100_plus_different_endpoints",
            id="ct100-plus-different-endpoints",
        ),
        pytest.param(
            "climate_radio_thermostat_ct101_multiple_temp_units",
            id="ct101-multiple-temp-units",
        ),
        pytest.param(
            "climate_radio_thermostat_ct100_mode_and_setpoint_on_different_endpoints",
            id="ct100-mode-and-setpoint-on-different-endpoints",
        ),
        pytest.param("climate_adc_t3000", id="adc-t3000"),
        pytest.param(
            "climate_airzone_aidoo_control_hvac_unit", id="airzone-aidoo-control"
        ),
        pytest.param("climate_danfoss_lc_13", id="danfoss-lc-13"),
        pytest.param("climate_eurotronic_spirit_z", id="eurotronic-spirit-z"),
        pytest.param("climate_eurotronic_comet_z", id="eurotronic-comet-z"),
        pytest.param("aeotec_radiator_thermostat", id="aeotec-radiator-thermostat"),
        pytest.param("srt321_hrt4_zw", id="srt321-hrt4-zw"),
        pytest.param("nortek_thermostat", id="nortek-thermostat"),
    ],
    indirect=True,
)
@pytest.mark.usefixtures("climate_node")
async def test_thermostat_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    integration: MockConfigEntry,
) -> None:
    """Test the climate entities created for each thermostat."""
    await snapshot_platform(hass, entity_registry, snapshot, integration.entry_id)


@pytest.fixture(name="climate_heatit_z_trm2fx_old_firmware")
def climate_heatit_z_trm2fx_old_firmware_fixture(
    client: MagicMock, climate_heatit_z_trm2fx_state: dict[str, Any]
) -> Node:
    """Mock a Heatit Z-TRM2fx node with firmware older than 3.0."""
    node_state = copy.deepcopy(climate_heatit_z_trm2fx_state)
    node_state["firmwareVersion"] = "2.9"
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.usefixtures("climate_heatit_z_trm2fx_old_firmware", "integration")
async def test_thermostat_heatit_z_trm2fx_old_firmware(hass: HomeAssistant) -> None:
    """Test a Heatit Z-TRM2fx with firmware older than 3.0 gets a generic entity."""
    assert hass.states.async_entity_ids(CLIMATE_DOMAIN) == [
        CLIMATE_FLOOR_THERMOSTAT_ENTITY
    ]
    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    # The sensor mode parameter selects the floor sensor (endpoint 3, 28.8), but
    # the generic climate entity does not follow it and uses the first air
    # temperature sensor (endpoint 2).
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 0


async def test_thermostat_namron_16a_touch(
    hass: HomeAssistant,
    client: MagicMock,
    climate_thermostat_namron_16a_touch: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Namron 16A Touch current_temperature follows the control reference."""
    node = climate_thermostat_namron_16a_touch
    entity_id = "climate.namron_16a_touch_thermostat"

    # Floor sensor → endpoint 2
    state = hass.states.get(entity_id)
    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 24.0
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 24

    for new_value, prev_value, current_temperature in (
        (1, 2, 24.4),  # Room sensor → endpoint 1
        (3, 1, 24.4),  # Room and floor sensor → endpoint 1
        (2, 3, 24.0),  # Floor sensor → endpoint 2
    ):
        event = Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Configuration",
                    "commandClass": 112,
                    "endpoint": 0,
                    "property": 10,
                    "propertyName": "Temperature Control Reference",
                    "newValue": new_value,
                    "prevValue": prev_value,
                },
            },
        )
        node.receive_event(event)
        state = hass.states.get(entity_id)
        assert state
        assert (
            state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE]
            == current_temperature
        )


async def test_thermostat_srt321_hrt4_zw(
    hass: HomeAssistant, client, srt321_hrt4_zw, integration
) -> None:
    """Test a climate entity from a HRT4-ZW / SRT321 thermostat device.

    This device currently has no setpoint values.
    """
    state = hass.states.get(CLIMATE_MAIN_HEAT_ACTIONNER)

    assert state
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
    ]
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 384


async def test_preset_and_no_setpoint(
    hass: HomeAssistant, client, climate_eurotronic_spirit_z, integration
) -> None:
    """Test preset without setpoint value."""
    node = climate_eurotronic_spirit_z

    state = hass.states.get(CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY)
    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22

    # Test setting preset mode Full power
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
            ClimateServiceArgument.PRESET_MODE: "Full power",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 8
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 0,
        "property": "mode",
    }
    assert args["value"] == 15

    client.async_send_command.reset_mock()

    # Test Full power preset update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 8,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 0,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 15,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == "Full power"

    with pytest.raises(ServiceValidationError):
        # Test setting invalid preset mode
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
                ClimateServiceArgument.PRESET_MODE: "invalid_preset",
            },
            blocking=True,
        )

    assert len(client.async_send_command.call_args_list) == 0

    client.async_send_command.reset_mock()

    # Restore hvac mode by setting preset None
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 8
    assert args["valueId"]["commandClass"] == 64
    assert args["valueId"]["endpoint"] == 0
    assert args["valueId"]["property"] == "mode"
    assert args["value"] == 1

    client.async_send_command.reset_mock()


async def test_temp_unit_fix(
    hass: HomeAssistant,
    client,
    climate_radio_thermostat_ct101_multiple_temp_units,
    climate_radio_thermostat_ct100_mode_and_setpoint_on_different_endpoints,
    integration,
) -> None:
    """Test temperaturee unit fix."""
    state = hass.states.get("climate.thermostat")
    assert state
    assert state.attributes["current_temperature"] == 18.3

    state = hass.states.get("climate.z_wave_thermostat")
    assert state
    assert state.attributes["current_temperature"] == 21.1


async def test_thermostat_unknown_values(
    hass: HomeAssistant, client, climate_radio_thermostat_ct100_plus_state, integration
) -> None:
    """Test a thermostat v2 with unknown values."""
    node_state = replace_value_of_zwave_value(
        climate_radio_thermostat_ct100_plus_state,
        [
            ZwaveValueMatcher(
                THERMOSTAT_OPERATING_STATE_PROPERTY,
                command_class=CommandClass.THERMOSTAT_OPERATING_STATE,
            )
        ],
        None,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()
    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)

    assert ClimateEntityStateAttribute.HVAC_ACTION not in state.attributes


async def test_set_preset_mode_manufacturer_specific(
    hass: HomeAssistant,
    client: MagicMock,
    climate_eurotronic_comet_z: Node,
    integration: MockConfigEntry,
) -> None:
    """Test setting preset mode to manufacturer specific.

    This tests the Eurotronic Comet Z thermostat which has a
    "Manufacturer specific" thermostat mode (value 31) that is
    exposed as a preset mode.
    """
    node = climate_eurotronic_comet_z
    entity_id = "climate.radiator_thermostat"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_NONE

    # Test setting preset mode to "Manufacturer specific"
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: "Manufacturer specific",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 0,
        "property": "mode",
    }
    assert args["value"] == 31

    client.async_send_command.reset_mock()

    # Simulate the device updating to manufacturer specific mode
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 2,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 0,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 31,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    # Mode 31 is not in ZW_HVAC_MODE_MAP, so hvac_mode is unknown.
    assert state.state == "unknown"
    assert (
        state.attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == "Manufacturer specific"
    )

    # Test restoring hvac mode by setting preset to none.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 0,
        "property": "mode",
    }
    assert args["value"] == 1

    client.async_send_command.reset_mock()


async def test_preset_mode_mapped_to_unsupported_hvac_mode(
    hass: HomeAssistant,
    client: MagicMock,
    climate_eurotronic_comet_z: Node,
    integration: MockConfigEntry,
) -> None:
    """Test preset mapping to an HVAC mode the entity doesn't support.

    The Away mode (13) maps to HVACMode.HEAT_COOL in ZW_HVAC_MODE_MAP,
    but the Comet Z only supports OFF and HEAT. The hvac_mode property
    should return None for this unsupported mapping.
    """
    node = climate_eurotronic_comet_z
    entity_id = "climate.radiator_thermostat"

    # Simulate the device being set to Away mode (13).
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 2,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 0,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 13,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    # Away maps to HEAT_COOL which the device doesn't support,
    # so hvac_mode returns None.
    assert state.state == "unknown"


async def test_set_preset_mode_mapped_preset(
    hass: HomeAssistant,
    client: MagicMock,
    climate_eurotronic_comet_z: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that a preset mapping to a supported HVAC mode shows that mode.

    The Eurotronic Comet Z has "Energy heat" (mode 11 = HEATING_ECON) which
    maps to HVACMode.HEAT in ZW_HVAC_MODE_MAP. Since the device supports
    heat, hvac_mode should return heat while in this preset.
    """
    node = climate_eurotronic_comet_z
    entity_id = "climate.radiator_thermostat"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == HVACMode.HEAT

    # Set preset mode to "Energy heat"
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: "Energy heat",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["value"] == 11

    client.async_send_command.reset_mock()

    # Simulate the device updating to energy heat mode
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 2,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 0,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 11,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    # Energy heat (HEATING_ECON) maps to HVACMode.HEAT which the device
    # supports, so hvac_mode returns heat.
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == "Energy heat"

    # Clear preset - should restore to heat (the mapped mode).
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["value"] == 1

    client.async_send_command.reset_mock()


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    ("initial_mode", "initial_preset", "target_mode", "preset", "expected"),
    [
        pytest.param(2, PRESET_NONE, HVACMode.OFF, PRESET_NONE, [0], id="cool-off"),
        pytest.param(0, PRESET_NONE, HVACMode.COOL, PRESET_NONE, [2], id="off-cool"),
        pytest.param(11, "Energy heat", HVACMode.OFF, PRESET_NONE, [0], id="eco-off"),
        pytest.param(11, "Energy heat", HVACMode.COOL, PRESET_NONE, [2], id="eco-cool"),
        pytest.param(11, "Energy heat", HVACMode.HEAT, PRESET_NONE, [1], id="eco-heat"),
        pytest.param(11, "Energy heat", STATE_UNKNOWN, PRESET_NONE, [1], id="clear"),
        pytest.param(
            0, PRESET_NONE, HVACMode.HEAT, "Energy heat", [1, 11], id="select"
        ),
    ],
)
async def test_scene_preset(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx_state: NodeDataType,
    initial_mode: int,
    initial_preset: str,
    target_mode: str,
    preset: str,
    expected: list[int],
) -> None:
    """A scene must not restore the old mode before the thermostat reports."""
    _update_values(climate_heatit_z_trm2fx_state, THERMOSTAT_MODE, initial_mode)
    await _add_node(hass, client, climate_heatit_z_trm2fx_state)
    client.async_send_command.reset_mock()
    entity_id = CLIMATE_FLOOR_THERMOSTAT_ENTITY

    await async_reproduce_state(
        hass,
        State(
            entity_id, target_mode, {ClimateEntityStateAttribute.PRESET_MODE: preset}
        ),
    )

    commands = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in commands] == expected
    # A write is not a report: don't publish optimistic state.
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == initial_preset


async def _set_floor_mode(hass: HomeAssistant, mode: HVACMode | str) -> None:
    """Send a mode or preset command to the floor thermostat."""
    if isinstance(mode, HVACMode):
        service = ClimateService.SET_HVAC_MODE
        argument = ClimateServiceArgument.HVAC_MODE
    else:
        service = ClimateService.SET_PRESET_MODE
        argument = ClimateServiceArgument.PRESET_MODE
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: CLIMATE_FLOOR_THERMOSTAT_ENTITY, argument: mode},
        blocking=True,
    )


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    ("commands", "expected"),
    [
        ([HVACMode.COOL, PRESET_NONE], [2]),
        ([HVACMode.OFF, PRESET_NONE], [0, 0]),
        (["Energy heat", PRESET_NONE], [11, 1]),
        ([HVACMode.HEAT, "Energy heat", PRESET_NONE], [1, 11, 1]),
        (["Energy heat", HVACMode.OFF, PRESET_NONE], [11, 0]),
    ],
)
async def test_clear_before_mode_report(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx_state: NodeDataType,
    commands: list[HVACMode | str],
    expected: list[int],
) -> None:
    """A script can clear a newly selected preset even before feedback."""
    _update_values(climate_heatit_z_trm2fx_state, THERMOSTAT_MODE, 0)
    await _add_node(hass, client, climate_heatit_z_trm2fx_state)
    client.async_send_command.reset_mock()

    for mode in commands:
        await _set_floor_mode(hass, mode)

    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == expected


@pytest.mark.usefixtures("climate_heatit_z_trm2fx", "integration")
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (SetValueStatus.SUCCESS_UNSUPERVISED, []),
        (SetValueStatus.WORKING, []),
        (SetValueStatus.FAIL, [1]),
    ],
)
async def test_clear_after_mode_result(
    hass: HomeAssistant,
    client: MagicMock,
    status: SetValueStatus,
    expected: list[int],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Only accepted writes supersede the old mode, even with delayed feedback."""
    client.async_send_command.return_value = {"result": {"status": status}}
    await _set_floor_mode(hass, HVACMode.COOL)
    client.async_send_command.return_value = {
        "result": {"status": SetValueStatus.SUCCESS}
    }
    client.async_send_command.reset_mock()
    await _set_floor_mode(hass, PRESET_NONE)
    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == expected

    freezer.tick(60)
    client.async_send_command.reset_mock()
    await _set_floor_mode(hass, PRESET_NONE)
    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == expected


@pytest.mark.usefixtures("integration")
async def test_clear_after_mode_error(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx_state: NodeDataType,
) -> None:
    """A transport exception must not lose an earlier accepted preset."""
    _update_values(climate_heatit_z_trm2fx_state, THERMOSTAT_MODE, 2)
    await _add_node(hass, client, climate_heatit_z_trm2fx_state)
    await _set_floor_mode(hass, "Energy heat")
    client.async_send_command.side_effect = FailedZWaveCommand("test", 1, "test")
    with pytest.raises(HomeAssistantError, match="Unable to set value"):
        await _set_floor_mode(hass, HVACMode.OFF)
    client.async_send_command.side_effect = None
    client.async_send_command.reset_mock()
    await _set_floor_mode(hass, PRESET_NONE)
    assert client.async_send_command.call_args.args[0]["value"] == 1


@pytest.mark.usefixtures("integration")
async def test_clear_on_sleeping_thermostat(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx_state: NodeDataType,
) -> None:
    """Do not queue the old mode behind a command sent without a result."""
    climate_heatit_z_trm2fx_state["status"] = NodeStatus.ASLEEP
    await _add_node(hass, client, climate_heatit_z_trm2fx_state)
    client.async_send_command_no_wait.reset_mock()
    await _set_floor_mode(hass, HVACMode.COOL)
    await _set_floor_mode(hass, PRESET_NONE)
    calls = client.async_send_command_no_wait.call_args_list
    assert [call.args[0]["value"] for call in calls] == [2]


@pytest.mark.usefixtures("climate_heatit_z_trm2fx", "integration")
async def test_clear_during_preset_write(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """A clear started while selecting a preset must follow the preset write."""
    await _set_floor_mode(hass, HVACMode.COOL)
    client.async_send_command.reset_mock()
    await asyncio.gather(
        _set_floor_mode(hass, "Energy heat"), _set_floor_mode(hass, PRESET_NONE)
    )
    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == [11, 1]


@pytest.mark.usefixtures("climate_heatit_z_trm2fx", "integration")
@pytest.mark.parametrize(
    ("command_class", "endpoint", "prop", "value", "expected"),
    [
        (CommandClass.THERMOSTAT_MODE, 1, "mode", 11, [2, 1]),
        (CommandClass.SENSOR_MULTILEVEL, 3, "Air temperature", 23, [2]),
    ],
)
async def test_report_during_mode_write(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx: Node,
    command_class: CommandClass,
    endpoint: int,
    prop: str,
    value: int,
    expected: list[int],
) -> None:
    """Only mode reports supersede a write, including before its result arrives."""
    node = climate_heatit_z_trm2fx

    async def send_command(*args: Any, **kwargs: Any) -> dict[str, Any]:
        node.receive_event(
            Event(
                type="value updated",
                data={
                    "source": "node",
                    "event": "value updated",
                    "nodeId": node.node_id,
                    "args": {
                        "commandClass": command_class,
                        "commandClassName": command_class.name,
                        "endpoint": endpoint,
                        "property": prop,
                        "propertyName": prop,
                        "newValue": value,
                        "prevValue": 1,
                    },
                },
            )
        )
        return {"result": {"status": SetValueStatus.SUCCESS}}

    client.async_send_command.reset_mock()
    client.async_send_command.side_effect = send_command
    await _set_floor_mode(hass, HVACMode.COOL)
    client.async_send_command.side_effect = None
    await _set_floor_mode(hass, PRESET_NONE)
    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == expected


@pytest.mark.usefixtures("climate_heatit_z_trm2fx", "integration")
@pytest.mark.parametrize("during_write", [True, False], ids=["during", "after"])
@pytest.mark.parametrize(
    ("modes", "writes", "reports", "clear"),
    [
        pytest.param(
            ("Energy heat", HVACMode.COOL), [11, 2], [(1, 11)], [], id="preset-cool"
        ),
        pytest.param(
            (HVACMode.COOL, "Energy heat", HVACMode.COOL),
            [2, 11, 2],
            [(1, 2), (2, 11)],
            [1],
            id="confirmed-cool-then-external-preset",
        ),
        pytest.param(
            ("Energy heat", HVACMode.COOL, "Energy heat"),
            [11, 2, 11],
            [(1, 11), (11, 2)],
            [2],
            id="confirmed-preset-then-external-cool",
        ),
        pytest.param(
            ("Energy heat", "Energy heat", HVACMode.COOL),
            [11, 11, 2],
            [(1, 11), (11, 11)],
            [],
            id="repeated-earlier-preset",
        ),
    ],
)
async def test_delayed_preset_report(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx: Node,
    during_write: bool,
    modes: tuple[HVACMode | str, ...],
    writes: list[int],
    reports: list[tuple[int, int]],
    clear: list[int],
) -> None:
    """Ignore delayed reports only until the requested mode is confirmed."""
    node = climate_heatit_z_trm2fx
    remaining_reports = iter(reports)

    async def send_command(*args: Any, **kwargs: Any) -> dict[str, Any]:
        _report_mode(node, *next(remaining_reports))
        return {"result": {"status": SetValueStatus.SUCCESS}}

    client.async_send_command.reset_mock()
    for mode in modes[:-1]:
        await _set_floor_mode(hass, mode)
    if during_write:
        client.async_send_command.side_effect = send_command
    await _set_floor_mode(hass, modes[-1])
    client.async_send_command.side_effect = None
    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == writes

    for previous, current in remaining_reports:
        _report_mode(node, previous, current)

    await _set_floor_mode(hass, PRESET_NONE)
    assert [call.args[0]["value"] for call in calls] == writes + clear


@pytest.mark.usefixtures("integration")
async def test_clear_after_resume(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm2fx_state: NodeDataType,
) -> None:
    """Resume leaves the actual mode unknown until the thermostat reports."""
    _update_values(
        climate_heatit_z_trm2fx_state,
        THERMOSTAT_MODE,
        0,
        {"states": {"0": "Off", "1": "Heat", "5": "Resume (on)", "11": "Energy heat"}},
    )
    node = await _add_node(hass, client, climate_heatit_z_trm2fx_state)
    client.async_send_command.reset_mock()
    await _set_floor_mode(hass, "Energy heat")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: CLIMATE_FLOOR_THERMOSTAT_ENTITY},
        blocking=True,
    )
    await _set_floor_mode(hass, PRESET_NONE)
    calls = client.async_send_command.call_args_list
    assert [call.args[0]["value"] for call in calls] == [11, 5]

    _report_mode(node, 0, 11)
    await _set_floor_mode(hass, PRESET_NONE)
    assert [call.args[0]["value"] for call in calls] == [11, 5, 1]


def _report_mode(node: Node, previous: int, current: int) -> None:
    """Report a thermostat mode transition."""
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    **THERMOSTAT_MODE,
                    "commandClassName": "Thermostat Mode",
                    "endpoint": 1,
                    "propertyName": "mode",
                    "newValue": current,
                    "prevValue": previous,
                },
            },
        )
    )


async def test_set_preset_mode_none_while_in_hvac_mode(
    hass: HomeAssistant,
    client: MagicMock,
    climate_eurotronic_comet_z: Node,
    integration: MockConfigEntry,
) -> None:
    """Test setting preset mode to none while already in an HVAC mode."""
    entity_id = "climate.radiator_thermostat"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_NONE

    # Setting preset to none while already in an HVAC mode restores
    # the current hvac mode.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 0,
        "property": "mode",
    }
    assert args["value"] == 1


async def test_set_preset_mode_none_unmapped_preset(
    hass: HomeAssistant,
    client: MagicMock,
    climate_eurotronic_comet_z: Node,
    integration: MockConfigEntry,
) -> None:
    """Test clearing an unmapped preset falls back to first supported HVAC mode.

    When the device is in a preset mode that has no mapping in ZW_HVAC_MODE_MAP
    (e.g. "Manufacturer specific"), hvac_mode returns None. Setting preset to
    none should fall back to the first supported non-off HVAC mode.
    """
    node = climate_eurotronic_comet_z
    entity_id = "climate.radiator_thermostat"

    # Simulate the device being externally changed to "Manufacturer specific"
    # mode without HA having set a preset first.
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 2,
            "args": {
                "commandClassName": "Thermostat Mode",
                "commandClass": 64,
                "endpoint": 0,
                "property": "mode",
                "propertyName": "mode",
                "newValue": 31,
                "prevValue": 1,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"
    assert (
        state.attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == "Manufacturer specific"
    )

    client.async_send_command.reset_mock()

    # Setting preset to none should default to heat since there is no
    # stored previous HVAC mode.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 2
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 0,
        "property": "mode",
    }
    assert args["value"] == 1


AIR_TEMPERATURE = {
    "commandClass": CommandClass.SENSOR_MULTILEVEL,
    "property": "Air temperature",
}
SETPOINTS = {"commandClass": CommandClass.THERMOSTAT_SETPOINT}
HEATING_SETPOINT = {"commandClass": CommandClass.THERMOSTAT_SETPOINT, "propertyKey": 1}
COOLING_SETPOINT = {"commandClass": CommandClass.THERMOSTAT_SETPOINT, "propertyKey": 2}
THERMOSTAT_MODE = {"commandClass": CommandClass.THERMOSTAT_MODE, "property": "mode"}


def _update_values(
    node_state: NodeDataType,
    match: dict[str, Any],
    value: Any,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Set value and metadata of every value in the node state that matches."""
    matching = [
        value_data
        for value_data in node_state["values"]
        if match.items() <= value_data.items()
    ]
    assert matching
    for value_data in matching:
        value_data["value"] = value
        value_data["metadata"].update(metadata or {})


async def _add_node(
    hass: HomeAssistant, client: MagicMock, node_state: NodeDataType
) -> Node:
    """Add a node with the given state and wait for its entities."""
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()
    return node


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    (
        "unit_system",
        "setpoint_value",
        "setpoint_unit",
        "current_value",
        "current_unit",
        "expected_current",
        "expected_target",
    ),
    [
        # 17.7 C must not be treated as 17.7 F (-7.9 C)
        (METRIC_SYSTEM, 72, UnitOfTemperature.FAHRENHEIT, 17.7, "°C", 17.7, 22.2),
        # 17.7 C must not stay 17.7 F
        (US_CUSTOMARY_SYSTEM, 72, UnitOfTemperature.FAHRENHEIT, 17.7, "°C", 63.9, 72),
        (METRIC_SYSTEM, 21, UnitOfTemperature.CELSIUS, 63.9, "°F", 17.7, 21),
    ],
)
async def test_current_temperature_unit_mismatch(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
    unit_system: UnitSystem,
    setpoint_value: float,
    setpoint_unit: str,
    current_value: float,
    current_unit: str,
    expected_current: float,
    expected_target: float,
) -> None:
    """Test current temperature is converted when its unit differs from setpoints."""
    hass.config.units = unit_system
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _update_values(node_state, SETPOINTS, setpoint_value, {"unit": setpoint_unit})
    _update_values(node_state, AIR_TEMPERATURE, current_value, {"unit": current_unit})
    await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert (
        state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE]
        == expected_current
    )
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_target
    )


@pytest.mark.usefixtures("integration")
async def test_current_temperature_unit_metadata_updated(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
) -> None:
    """Test current temperature stops converting when its unit changes."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _update_values(node_state, AIR_TEMPERATURE, 17.7, {"unit": "°C"})
    node = await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 63.9

    node.receive_event(
        Event(
            type="metadata updated",
            data={
                "source": "node",
                "event": "metadata updated",
                "nodeId": 13,
                "args": {
                    "commandClassName": "Multilevel Sensor",
                    "commandClass": 49,
                    "endpoint": 1,
                    "property": "Air temperature",
                    "propertyName": "Air temperature",
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "label": "Air temperature",
                        "unit": UnitOfTemperature.FAHRENHEIT,
                    },
                },
            },
        )
    )
    # State refreshes immediately on metadata change without waiting for value updated
    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 17.7

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": 13,
                "args": {
                    "commandClassName": "Multilevel Sensor",
                    "commandClass": 49,
                    "endpoint": 1,
                    "property": "Air temperature",
                    "propertyName": "Air temperature",
                    "newValue": 61.7,
                    "prevValue": 17.7,
                },
            },
        )
    )
    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 61.7


@pytest.mark.usefixtures("integration")
async def test_setpoint_unit_mismatch(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
) -> None:
    """Test mismatched units between heating and cooling setpoints."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _update_values(node_state, HEATING_SETPOINT, 68, {"unit": "°F"})
    _update_values(
        node_state, COOLING_SETPOINT, 25, {"unit": "°C", "min": 15, "max": 30}
    )
    _update_values(node_state, THERMOSTAT_MODE, 3)  # AUTO / heat_cool
    node = await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] == 68
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] == 77

    # Set temperatures in heat_cool mode: low writes F, high converts back to C
    client.async_send_command.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TARGET_TEMP_LOW: 70,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 77,
        },
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 2
    assert client.async_send_command.call_args_list[0][0][0]["value"] == 70.0
    assert client.async_send_command.call_args_list[1][0][0]["value"] == 25.0

    # Switch to COOL mode: min_temp/max_temp and target temp convert from cooling setpoint C
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": 13,
                "args": {
                    "commandClassName": "Thermostat Mode",
                    "commandClass": 64,
                    "endpoint": 1,
                    "property": "mode",
                    "propertyName": "mode",
                    "newValue": 2,
                    "prevValue": 3,
                },
            },
        )
    )
    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 59
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 86
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 77

    client.async_send_command.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 77,
        },
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 1
    assert client.async_send_command.call_args_list[0][0][0]["value"] == 25.0


@pytest.mark.usefixtures("integration")
async def test_dynamic_current_temperature_unit_mismatch(
    hass: HomeAssistant,
    client: MagicMock,
    climate_heatit_z_trm3_state: NodeDataType,
) -> None:
    """Test DynamicCurrentTempClimate converts current temp when unit mismatches."""
    node_state = copy.deepcopy(climate_heatit_z_trm3_state)
    _update_values(node_state, AIR_TEMPERATURE | {"endpoint": 4}, 68, {"unit": "°F"})
    await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_FLOOR_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 20.0


@pytest.mark.usefixtures("integration")
async def test_setpoint_unit_mismatch_celsius_to_fahrenheit_rounding(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
) -> None:
    """Test writing a Fahrenheit setpoint when entity native unit is Celsius."""
    hass.config.units = METRIC_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _update_values(node_state, HEATING_SETPOINT, 20, {"unit": "°C"})
    _update_values(node_state, COOLING_SETPOINT, 77, {"unit": "°F"})
    _update_values(node_state, THERMOSTAT_MODE, 2)  # COOL
    await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 25.0

    client.async_send_command.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 23.3,
        },
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 1
    assert client.async_send_command.call_args_list[0][0][0]["value"] == 74.0


@pytest.mark.usefixtures("integration")
async def test_current_temperature_missing_unit_metadata(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
) -> None:
    """Test missing unit metadata on current temp assumes entity native unit."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _update_values(node_state, AIR_TEMPERATURE, 70, {"unit": None})
    await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 70


@pytest.mark.usefixtures("integration")
async def test_heat_cool_mixed_unit_cooling_setpoint_clamps_to_own_minimum(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
) -> None:
    """Test a cooling request at its own minimum is not clamped by heating limits."""
    hass.config.units = METRIC_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _update_values(
        node_state, HEATING_SETPOINT, 20, {"unit": "°C", "min": 5, "max": 35}
    )
    _update_values(
        node_state, COOLING_SETPOINT, 77, {"unit": "°F", "min": 60.2, "max": 85.3}
    )
    _update_values(node_state, THERMOSTAT_MODE, 3)  # AUTO / heat_cool
    await _add_node(hass, client, node_state)

    client.async_send_command.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ClimateServiceArgument.TARGET_TEMP_LOW: 10,
            ClimateServiceArgument.TARGET_TEMP_HIGH: TemperatureConverter.convert(
                60.2, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
            ),
        },
        blocking=True,
    )
    assert len(client.async_send_command.call_args_list) == 2
    assert client.async_send_command.call_args_list[0][0][0]["value"] == 10
    assert client.async_send_command.call_args_list[1][0][0]["value"] == 60.2


def _remove_values(node_state: NodeDataType, match: dict[str, Any]) -> None:
    """Remove every value in the node state that matches."""
    values = [
        value_data
        for value_data in node_state["values"]
        if not match.items() <= value_data.items()
    ]
    assert len(values) < len(node_state["values"])
    node_state["values"] = values


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    "service_data",
    [
        {ClimateServiceArgument.TEMPERATURE: 75},
        {
            ClimateServiceArgument.TARGET_TEMP_LOW: 70,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 75,
        },
    ],
)
async def test_partial_setpoint_pair_single_target(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
    service_data: dict[str, float],
) -> None:
    """Test a range mode with one of its setpoints uses a single target.

    A range request sets the remaining setpoint from its own bound.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _remove_values(node_state, HEATING_SETPOINT)
    _update_values(node_state, THERMOSTAT_MODE, ThermostatMode.AUTO)
    await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.state == HVACMode.HEAT_COOL
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 73
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_LOW] is None
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMP_HIGH] is None

    client.async_send_command.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY, **service_data},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 13
    assert args["valueId"] == {
        "commandClass": 67,
        "endpoint": 1,
        "property": "setpoint",
        "propertyKey": 2,
    }
    assert args["value"] == 75


@pytest.mark.usefixtures("integration")
async def test_set_temperature_mode_setpoint_missing(
    hass: HomeAssistant,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_state: NodeDataType,
) -> None:
    """Test setting a temperature raises when the device lacks the mode's setpoint."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    node_state = copy.deepcopy(climate_radio_thermostat_ct100_plus_state)
    _remove_values(node_state, HEATING_SETPOINT)
    await _add_node(hass, client, node_state)

    state = hass.states.get(CLIMATE_RADIO_THERMOSTAT_ENTITY)
    assert state
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None

    client.async_send_command.reset_mock()
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
                ClimateServiceArgument.TEMPERATURE: 75,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "setpoint_not_supported"
    assert client.async_send_command.call_count == 0
