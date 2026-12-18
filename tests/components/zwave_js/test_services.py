"""Test the Z-Wave JS services."""

from typing import Any
from unittest.mock import MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from zwave_js_server.exceptions import FailedZWaveCommand
from zwave_js_server.model.node import Node
from zwave_js_server.model.value import SetConfigParameterResult

from homeassistant.components.group import Group
from homeassistant.components.zwave_js.const import (
    DOMAIN,
    ZWaveJSService,
    ZWaveJSServiceArgument,
)
from homeassistant.components.zwave_js.helpers import get_device_id, get_unique_id
from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .common import (
    AEON_SMART_SWITCH_LIGHT_ENTITY,
    AIR_TEMPERATURE_SENSOR,
    BULB_6_MULTI_COLOR_LIGHT_ENTITY,
    CLIMATE_DANFOSS_LC13_ENTITY,
    CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
    CLIMATE_RADIO_THERMOSTAT_ENTITY,
    SCHLAGE_BE469_LOCK_ENTITY,
)


async def test_set_config_parameter(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    multisensor_6,
    aeotec_zw164_siren,
    integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the set_config_parameter service."""
    entity_entry = entity_registry.async_get(AIR_TEMPERATURE_SENSOR)

    # Test setting config parameter by property and property_key
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.BITMASK: 1,
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test setting config parameter value in hex
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.BITMASK: 1,
            ZWaveJSServiceArgument.VALUE: "0x1",
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test setting parameter by property name
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: "Group 2: Send battery reports",
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test setting parameter by property name and state label
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.DEVICE_ID: entity_entry.device_id,
            ZWaveJSServiceArgument.PARAMETER: "Temperature Threshold (Unit)",
            ZWaveJSServiceArgument.VALUE: "Fahrenheit",
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 41,
        "propertyKey": 15,
    }
    assert args["value"] == 2

    client.async_send_command_no_wait.reset_mock()

    # Test using area ID
    area = area_registry.async_get_or_create("test")
    entity_registry.async_update_entity(entity_entry.entity_id, area_id=area.id)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            ZWaveJSServiceArgument.AREA_ID: area.id,
            ZWaveJSServiceArgument.PARAMETER: "Temperature Threshold (Unit)",
            ZWaveJSServiceArgument.VALUE: "Fahrenheit",
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 41,
        "propertyKey": 15,
    }
    assert args["value"] == 2

    client.async_send_command_no_wait.reset_mock()

    # Test setting parameter by property and bitmask
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.BITMASK: "0x01",
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test setting parameter by value_size
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 2,
            ZWaveJSServiceArgument.VALUE_SIZE: 2,
            ZWaveJSServiceArgument.VALUE_FORMAT: 1,
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.set_raw_config_parameter_value"
    assert args["nodeId"] == 52
    assert args["endpoint"] == 0
    assert args["parameter"] == 2
    assert args["value"] == 1
    assert args["valueSize"] == 2
    assert args["valueFormat"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test setting parameter when one node has endpoint and other doesn't
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: [
                AIR_TEMPERATURE_SENSOR,
                "siren.indoor_siren_6_tone_id",
            ],
            ZWaveJSServiceArgument.ENDPOINT: 1,
            ZWaveJSServiceArgument.PARAMETER: 32,
            ZWaveJSServiceArgument.VALUE_SIZE: 2,
            ZWaveJSServiceArgument.VALUE_FORMAT: 1,
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 0
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.set_raw_config_parameter_value"
    assert args["nodeId"] == 2
    assert args["endpoint"] == 1
    assert args["parameter"] == 32
    assert args["value"] == 1
    assert args["valueSize"] == 2
    assert args["valueFormat"] == 1

    client.async_send_command_no_wait.reset_mock()
    client.async_send_command.reset_mock()

    # Test groups get expanded
    assert await async_setup_component(hass, "group", {})
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=[AIR_TEMPERATURE_SENSOR],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: "group.test",
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.BITMASK: "0x01",
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test that we can't include a bitmask value if parameter is a string
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.DEVICE_ID: entity_entry.device_id,
                ZWaveJSServiceArgument.PARAMETER: "Temperature Threshold (Unit)",
                ZWaveJSServiceArgument.BITMASK: 1,
                ZWaveJSServiceArgument.VALUE: "Fahrenheit",
            },
            blocking=True,
        )

    non_zwave_js_config_entry = MockConfigEntry(entry_id="fake_entry_id")
    non_zwave_js_config_entry.add_to_hass(hass)
    non_zwave_js_device = device_registry.async_get_or_create(
        config_entry_id=non_zwave_js_config_entry.entry_id,
        identifiers={("test", "test")},
    )

    zwave_js_device_with_invalid_node_id = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id, identifiers={(DOMAIN, "500-500")}
    )

    non_zwave_js_entity = entity_registry.async_get_or_create(
        "test",
        "sensor",
        "test_sensor",
        suggested_object_id="test_sensor",
        config_entry=non_zwave_js_config_entry,
    )

    # Test unknown endpoint throws error when None are remaining
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
                ZWaveJSServiceArgument.ENDPOINT: 5,
                ZWaveJSServiceArgument.PARAMETER: 2,
                ZWaveJSServiceArgument.VALUE_SIZE: 2,
                ZWaveJSServiceArgument.VALUE_FORMAT: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            blocking=True,
        )

    # Test that we can't include bitmask and value size and value format
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
                ZWaveJSServiceArgument.PARAMETER: 102,
                ZWaveJSServiceArgument.BITMASK: 1,
                ZWaveJSServiceArgument.VALUE: "Fahrenheit",
                ZWaveJSServiceArgument.VALUE_FORMAT: 1,
                ZWaveJSServiceArgument.VALUE_SIZE: 2,
            },
            blocking=True,
        )

    # Test that value size must be 1, 2, or 4 (not 3)
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
                ZWaveJSServiceArgument.PARAMETER: 102,
                ZWaveJSServiceArgument.BITMASK: 1,
                ZWaveJSServiceArgument.VALUE: "Fahrenheit",
                ZWaveJSServiceArgument.VALUE_FORMAT: 1,
                ZWaveJSServiceArgument.VALUE_SIZE: 3,
            },
            blocking=True,
        )

    # Test that a Z-Wave JS device with an invalid node ID, non Z-Wave JS entity,
    # non Z-Wave JS device, invalid device_id, and invalid node_id gets filtered out.
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: [
                AIR_TEMPERATURE_SENSOR,
                non_zwave_js_entity.entity_id,
                "sensor.fake",
            ],
            CommonServiceArgument.DEVICE_ID: [
                zwave_js_device_with_invalid_node_id.id,
                non_zwave_js_device.id,
                "fake_device_id",
            ],
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.BITMASK: "0x01",
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()

    # Test that when a device is awake, we call async_send_command instead of
    # async_send_command_no_wait
    multisensor_6.handle_wake_up(None)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_CONFIG_PARAMETER,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.BITMASK: 1,
            ZWaveJSServiceArgument.VALUE: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command.reset_mock()

    # Test setting config parameter with no valid nodes raises Exception
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.fake",
                ZWaveJSServiceArgument.PARAMETER: 102,
                ZWaveJSServiceArgument.BITMASK: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"

    client.async_send_command_no_wait.reset_mock()
    client.async_send_command.reset_mock()

    caplog.clear()

    cmd_result = SetConfigParameterResult("accepted", {"status": 255})

    # Test accepted return
    with patch(
        "homeassistant.components.zwave_js.services.Endpoint.async_set_raw_config_parameter_value",
        return_value=cmd_result,
    ) as mock_set_raw_config_parameter_value:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: ["siren.indoor_siren_6_tone_id"],
                ZWaveJSServiceArgument.ENDPOINT: 0,
                ZWaveJSServiceArgument.PARAMETER: 32,
                ZWaveJSServiceArgument.VALUE_SIZE: 2,
                ZWaveJSServiceArgument.VALUE_FORMAT: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            blocking=True,
        )
        assert len(mock_set_raw_config_parameter_value.call_args_list) == 1
        assert mock_set_raw_config_parameter_value.call_args[0][0] == 1
        assert mock_set_raw_config_parameter_value.call_args[0][1] == 32
        assert mock_set_raw_config_parameter_value.call_args[1] == {
            "property_key": None,
            "value_size": 2,
            "value_format": 1,
        }

    assert "Set configuration parameter" in caplog.text
    caplog.clear()

    # Test queued return
    cmd_result.status = "queued"
    with patch(
        "homeassistant.components.zwave_js.services.Endpoint.async_set_raw_config_parameter_value",
        return_value=cmd_result,
    ) as mock_set_raw_config_parameter_value:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: ["siren.indoor_siren_6_tone_id"],
                ZWaveJSServiceArgument.ENDPOINT: 0,
                ZWaveJSServiceArgument.PARAMETER: 32,
                ZWaveJSServiceArgument.VALUE_SIZE: 2,
                ZWaveJSServiceArgument.VALUE_FORMAT: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            blocking=True,
        )
        assert len(mock_set_raw_config_parameter_value.call_args_list) == 1
        assert mock_set_raw_config_parameter_value.call_args[0][0] == 1
        assert mock_set_raw_config_parameter_value.call_args[0][1] == 32
        assert mock_set_raw_config_parameter_value.call_args[1] == {
            "property_key": None,
            "value_size": 2,
            "value_format": 1,
        }

    assert "Added command to queue" in caplog.text
    caplog.clear()


async def test_set_config_parameter_gather(
    hass: HomeAssistant,
    client,
    multisensor_6,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
) -> None:
    """Test the set_config_parameter service gather functionality."""
    # Test setting config parameter by property and validate that the first node
    # which triggers an error doesn't prevent the second one to be called.
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                CommonServiceArgument.ENTITY_ID: [
                    AIR_TEMPERATURE_SENSOR,
                    CLIMATE_RADIO_THERMOSTAT_ENTITY,
                ],
                ZWaveJSServiceArgument.PARAMETER: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            blocking=True,
        )

    assert len(client.async_send_command_no_wait.call_args_list) == 0
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 26
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 112,
        "property": 1,
    }
    assert args["value"] == 1

    client.async_send_command.reset_mock()


async def test_bulk_set_config_parameters(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    multisensor_6,
    integration,
) -> None:
    """Test the bulk_set_partial_config_parameters service."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, multisensor_6), integration.entry_id
    )
    assert device

    # Test setting config parameter by property and property_key
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            CommonServiceArgument.DEVICE_ID: device.id,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: 241,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command_no_wait.reset_mock()

    # Test using area ID
    area = area_registry.async_get_or_create("test")
    device_registry.async_update_device(device.id, area_id=area.id)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            ZWaveJSServiceArgument.AREA_ID: area.id,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: 241,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command_no_wait.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: {
                1: 1,
                16: 1,
                32: 1,
                64: 1,
                128: 1,
            },
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command_no_wait.reset_mock()

    # Test using hex values for config parameter values
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: {
                1: "0x1",
                16: "0x1",
                32: "0x1",
                64: "0x1",
                128: "0x1",
            },
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command_no_wait.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: {
                "0x1": 1,
                "0x10": 1,
                "0x20": 1,
                "0x40": 1,
                "0x80": 1,
            },
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command_no_wait.reset_mock()

    # Test that when a device is awake, we call async_send_command instead of
    # async_send_command_no_wait
    multisensor_6.handle_wake_up(None)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: {
                1: 1,
                16: 1,
                32: 1,
                64: 1,
                128: 1,
            },
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command.reset_mock()

    # Test groups get expanded
    assert await async_setup_component(hass, "group", {})
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=[AIR_TEMPERATURE_SENSOR],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
        {
            CommonServiceArgument.ENTITY_ID: "group.test",
            ZWaveJSServiceArgument.PARAMETER: 102,
            ZWaveJSServiceArgument.VALUE: {
                1: 1,
                16: 1,
                32: 1,
                64: 1,
                128: 1,
            },
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command.reset_mock()

    # Test that targets without Z-Wave devices raise an error
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.fake",
                ZWaveJSServiceArgument.PARAMETER: 102,
                ZWaveJSServiceArgument.VALUE: 241,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"
    assert len(client.async_send_command.call_args_list) == 0


async def test_bulk_set_config_parameters_gather(
    hass: HomeAssistant,
    client,
    multisensor_6,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
) -> None:
    """Test the bulk_set_partial_config_parameters service gather functionality."""
    # Test bulk setting config parameter by property and validate that the first node
    # which triggers an error doesn't prevent the second one to be called.
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
            {
                CommonServiceArgument.ENTITY_ID: [
                    CLIMATE_RADIO_THERMOSTAT_ENTITY,
                    AIR_TEMPERATURE_SENSOR,
                ],
                ZWaveJSServiceArgument.PARAMETER: 102,
                ZWaveJSServiceArgument.VALUE: 241,
            },
            blocking=True,
        )

    assert len(client.async_send_command.call_args_list) == 0
    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
    }
    assert args["value"] == 241

    client.async_send_command_no_wait.reset_mock()


