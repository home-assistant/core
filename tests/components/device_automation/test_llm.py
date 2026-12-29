"""Tests for the device automation LLM tools."""

import json
from typing import Any

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.device_automation import DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm
from homeassistant.setup import async_setup_component

TOOL_NAME = "device_automation__get_automations"


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test",
        context=None,
        language="*",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
async def llm_api(
    hass: HomeAssistant, hass_admin_user: MockUser, llm_context: llm.LLMContext
) -> llm.APIInstance:
    """Set up the integration and return the Home Assistant LLM API."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


@pytest.fixture
def device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> str:
    """Create a device with a light and a number and return its ID."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "light")}
    )
    entity_registry.async_get_or_create(
        "light",
        "test",
        "light",
        config_entry=config_entry,
        device_id=device.id,
    )
    entity_registry.async_get_or_create(
        "number",
        "test",
        "number",
        config_entry=config_entry,
        device_id=device.id,
    )
    return device.id


async def _call(llm_api: llm.APIInstance, **tool_args: Any) -> dict[str, Any]:
    """Call the tool and return its data."""
    result = await llm_api.async_call_tool(llm.ToolInput(TOOL_NAME, tool_args))
    assert not result.error
    return result.data


async def test_tool_exposure_and_schema(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, llm_context)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


async def test_get_automations(
    llm_api: llm.APIInstance,
    device_id: str,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the triggers, conditions and actions of a device are returned."""
    result = await _call(llm_api, device_id=device_id)

    # The registries make random IDs
    result_json = json.dumps(result).replace(device_id, "<device_id>")
    for domain in ("light", "number"):
        entity_entry_id = entity_registry.async_get(
            entity_registry.async_get_entity_id(domain, "test", domain)
        ).id
        result_json = result_json.replace(entity_entry_id, f"<{domain}_entry_id>")
    result = json.loads(result_json)
    # The device automations of the domains come in a random order
    for key in ("triggers", "conditions", "actions"):
        result[key].sort(key=lambda item: (item["domain"], item["type"]))
    assert result == snapshot


@pytest.mark.parametrize("automation_type", ["triggers", "conditions", "actions"])
async def test_get_automations_of_type(
    llm_api: llm.APIInstance, device_id: str, automation_type: str
) -> None:
    """Test only the automations of the given type are returned."""
    result = await _call(llm_api, device_id=device_id, type=automation_type)

    assert set(result) == {"device_id", automation_type}
    assert result[automation_type]


async def test_device_not_found(llm_api: llm.APIInstance) -> None:
    """Test an error is raised for an unknown device."""
    with pytest.raises(HomeAssistantError, match="^Device 'unknown' not found.$"):
        await llm_api.async_call_tool(
            llm.ToolInput(TOOL_NAME, {"device_id": "unknown"})
        )
