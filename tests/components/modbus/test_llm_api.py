"""Tests for the Modbus LLM API."""

from typing import Any
from unittest.mock import AsyncMock

from modbus_connection import ModbusSerialParams, ModbusTcpParams
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant.components.modbus import DOMAIN, async_get_unit
from homeassistant.config_entries import ConfigFlow
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LIST_CONNECTIONS_TOOL = "modbus__list_connections"

YAML_HUB = {
    "name": "yaml_hub",
    "type": "tcp",
    "host": "gateway.local",
    "port": 502,
    "sensors": [
        {"name": "on unit 3", "address": 10, "slave": 3},
        {"name": "on the default unit", "address": 12},
    ],
}


class MockFlow(ConfigFlow):
    """A config flow for the integration that uses the connections."""


async def _async_get_api(
    hass: HomeAssistant, user: MockUser, api_id: str = DOMAIN
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant, hass_admin_user: MockUser, name: str
) -> Any:
    """Call a tool of the Modbus API."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    result = await llm_api.async_call_tool(llm.ToolInput(tool_name=name, tool_args={}))
    return result.data


async def test_api(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test the API has the tool, and only for admin users."""
    assert await async_setup_component(hass, DOMAIN, {})

    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "Modbus"
    assert [tool.name for tool in llm_api.tools] == [LIST_CONNECTIONS_TOOL]
    assert llm_api.tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


async def test_no_api_when_setup_fails(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the API is not registered when the YAML hubs cannot be set up."""
    # A hub without entities fails the setup
    hub = {key: value for key, value in YAML_HUB.items() if key != "sensors"}
    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: [hub]})

    with pytest.raises(HomeAssistantError, match="API modbus not found"):
        await _async_get_api(hass, hass_admin_user)


async def test_not_in_home_assistant_api(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tool is not in the Home Assistant API."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


async def test_list_connections(
    hass: HomeAssistant, hass_admin_user: MockUser, mock_pymodbus: AsyncMock
) -> None:
    """Test the shared connections and the YAML hubs are listed with their users."""
    mock_pymodbus.connected = True
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: [YAML_HUB]})
    mock_integration(
        hass, MockModule("test", async_setup_entry=AsyncMock(return_value=None))
    )
    mock_platform(hass, "test.config_flow")
    inverter = MockConfigEntry(domain="test", title="Inverter")
    meter = MockConfigEntry(domain="test", title="Meter")
    with mock_config_flow("test", MockFlow):
        for entry in (inverter, meter):
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)

    gateway = ModbusTcpParams(host="gateway.local", port=502)
    async_get_unit(hass, inverter, gateway, 1)
    async_get_unit(hass, inverter, gateway, 2)
    async_get_unit(hass, meter, gateway, 5)
    async_get_unit(
        hass, meter, ModbusSerialParams(device="/dev/ttyUSB0", baudrate=9600), 1
    )

    result = await _async_call_tool(hass, hass_admin_user, LIST_CONNECTIONS_TOOL)

    assert result == {
        "connections": [
            {
                "type": "tcp",
                "address": "gateway.local",
                "port": 502,
                "connected": False,
                "used_by": [
                    {
                        "config_entry_id": inverter.entry_id,
                        "domain": "test",
                        "title": "Inverter",
                        "unit_ids": [1, 2],
                    },
                    {
                        "config_entry_id": meter.entry_id,
                        "domain": "test",
                        "title": "Meter",
                        "unit_ids": [5],
                    },
                ],
            },
            {
                "type": "serial",
                "address": "/dev/ttyUSB0",
                "port": None,
                "connected": False,
                "used_by": [
                    {
                        "config_entry_id": meter.entry_id,
                        "domain": "test",
                        "title": "Meter",
                        "unit_ids": [1],
                    }
                ],
            },
            # The YAML hub talks to the same gateway over a connection of its own
            {
                "type": "tcp",
                "address": "gateway.local",
                "port": 502,
                "connected": True,
                "used_by": [{"hub": "yaml_hub", "unit_ids": [1, 3]}],
            },
        ]
    }


async def test_list_connections_removed_entry(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a connection is listed when the entry that holds it is gone."""
    assert await async_setup_component(hass, DOMAIN, {})
    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=AsyncMock(return_value=None),
            async_unload_entry=AsyncMock(return_value=False),
        ),
    )
    mock_platform(hass, "test.config_flow")
    entry = MockConfigEntry(domain="test", title="Inverter")
    entry.add_to_hass(hass)
    with mock_config_flow("test", MockFlow):
        assert await hass.config_entries.async_setup(entry.entry_id)
        async_get_unit(hass, entry, ModbusTcpParams(host="gateway.local", port=502), 1)
        # The unload fails, so the entry does not give up its unit
        await hass.config_entries.async_remove(entry.entry_id)

    result = await _async_call_tool(hass, hass_admin_user, LIST_CONNECTIONS_TOOL)

    assert result["connections"][0]["used_by"] == [
        {
            "config_entry_id": entry.entry_id,
            "domain": None,
            "title": None,
            "unit_ids": [1],
        }
    ]


async def test_list_connections_none(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an empty list is returned when nothing uses Modbus."""
    assert await async_setup_component(hass, DOMAIN, {})

    result = await _async_call_tool(hass, hass_admin_user, LIST_CONNECTIONS_TOOL)

    assert result == {"connections": []}