async def test_refresh_value(
    hass: HomeAssistant,
    client,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
) -> None:
    """Test the refresh_value service."""
    # Test polling the primary value
    client.async_send_command.return_value = {"result": 2}
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {CommonServiceArgument.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.poll_value"
    assert args["nodeId"] == 26
    assert args["valueId"] == {
        "commandClass": 64,
        "endpoint": 1,
        "property": "mode",
    }

    client.async_send_command.reset_mock()

    # Test polling all watched values
    client.async_send_command.return_value = {"result": 2}
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ZWaveJSServiceArgument.REFRESH_ALL_VALUES: True,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 8

    client.async_send_command.reset_mock()

    # Test polling all watched values using string for boolean
    client.async_send_command.return_value = {"result": 2}
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ZWaveJSServiceArgument.REFRESH_ALL_VALUES: "true",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 8

    client.async_send_command.reset_mock()

    # Test groups get expanded
    assert await async_setup_component(hass, "group", {})
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=[CLIMATE_RADIO_THERMOSTAT_ENTITY],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )
    client.async_send_command.return_value = {"result": 2}
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: "group.test",
            ZWaveJSServiceArgument.REFRESH_ALL_VALUES: "true",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 8

    client.async_send_command.reset_mock()

    # Test polling against an invalid entity raises ServiceValidationError
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.REFRESH_VALUE,
            {CommonServiceArgument.ENTITY_ID: "sensor.fake_entity_id"},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_entities_found"


async def test_set_value(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    climate_danfoss_lc_13,
    integration,
) -> None:
    """Test set_value service."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_danfoss_lc_13), integration.entry_id
    )
    assert device

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: CLIMATE_DANFOSS_LC13_ENTITY,
            ZWaveJSServiceArgument.COMMAND_CLASS: 117,
            ZWaveJSServiceArgument.PROPERTY: "local",
            ZWaveJSServiceArgument.VALUE: 2,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "commandClass": 117,
        "endpoint": 0,
        "property": "local",
    }
    assert args["value"] == 2

    client.async_send_command_no_wait.reset_mock()

    # Test bitmask as value and non bool as bool
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: CLIMATE_DANFOSS_LC13_ENTITY,
            ZWaveJSServiceArgument.COMMAND_CLASS: 117,
            ZWaveJSServiceArgument.PROPERTY: "local",
            ZWaveJSServiceArgument.VALUE: "0x2",
            ZWaveJSServiceArgument.WAIT_FOR_RESULT: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "commandClass": 117,
        "endpoint": 0,
        "property": "local",
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test using area ID
    area = area_registry.async_get_or_create("test")
    device_registry.async_update_device(device.id, area_id=area.id)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_VALUE,
        {
            ZWaveJSServiceArgument.AREA_ID: area.id,
            ZWaveJSServiceArgument.COMMAND_CLASS: 117,
            ZWaveJSServiceArgument.PROPERTY: "local",
            ZWaveJSServiceArgument.VALUE: "0x2",
            ZWaveJSServiceArgument.WAIT_FOR_RESULT: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "commandClass": 117,
        "endpoint": 0,
        "property": "local",
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test groups get expanded
    assert await async_setup_component(hass, "group", {})
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=[CLIMATE_DANFOSS_LC13_ENTITY],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: "group.test",
            ZWaveJSServiceArgument.COMMAND_CLASS: 117,
            ZWaveJSServiceArgument.PROPERTY: "local",
            ZWaveJSServiceArgument.VALUE: "0x2",
            ZWaveJSServiceArgument.WAIT_FOR_RESULT: 1,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "commandClass": 117,
        "endpoint": 0,
        "property": "local",
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test that when a command fails we raise an exception
    client.async_send_command.return_value = {
        "result": {"status": 2, "message": "test"}
    }

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_VALUE,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                ZWaveJSServiceArgument.COMMAND_CLASS: 117,
                ZWaveJSServiceArgument.PROPERTY: "local",
                ZWaveJSServiceArgument.VALUE: 2,
                ZWaveJSServiceArgument.WAIT_FOR_RESULT: True,
            },
            blocking=True,
        )

    assert len(client.async_send_command.call_args_list) == 1

    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 5
    assert args["valueId"] == {
        "commandClass": 117,
        "endpoint": 0,
        "property": "local",
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test missing device and entities keys
    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_VALUE,
            {
                ZWaveJSServiceArgument.COMMAND_CLASS: 117,
                ZWaveJSServiceArgument.PROPERTY: "local",
                ZWaveJSServiceArgument.VALUE: 2,
                ZWaveJSServiceArgument.WAIT_FOR_RESULT: True,
            },
            blocking=True,
        )

    # Test setting a value with no valid nodes raises Exception
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.fake",
                ZWaveJSServiceArgument.COMMAND_CLASS: 117,
                ZWaveJSServiceArgument.PROPERTY: "local",
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"


async def test_set_value_string(
    hass: HomeAssistant, client, climate_danfoss_lc_13, lock_schlage_be469, integration
) -> None:
    """Test set_value service converts number to string when needed."""

    # Test that number gets converted to a string when needed
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: SCHLAGE_BE469_LOCK_ENTITY,
            ZWaveJSServiceArgument.COMMAND_CLASS: 99,
            ZWaveJSServiceArgument.PROPERTY: "userCode",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: 12345,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == lock_schlage_be469.node_id
    assert args["valueId"] == {
        "commandClass": 99,
        "endpoint": 0,
        "property": "userCode",
        "propertyKey": 1,
    }
    assert args["value"] == "12345"


async def test_set_value_options(
    hass: HomeAssistant, client, aeon_smart_switch_6, integration
) -> None:
    """Test set_value service with options."""
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: AEON_SMART_SWITCH_LIGHT_ENTITY,
            ZWaveJSServiceArgument.COMMAND_CLASS: 37,
            ZWaveJSServiceArgument.PROPERTY: "targetValue",
            ZWaveJSServiceArgument.VALUE: 2,
            ZWaveJSServiceArgument.OPTIONS: {"transitionDuration": 1},
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == aeon_smart_switch_6.node_id
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 37,
        "property": "targetValue",
    }
    assert args["value"] == 2
    assert args["options"] == {"transitionDuration": 1}

    client.async_send_command.reset_mock()


async def test_set_value_gather(
    hass: HomeAssistant,
    client,
    multisensor_6,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
) -> None:
    """Test the set_value service gather functionality."""
    # Test setting value by property and validate that the first node
    # which triggers an error doesn't prevent the second one to be called.
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: [
                    CLIMATE_RADIO_THERMOSTAT_ENTITY,
                    AIR_TEMPERATURE_SENSOR,
                ],
                ZWaveJSServiceArgument.COMMAND_CLASS: 112,
                ZWaveJSServiceArgument.PROPERTY: 102,
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            blocking=True,
        )

    assert len(client.async_send_command.call_args_list) == 0
    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 52
    assert args["valueId"] == {
        "commandClass": 112,
        "endpoint": 0,
        "property": 102,
        "propertyKey": 1,
    }
    assert args["value"] == 1

    client.async_send_command_no_wait.reset_mock()


async def test_multicast_set_value(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    climate_danfoss_lc_13,
    climate_eurotronic_spirit_z,
    integration,
) -> None:
    """Test multicast_set_value service."""
    # Test successful multicast call
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: [
                CLIMATE_DANFOSS_LC13_ENTITY,
                CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
            ],
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.PROPERTY: "setpoint",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: 2,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "multicast_group.set_value"
    assert args["nodeIDs"] == [
        climate_eurotronic_spirit_z.node_id,
        climate_danfoss_lc_13.node_id,
    ]
    assert args["valueId"] == {
        "commandClass": 67,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test successful multicast call with hex value
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: [
                CLIMATE_DANFOSS_LC13_ENTITY,
                CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
            ],
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.PROPERTY: "setpoint",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: "0x2",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "multicast_group.set_value"
    assert args["nodeIDs"] == [
        climate_eurotronic_spirit_z.node_id,
        climate_danfoss_lc_13.node_id,
    ]
    assert args["valueId"] == {
        "commandClass": 67,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test using area ID
    device_eurotronic = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_eurotronic_spirit_z), integration.entry_id
    )
    assert device_eurotronic
    device_danfoss = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_danfoss_lc_13), integration.entry_id
    )
    assert device_danfoss
    area = area_registry.async_get_or_create("test")
    device_registry.async_update_device(device_eurotronic.id, area_id=area.id)
    device_registry.async_update_device(device_danfoss.id, area_id=area.id)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            ZWaveJSServiceArgument.AREA_ID: area.id,
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.PROPERTY: "setpoint",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: "0x2",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "multicast_group.set_value"
    assert args["nodeIDs"] == [
        climate_eurotronic_spirit_z.node_id,
        climate_danfoss_lc_13.node_id,
    ]
    assert args["valueId"] == {
        "commandClass": 67,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test groups get expanded for multicast call
    assert await async_setup_component(hass, "group", {})
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=[CLIMATE_DANFOSS_LC13_ENTITY, CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: "group.test",
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.PROPERTY: "setpoint",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: "0x2",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "multicast_group.set_value"
    assert args["nodeIDs"] == [
        climate_eurotronic_spirit_z.node_id,
        climate_danfoss_lc_13.node_id,
    ]
    assert args["valueId"] == {
        "commandClass": 67,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test successful broadcast call
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            ZWaveJSServiceArgument.BROADCAST: True,
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.PROPERTY: "setpoint",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: 2,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "broadcast_node.set_value"
    assert args["valueId"] == {
        "commandClass": 67,
        "property": "setpoint",
        "propertyKey": 1,
    }
    assert args["value"] == 2

    client.async_send_command.reset_mock()

    # Test sending one node without broadcast uses the node.set_value command instead
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: CLIMATE_DANFOSS_LC13_ENTITY,
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.PROPERTY: "setpoint",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: 2,
        },
        blocking=True,
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.set_value"

    client.async_send_command_no_wait.reset_mock()

    # Test no device, entity, or broadcast flag raises error
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )

    # Test that targets without Z-Wave devices raise an error
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.fake",
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"

    # Test that when a command is unsuccessful we raise an exception
    client.async_send_command.return_value = {
        "result": {"status": 2, "message": "test"}
    }

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: [
                    CLIMATE_DANFOSS_LC13_ENTITY,
                    CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
                ],
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )

    client.async_send_command.reset_mock()

    # Test that when we get an exception from the library we raise an exception
    client.async_send_command.side_effect = FailedZWaveCommand("test", 12, "test")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: [
                    CLIMATE_DANFOSS_LC13_ENTITY,
                    CLIMATE_EUROTRONICS_SPIRIT_Z_ENTITY,
                ],
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )

    client.async_send_command.reset_mock()

    # Create a fake node with a different home ID from a real node and patch it into
    # return of helper function to check the validation for two nodes having different
    # home IDs
    diff_network_node = MagicMock()
    diff_network_node.client.driver.controller.home_id.return_value = "diff_home_id"

    with (
        pytest.raises(ServiceValidationError) as exc_info,
        patch(
            "homeassistant.components.zwave_js.helpers.async_get_node_from_device_id",
            side_effect=(climate_danfoss_lc_13, diff_network_node),
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: [
                    CLIMATE_DANFOSS_LC13_ENTITY,
                ],
                CommonServiceArgument.DEVICE_ID: "fake_device_id",
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "multicast_different_networks"

    # Test that a target node without a ready driver raises an error
    no_driver_node = MagicMock()
    no_driver_node.client.driver = None

    with (
        pytest.raises(HomeAssistantError) as exc_info,
        patch(
            "homeassistant.components.zwave_js.helpers.async_get_node_from_device_id",
            side_effect=(climate_danfoss_lc_13, no_driver_node),
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                CommonServiceArgument.ENTITY_ID: [
                    CLIMATE_DANFOSS_LC13_ENTITY,
                ],
                CommonServiceArgument.DEVICE_ID: "fake_device_id",
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "driver_not_ready"

    # Test that when there are multiple zwave_js config entries, service will fail
    # without devices or entities
    new_entry = MockConfigEntry(domain=DOMAIN)
    new_entry.add_to_hass(hass)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                ZWaveJSServiceArgument.BROADCAST: True,
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.PROPERTY: "setpoint",
                ZWaveJSServiceArgument.PROPERTY_KEY: 1,
                ZWaveJSServiceArgument.VALUE: 2,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "multicast_broadcast_requires_target"


async def test_multicast_set_value_options(
    hass: HomeAssistant,
    client,
    bulb_6_multi_color,
    light_color_null_values,
    integration,
) -> None:
    """Test multicast_set_value service with options."""
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: [
                BULB_6_MULTI_COLOR_LIGHT_ENTITY,
                "light.dining_room_repeater",
            ],
            ZWaveJSServiceArgument.COMMAND_CLASS: 51,
            ZWaveJSServiceArgument.PROPERTY: "targetColor",
            ZWaveJSServiceArgument.VALUE: (
                '{ "warmWhite": 0, "coldWhite": 0, "red": 255, "green": 0, "blue": 0 }'
            ),
            ZWaveJSServiceArgument.OPTIONS: {"transitionDuration": 1},
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "multicast_group.set_value"
    assert args["nodeIDs"] == [
        bulb_6_multi_color.node_id,
        light_color_null_values.node_id,
    ]
    assert args["valueId"] == {
        "commandClass": 51,
        "property": "targetColor",
    }
    assert (
        args["value"]
        == '{ "warmWhite": 0, "coldWhite": 0, "red": 255, "green": 0, "blue": 0 }'
    )
    assert args["options"] == {"transitionDuration": 1}

    client.async_send_command.reset_mock()


async def test_multicast_set_value_string(
    hass: HomeAssistant,
    client,
    lock_id_lock_as_id150,
    lock_schlage_be469,
    integration,
) -> None:
    """Test multicast_set_value service converts number to string when needed."""
    client.async_send_command.return_value = {"result": {"status": 255}}

    # Test that number gets converted to a string when needed
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.MULTICAST_SET_VALUE,
        {
            ZWaveJSServiceArgument.BROADCAST: True,
            ZWaveJSServiceArgument.COMMAND_CLASS: 99,
            ZWaveJSServiceArgument.PROPERTY: "userCode",
            ZWaveJSServiceArgument.PROPERTY_KEY: 1,
            ZWaveJSServiceArgument.VALUE: 12345,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "broadcast_node.set_value"
    assert args["valueId"] == {
        "commandClass": 99,
        "property": "userCode",
        "propertyKey": 1,
    }
    assert args["value"] == "12345"


async def test_ping(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    climate_danfoss_lc_13,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test ping service."""
    device_radio_thermostat = device_registry.async_get_device_by_identifier(
        get_device_id(
            client.driver, climate_radio_thermostat_ct100_plus_different_endpoints
        ),
        integration.entry_id,
    )
    assert device_radio_thermostat
    device_danfoss = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_danfoss_lc_13), integration.entry_id
    )
    assert device_danfoss

    client.async_send_command.return_value = {"responded": True}

    # Test successful ping call
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {
            CommonServiceArgument.ENTITY_ID: [
                CLIMATE_DANFOSS_LC13_ENTITY,
                CLIMATE_RADIO_THERMOSTAT_ENTITY,
            ],
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.ping"
    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_ping_action")
    assert issue
    assert issue.breaks_in_ha_version == "2027.6.0"
    assert issue.translation_placeholders == {"action": "zwave_js.ping"}
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )
    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()

    # Test successful ping call with devices
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {
            CommonServiceArgument.DEVICE_ID: [
                device_radio_thermostat.id,
                device_danfoss.id,
            ],
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.ping"
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )
    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()

    # Test successful ping call with area
    area = area_registry.async_get_or_create("test")
    device_registry.async_update_device(device_radio_thermostat.id, area_id=area.id)
    device_registry.async_update_device(device_danfoss.id, area_id=area.id)
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {ZWaveJSServiceArgument.AREA_ID: area.id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.ping"
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )
    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()

    # Test groups get expanded for multicast call
    assert await async_setup_component(hass, "group", {})
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=[CLIMATE_DANFOSS_LC13_ENTITY, CLIMATE_RADIO_THERMOSTAT_ENTITY],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )
    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {
            CommonServiceArgument.ENTITY_ID: "group.test",
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 2
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.ping"
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )
    args = client.async_send_command.call_args_list[1][0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()

    # Test no device or entity raises error
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.PING,
            {},
            blocking=True,
        )

    # Test that targets without Z-Wave devices raise an error
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.PING,
            {CommonServiceArgument.ENTITY_ID: "sensor.fake"},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"
    assert len(client.async_send_command.call_args_list) == 0

    client.async_send_command.reset_mock()
    client.async_send_command.side_effect = FailedZWaveCommand("test", 1, "test")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.PING,
            {
                CommonServiceArgument.ENTITY_ID: CLIMATE_RADIO_THERMOSTAT_ENTITY,
            },
            blocking=True,
        )


async def test_invoke_cc_api(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    climate_danfoss_lc_13,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
) -> None:
    """Test invoke_cc_api service."""
    device_radio_thermostat = device_registry.async_get_device_by_identifier(
        get_device_id(
            client.driver, climate_radio_thermostat_ct100_plus_different_endpoints
        ),
        integration.entry_id,
    )
    assert device_radio_thermostat
    device_danfoss = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_danfoss_lc_13), integration.entry_id
    )
    assert device_danfoss

    # Test successful invoke_cc_api call with a static endpoint
    client.async_send_command.return_value = {"response": True}
    client.async_send_command_no_wait.return_value = {"response": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.INVOKE_CC_API,
        {
            CommonServiceArgument.DEVICE_ID: [
                device_radio_thermostat.id,
                device_danfoss.id,
            ],
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.ENDPOINT: 0,
            ZWaveJSServiceArgument.METHOD_NAME: "someMethod",
            ZWaveJSServiceArgument.PARAMETERS: [1, 2],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 67
    assert args["endpoint"] == 0
    assert args["methodName"] == "someMethod"
    assert args["args"] == [1, 2]
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 67
    assert args["endpoint"] == 0
    assert args["methodName"] == "someMethod"
    assert args["args"] == [1, 2]
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()
    client.async_send_command_no_wait.reset_mock()

    # Test successful invoke_cc_api call without an endpoint (include area)
    area = area_registry.async_get_or_create("test")
    device_registry.async_update_device(device_danfoss.id, area_id=area.id)

    client.async_send_command.return_value = {"response": True}
    client.async_send_command_no_wait.return_value = {"response": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.INVOKE_CC_API,
        {
            ZWaveJSServiceArgument.AREA_ID: area.id,
            CommonServiceArgument.DEVICE_ID: [
                device_radio_thermostat.id,
                "fake_device_id",
            ],
            CommonServiceArgument.ENTITY_ID: [
                "sensor.not_real",
                "select.living_connect_z_thermostat_local_protection_state",
                "sensor.living_connect_z_thermostat_node_status",
            ],
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.METHOD_NAME: "someMethod",
            ZWaveJSServiceArgument.PARAMETERS: [1, 2],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 67
    assert args["endpoint"] == 0
    assert args["methodName"] == "someMethod"
    assert args["args"] == [1, 2]
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 67
    assert args["endpoint"] == 0
    assert args["methodName"] == "someMethod"
    assert args["args"] == [1, 2]
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()
    client.async_send_command_no_wait.reset_mock()

    # Test failed invoke_cc_api call on one node. We return the error on
    # the first node in the call to make sure that gather works as expected
    client.async_send_command.return_value = {"response": True}
    client.async_send_command_no_wait.side_effect = FailedZWaveCommand(
        "test", 12, "test"
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.INVOKE_CC_API,
            {
                CommonServiceArgument.DEVICE_ID: [
                    device_danfoss.id,
                    device_radio_thermostat.id,
                ],
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.ENDPOINT: 0,
                ZWaveJSServiceArgument.METHOD_NAME: "someMethod",
                ZWaveJSServiceArgument.PARAMETERS: [1, 2],
            },
            blocking=True,
        )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 67
    assert args["endpoint"] == 0
    assert args["methodName"] == "someMethod"
    assert args["args"] == [1, 2]
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 67
    assert args["endpoint"] == 0
    assert args["methodName"] == "someMethod"
    assert args["args"] == [1, 2]
    assert args["nodeId"] == climate_danfoss_lc_13.node_id

    client.async_send_command.reset_mock()
    client.async_send_command_no_wait.reset_mock()

    # Test that targets without Z-Wave devices raise an error
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.INVOKE_CC_API,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.fake",
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.METHOD_NAME: "someMethod",
                ZWaveJSServiceArgument.PARAMETERS: [1, 2],
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"
    assert len(client.async_send_command.call_args_list) == 0
    assert len(client.async_send_command_no_wait.call_args_list) == 0


@pytest.mark.parametrize(
    "value_id_suffix",
    [
        pytest.param("112-0-999", id="removed_value"),
        pytest.param("112-00-1-00-00", id="legacy_2021_3_0_format"),
    ],
)
async def test_invoke_cc_api_entity_with_missing_value(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    climate_radio_thermostat_ct100_plus_different_endpoints: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    value_id_suffix: str,
) -> None:
    """Test invoke_cc_api skips an entity whose value is missing on the node."""
    node = climate_radio_thermostat_ct100_plus_different_endpoints
    device = device_registry.async_get_device_by_identifier(
        identifier=get_device_id(driver=client.driver, node=node),
        config_entry_id=integration.entry_id,
    )
    assert device
    value_id = f"{node.node_id}-{value_id_suffix}"
    assert value_id not in node.values
    orphaned_entry = entity_registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id=get_unique_id(driver=client.driver, value_id=value_id),
        config_entry=integration,
        device_id=device.id,
    )
    client.async_send_command.return_value = {"response": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.INVOKE_CC_API,
        {
            CommonServiceArgument.DEVICE_ID: [device.id],
            CommonServiceArgument.ENTITY_ID: [orphaned_entry.entity_id],
            ZWaveJSServiceArgument.COMMAND_CLASS: 67,
            ZWaveJSServiceArgument.METHOD_NAME: "someMethod",
            ZWaveJSServiceArgument.PARAMETERS: [1, 2],
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    assert client.async_send_command.call_args[0][0] == {
        "command": "endpoint.invoke_cc_api",
        "nodeId": node.node_id,
        "endpoint": 0,
        "commandClass": 67,
        "methodName": "someMethod",
        "args": [1, 2],
    }
    assert len(client.async_send_command_no_wait.call_args_list) == 0
    assert (
        f"Skipping entity {orphaned_entry.entity_id} as its value {value_id} "
        f"was not found on node {node.node_id}"
    ) in caplog.text


async def test_refresh_notifications(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    zen_31,
    multisensor_6,
    integration,
) -> None:
    """Test refresh_notifications service."""
    zen_31_device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, zen_31), integration.entry_id
    )
    assert zen_31_device
    multisensor_6_device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, multisensor_6), integration.entry_id
    )
    assert multisensor_6_device

    area = area_registry.async_get_or_create("test")
    device_registry.async_update_device(zen_31_device.id, area_id=area.id)

    # Test successful refresh_notifications call
    client.async_send_command.return_value = {"response": True}
    client.async_send_command_no_wait.return_value = {"response": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_NOTIFICATIONS,
        {
            ZWaveJSServiceArgument.AREA_ID: area.id,
            CommonServiceArgument.DEVICE_ID: [
                zen_31_device.id,
                multisensor_6_device.id,
            ],
            ZWaveJSServiceArgument.NOTIFICATION_TYPE: 1,
            ZWaveJSServiceArgument.NOTIFICATION_EVENT: 2,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 113
    assert args["endpoint"] == 0
    assert args["methodName"] == "get"
    assert args["args"] == [{"notificationType": 1, "notificationEvent": 2}]
    assert args["nodeId"] == zen_31.node_id

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 113
    assert args["endpoint"] == 0
    assert args["methodName"] == "get"
    assert args["args"] == [{"notificationType": 1, "notificationEvent": 2}]
    assert args["nodeId"] == multisensor_6.node_id

    client.async_send_command.reset_mock()
    client.async_send_command_no_wait.reset_mock()

    # Test failed refresh_notifications call on one node. We return the error on
    # the first node in the call to make sure that gather works as expected
    client.async_send_command.return_value = {"response": True}
    client.async_send_command_no_wait.side_effect = FailedZWaveCommand(
        "test", 12, "test"
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.REFRESH_NOTIFICATIONS,
            {
                CommonServiceArgument.DEVICE_ID: [
                    multisensor_6_device.id,
                    zen_31_device.id,
                ],
                ZWaveJSServiceArgument.NOTIFICATION_TYPE: 1,
            },
            blocking=True,
        )
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 113
    assert args["endpoint"] == 0
    assert args["methodName"] == "get"
    assert args["args"] == [{"notificationType": 1}]
    assert args["nodeId"] == zen_31.node_id

    assert len(client.async_send_command_no_wait.call_args_list) == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "endpoint.invoke_cc_api"
    assert args["commandClass"] == 113
    assert args["endpoint"] == 0
    assert args["methodName"] == "get"
    assert args["args"] == [{"notificationType": 1}]
    assert args["nodeId"] == multisensor_6.node_id

    client.async_send_command.reset_mock()
    client.async_send_command_no_wait.reset_mock()

    # Test that targets without Z-Wave devices raise an error
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.REFRESH_NOTIFICATIONS,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.fake",
                ZWaveJSServiceArgument.NOTIFICATION_TYPE: 1,
            },
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"
    assert len(client.async_send_command.call_args_list) == 0
    assert len(client.async_send_command_no_wait.call_args_list) == 0


@pytest.mark.parametrize(
    "target", [CommonServiceArgument.ENTITY_ID, CommonServiceArgument.DEVICE_ID]
)
@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        pytest.param(
            ZWaveJSService.SET_CONFIG_PARAMETER,
            {
                ZWaveJSServiceArgument.PARAMETER: 102,
                ZWaveJSServiceArgument.BITMASK: 1,
                ZWaveJSServiceArgument.VALUE: 1,
            },
            id="set_config_parameter",
        ),
        pytest.param(
            ZWaveJSService.REFRESH_NOTIFICATIONS,
            {ZWaveJSServiceArgument.NOTIFICATION_TYPE: 1},
            id="refresh_notifications",
        ),
        pytest.param(ZWaveJSService.PING, {}, id="ping"),
        pytest.param(
            ZWaveJSService.BULK_SET_PARTIAL_CONFIG_PARAMETERS,
            {ZWaveJSServiceArgument.PARAMETER: 102, ZWaveJSServiceArgument.VALUE: 241},
            id="bulk_set_partial_config_parameters",
        ),
        pytest.param(
            ZWaveJSService.INVOKE_CC_API,
            {
                ZWaveJSServiceArgument.COMMAND_CLASS: 67,
                ZWaveJSServiceArgument.METHOD_NAME: "someMethod",
                ZWaveJSServiceArgument.PARAMETERS: [1, 2],
            },
            id="invoke_cc_api",
        ),
        pytest.param(
            ZWaveJSService.SET_VALUE,
            {
                ZWaveJSServiceArgument.COMMAND_CLASS: 117,
                ZWaveJSServiceArgument.PROPERTY: "local",
                ZWaveJSServiceArgument.VALUE: 2,
            },
            id="set_value",
        ),
        pytest.param(
            ZWaveJSService.MULTICAST_SET_VALUE,
            {
                ZWaveJSServiceArgument.COMMAND_CLASS: 117,
                ZWaveJSServiceArgument.PROPERTY: "local",
                ZWaveJSServiceArgument.VALUE: 2,
            },
            id="multicast_set_value",
        ),
    ],
)
async def test_service_driver_not_ready(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    multisensor_6: MagicMock,
    integration: MockConfigEntry,
    target: str,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test a service call fails with a runtime error while the driver is not ready."""
    entity_entry = entity_registry.async_get(AIR_TEMPERATURE_SENSOR)
    assert entity_entry
    targets = {
        CommonServiceArgument.ENTITY_ID: AIR_TEMPERATURE_SENSOR,
        CommonServiceArgument.DEVICE_ID: entity_entry.device_id,
    }

    with (
        patch.object(client, "driver", None),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {target: targets[target], **service_data},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "driver_not_ready"


async def test_ping_device_kept_after_node_replace(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_danfoss_lc_13: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a device kept after a node replace doesn't target the new node."""
    node = climate_danfoss_lc_13
    # The device of the replaced node only keeps its hardware identifier.
    kept_device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={(DOMAIN, f"{get_device_id(client.driver, node)[1]}-0:0:0")},
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.PING,
            {CommonServiceArgument.DEVICE_ID: kept_device.id},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_nodes_found"
    assert client.async_send_command.call_count == 0


@pytest.mark.parametrize(
    "identifier",
    [
        # A device kept after a node replace only has the hardware identifier.
        "{node_device_id}-0:0:0",
        # A SmartStart placeholder.
        "provision_12345-67890",
    ],
)
async def test_ping_area_with_device_without_node(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_danfoss_lc_13: Node,
    integration: MockConfigEntry,
    identifier: str,
) -> None:
    """Test an area with a Z-Wave device without a node targets the other nodes."""
    node = climate_danfoss_lc_13
    area = area_registry.async_create("test")
    node_device_identifier = get_device_id(client.driver, node)
    node_device = device_registry.async_get_device_by_identifier(
        node_device_identifier, integration.entry_id
    )
    assert node_device
    device_registry.async_update_device(node_device.id, area_id=area.id)
    device_without_node = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={
            (DOMAIN, identifier.format(node_device_id=node_device_identifier[1]))
        },
    )
    device_registry.async_update_device(device_without_node.id, area_id=area.id)
    client.async_send_command.return_value = {"responded": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {ZWaveJSServiceArgument.AREA_ID: area.id},
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == node.node_id


async def test_ping_area_with_entity_without_node(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    climate_danfoss_lc_13: Node,
    integration: MockConfigEntry,
) -> None:
    """Test an area with an entity of a device without a node targets the other nodes."""
    node = climate_danfoss_lc_13
    area = area_registry.async_create("test")
    node_device_identifier = get_device_id(client.driver, node)
    node_device = device_registry.async_get_device_by_identifier(
        node_device_identifier, integration.entry_id
    )
    assert node_device
    device_registry.async_update_device(node_device.id, area_id=area.id)
    # The device of the replaced node only keeps its hardware identifier.
    kept_device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={(DOMAIN, f"{node_device_identifier[1]}-0:0:0")},
    )
    kept_entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "kept_sensor",
        config_entry=integration,
        device_id=kept_device.id,
        original_name="Kept sensor",
    )
    entity_registry.async_update_entity(kept_entity.entity_id, area_id=area.id)
    client.async_send_command.return_value = {"responded": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {ZWaveJSServiceArgument.AREA_ID: area.id},
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == node.node_id


async def test_ping_area_with_device_of_unloaded_entry(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    climate_danfoss_lc_13: Node,
    integration: MockConfigEntry,
) -> None:
    """Test an area with a device of an unloaded entry targets the other nodes."""
    node = climate_danfoss_lc_13
    area = area_registry.async_create("test")
    node_device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert node_device
    device_registry.async_update_device(node_device.id, area_id=area.id)
    unloaded_entry = MockConfigEntry(domain=DOMAIN, unique_id="1234")
    unloaded_entry.add_to_hass(hass)
    unloaded_device = device_registry.async_get_or_create(
        config_entry_id=unloaded_entry.entry_id,
        identifiers={(DOMAIN, "1234-5")},
    )
    device_registry.async_update_device(unloaded_device.id, area_id=area.id)
    client.async_send_command.return_value = {"responded": True}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.PING,
        {ZWaveJSServiceArgument.AREA_ID: area.id},
        blocking=True,
    )

    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.ping"
    assert args["nodeId"] == node.node_id
