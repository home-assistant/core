"""Tests for the homeassistant LLM tools platform."""

from enum import StrEnum
from typing import Any
from unittest.mock import patch

import probatio
from probatio import to_openapi
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import llm as llm_component
from homeassistant.components.homeassistant import llm as ha_llm
from homeassistant.components.homeassistant.exposed_entities import (
    async_expose_entity,
    async_should_expose,
)
from homeassistant.components.homeassistant.llm import async_get_exposed_entities
from homeassistant.core import (
    Context,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    llm,
)
from homeassistant.helpers.service import async_set_service_schema
from homeassistant.setup import async_setup_component

ENTITY_ID = "light.kitchen"
RENDER_TEMPLATE_TOOL = "homeassistant__render_template"
SEARCH_ACTIONS_TOOL = "homeassistant__search_actions"
CALL_ACTION_TOOL = "homeassistant__call_action"
GET_EXPOSED_ENTITIES_TOOL = "homeassistant__get_exposed_entities"
EXPOSE_ENTITIES_TOOL = "homeassistant__expose_entities"
SET_EXPOSE_NEW_ENTITIES_TOOL = "homeassistant__set_expose_new_entities"


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations and expose an entity."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "llm", {})
    hass.states.async_set(ENTITY_ID, "on", {"friendly_name": "Kitchen Light"})
    async_expose_entity(hass, "conversation", ENTITY_ID, True)
    await hass.async_block_till_done()


def _llm_context() -> llm.LLMContext:
    """Return an LLM context for the conversation assistant."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="*",
        assistant="conversation",
        device_id=None,
    )


async def test_live_context_always_offered(hass: HomeAssistant) -> None:
    """Test homeassistant__GetLiveContext is offered even when nothing is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert "homeassistant__GetLiveContext" in [tool.name for tool in result.tools]


async def test_no_tools_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    assert ha_llm.async_get_tools(hass, _llm_context(), "other") is None


async def test_home_assistant_api_tools(hass: HomeAssistant) -> None:
    """Test the platform offers its tools to the Home Assistant API."""
    result = ha_llm.async_get_tools(hass, _llm_context(), llm.LLM_API_HOME_ASSISTANT)
    assert [tool.name for tool in result.tools] == [
        RENDER_TEMPLATE_TOOL,
        SEARCH_ACTIONS_TOOL,
        CALL_ACTION_TOOL,
        GET_EXPOSED_ENTITIES_TOOL,
        EXPOSE_ENTITIES_TOOL,
        SET_EXPOSE_NEW_ENTITIES_TOOL,
    ]
    assert result.prompt is None


async def _async_render_template(
    hass: HomeAssistant, tool_args: dict[str, Any]
) -> llm.ToolResult:
    """Render a template with the render template tool."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(
        hass, llm_context, llm.LLM_API_HOME_ASSISTANT
    )
    tool = next(tool for tool in result.tools if tool.name == RENDER_TEMPLATE_TOOL)
    return await tool.async_call(
        hass,
        llm.ToolInput(RENDER_TEMPLATE_TOOL, tool_args),
        llm_context,
    )


@pytest.mark.parametrize(
    ("tool_args", "expected"),
    [
        pytest.param(
            {"template": "{{ states('light.kitchen') }}"},
            {"result": "on"},
            id="state",
        ),
        pytest.param(
            {"template": "{{ [1, 2] }}"}, {"result": "[1, 2]"}, id="not_parsed"
        ),
        pytest.param(
            {"template": "static text"}, {"result": "static text"}, id="static"
        ),
        pytest.param(
            {
                "template": "{{ trigger.to_state.state }}",
                "variables": {"trigger": {"to_state": {"state": "on"}}},
            },
            {"result": "on"},
            id="variables",
        ),
    ],
)
async def test_render_template(
    hass: HomeAssistant, tool_args: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test the render template tool returns the rendered template as a string."""
    response = await _async_render_template(hass, tool_args)
    assert response == llm.ToolResult(data=expected)


@pytest.mark.parametrize(
    "template",
    [
        pytest.param("{{ states('light.kitchen') ", id="syntax_error"),
        pytest.param("{{ undefined_variable }}", id="undefined_variable"),
        pytest.param("{{ 1 / 0 }}", id="render_error"),
    ],
)
async def test_render_template_error(hass: HomeAssistant, template: str) -> None:
    """Test the render template tool reports template errors."""
    response = await _async_render_template(hass, {"template": template})
    assert response.error is True
    assert response.data["error"]


async def test_render_template_timeout(hass: HomeAssistant) -> None:
    """Test the render template tool reports a template that renders too slowly."""
    with patch(
        "homeassistant.components.homeassistant.llm.Template.async_render_will_timeout",
        return_value=True,
    ):
        response = await _async_render_template(hass, {"template": "{{ 1 }}"})
    assert response == llm.ToolResult(
        data={"error": "Template rendering exceeded the maximum time of 3 seconds"},
        error=True,
    )


async def test_render_template_output_too_large(hass: HomeAssistant) -> None:
    """Test the render template tool reports output that exceeds the maximum size."""
    response = await _async_render_template(hass, {"template": "{{ 'a' * 16385 }}"})
    assert response == llm.ToolResult(
        data={
            "error": "Template output of 16385 characters exceeded "
            "the maximum of 16384 characters"
        },
        error=True,
    )


async def _async_call_tool(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> llm.ToolResult:
    """Call a tool of the Home Assistant API."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(
        hass, llm_context, llm.LLM_API_HOME_ASSISTANT
    )
    tool = next(tool for tool in result.tools if tool.name == tool_name)
    return await tool.async_call(hass, llm.ToolInput(tool_name, tool_args), llm_context)


@pytest.fixture
def mock_actions(hass: HomeAssistant) -> None:
    """Register test actions with descriptions."""
    actions = {
        "turn_on": {
            "name": "Turn on",
            "description": "Turns on the device.",
            "target": {"entity": [{"domain": ["test"]}]},
            "fields": {
                "transition": {"selector": {"number": {"min": 0, "max": 300}}},
                "advanced_fields": {
                    "collapsed": True,
                    "fields": {
                        "brightness": {
                            "description": "Brightness of the device.",
                            "required": True,
                            "selector": {"number": {"min": 0, "max": 255}},
                        },
                    },
                },
            },
        },
        "turn_off": {"name": "Turn off", "description": "Turns off the device."},
        "toggle": {
            "name": "Toggle",
            "description": "Turns the device on when it is off.",
        },
        "restart": {"name": "Restart", "description": "Restarts the device."},
        "large": {
            "name": "Large",
            "description": "Has many options.",
            "fields": {
                "option": {
                    "description": "The option to pick.",
                    "selector": {
                        "select": {"options": [f"option_{i}" for i in range(2000)]}
                    },
                },
            },
        },
        "translated": {},
    }
    for action, schema in actions.items():
        hass.services.async_register("test", action, lambda call: None)
        async_set_service_schema(hass, "test", action, schema)


@pytest.mark.usefixtures("mock_actions")
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("TEST turn on", id="name_before_description"),
        pytest.param("test turn_off", id="underscore"),
        pytest.param("test device", id="more"),
        pytest.param("test translated", id="translated"),
        pytest.param("test large", id="too_large"),
        pytest.param("restart", id="exact_name_first"),
        pytest.param("test missing", id="no_match"),
    ],
)
async def test_search_actions(
    hass: HomeAssistant, snapshot: SnapshotAssertion, query: str
) -> None:
    """Test the search actions tool returns the best matching actions."""
    translations = {
        "component.test.services.translated.name": "Translated",
        "component.test.services.translated.description": "Translated action.",
        "component.test.services.turn_on.fields.transition.description": (
            "Duration of the transition."
        ),
    }
    with patch(
        "homeassistant.components.homeassistant.llm.translation.async_get_translations",
        return_value=translations,
    ):
        response = await _async_call_tool(hass, SEARCH_ACTIONS_TOOL, {"query": query})
    assert response == snapshot


async def test_search_actions_placeholders_and_empty_target(
    hass: HomeAssistant,
) -> None:
    """Test the search actions tool fills in placeholders and keeps an empty target."""
    descriptions = {
        "test": {
            "open": {
                # services.yaml gives None for a target without restrictions
                "target": None,
                "fields": {"url": {"selector": {"text": {}}}},
                "description_placeholders": {"docs_url": "https://example.com"},
            }
        }
    }
    translations = {
        "component.test.services.open.name": "Open",
        "component.test.services.open.description": "Opens it, see {docs_url}.",
        "component.test.services.open.fields.url.description": "See {docs_url}.",
    }
    with (
        patch(
            "homeassistant.components.homeassistant.llm.async_get_all_descriptions",
            return_value=descriptions,
        ),
        patch(
            "homeassistant.components.homeassistant.llm.translation.async_get_translations",
            return_value=translations,
        ),
    ):
        response = await _async_call_tool(hass, SEARCH_ACTIONS_TOOL, {"query": "open"})
    assert response == llm.ToolResult(
        data={
            "actions": [
                {
                    "action": "test.open",
                    "name": "Open",
                    "description": "Opens it, see https://example.com.",
                    "target": {},
                    "fields": {
                        "url": {
                            "description": "See https://example.com.",
                            "selector": {"text": {}},
                        }
                    },
                }
            ]
        }
    )


@pytest.mark.parametrize(
    ("supports_response", "expected"),
    [
        pytest.param(SupportsResponse.NONE, {"success": True}, id="no_response"),
        pytest.param(
            SupportsResponse.OPTIONAL, {"response": {"value": 1}}, id="optional"
        ),
        pytest.param(SupportsResponse.ONLY, {"response": {"value": 1}}, id="only"),
    ],
)
async def test_call_action(
    hass: HomeAssistant,
    supports_response: SupportsResponse,
    expected: dict[str, Any],
) -> None:
    """Test the call action tool calls the action and returns its response."""
    calls: list[ServiceCall] = []

    def handle(call: ServiceCall) -> ServiceResponse:
        calls.append(call)
        return {"value": 1} if call.return_response else None

    hass.services.async_register(
        "test", "action", handle, supports_response=supports_response
    )
    response = await _async_call_tool(
        hass,
        CALL_ACTION_TOOL,
        {
            "action": "test.action",
            "target": {"entity_id": ENTITY_ID},
            "data": {"value": 1},
        },
    )
    assert response == llm.ToolResult(data=expected)
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": [ENTITY_ID], "value": 1}


async def test_call_action_template(hass: HomeAssistant) -> None:
    """Test the call action tool renders templates in the target and data."""
    calls: list[ServiceCall] = []
    hass.services.async_register("test", "action", calls.append)
    response = await _async_call_tool(
        hass,
        CALL_ACTION_TOOL,
        {
            "action": "test.action",
            "target": {"entity_id": "{{ 'light.' ~ 'kitchen' }}"},
            "data": {"value": "{{ 1 + 1 }}", "state": "{{ states('light.kitchen') }}"},
        },
    )
    assert response == llm.ToolResult(data={"success": True})
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": [ENTITY_ID], "value": 2, "state": "on"}


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param(
            {"action": "test.action", "data": {"value": "{{ 1 / 0 }}"}},
            id="template_error",
        ),
        pytest.param(
            {"action": "test.action", "data": {"value": "{{ missing }}"}},
            id="undefined_variable",
        ),
        pytest.param(
            {"action": "test.action", "target": {"invalid": "value"}},
            id="invalid_target",
        ),
        pytest.param(
            {"action": "test.action", "data": {"{{ ['a'] }}": "b"}},
            id="unhashable_key",
        ),
    ],
)
async def test_call_action_invalid(
    hass: HomeAssistant, tool_args: dict[str, Any]
) -> None:
    """Test the call action tool reports an invalid target or template."""
    calls: list[ServiceCall] = []
    hass.services.async_register("test", "action", calls.append)
    response = await _async_call_tool(hass, CALL_ACTION_TOOL, tool_args)
    assert response.error is True
    assert response.data["error"]
    assert not calls


async def test_call_action_template_timeout(hass: HomeAssistant) -> None:
    """Test the call action tool reports a template that renders too slowly."""
    calls: list[ServiceCall] = []
    hass.services.async_register("test", "action", calls.append)
    with patch(
        "homeassistant.components.homeassistant.llm.Template.async_render_will_timeout",
        return_value=True,
    ):
        response = await _async_call_tool(
            hass,
            CALL_ACTION_TOOL,
            {"action": "test.action", "data": {"key": {"{{ 'a' }}": "b"}}},
        )
    assert response == llm.ToolResult(
        data={"error": "Template rendering exceeded the maximum time of 3 seconds"},
        error=True,
    )
    assert not calls


async def test_call_action_unknown(hass: HomeAssistant) -> None:
    """Test the call action tool reports an action that does not exist."""
    response = await _async_call_tool(
        hass, CALL_ACTION_TOOL, {"action": "test.missing"}
    )
    assert response == llm.ToolResult(
        data={"error": "Action test.missing does not exist."},
        error=True,
    )


async def test_call_action_removed_while_rendering(hass: HomeAssistant) -> None:
    """Test the call action tool reports an action removed while templates render."""
    hass.services.async_register("test", "action", lambda call: None)

    async def remove_action(*args: Any, **kwargs: Any) -> bool:
        hass.services.async_remove("test", "action")
        return False

    with patch(
        "homeassistant.components.homeassistant.llm.Template.async_render_will_timeout",
        side_effect=remove_action,
    ):
        response = await _async_call_tool(
            hass,
            CALL_ACTION_TOOL,
            {"action": "test.action", "data": {"value": "{{ 1 }}"}},
        )
    assert response == llm.ToolResult(
        data={"error": "Action test.action does not exist."}, error=True
    )


async def test_call_action_error(hass: HomeAssistant) -> None:
    """Test the call action tool reports an error of the action."""

    def handle(call: ServiceCall) -> None:
        raise ServiceValidationError("Device is offline")

    hass.services.async_register("test", "action", handle)
    response = await _async_call_tool(hass, CALL_ACTION_TOOL, {"action": "test.action"})
    assert response == llm.ToolResult(data={"error": "Device is offline"}, error=True)


async def test_call_action_invalid_data(hass: HomeAssistant) -> None:
    """Test the call action tool reports data that the action schema rejects."""
    hass.services.async_register(
        "test",
        "action",
        lambda call: None,
        schema=probatio.Schema({probatio.Required("value"): int}),
    )
    response = await _async_call_tool(hass, CALL_ACTION_TOOL, {"action": "test.action"})
    assert response.error is True
    assert "value" in response.data["error"]


async def test_prompt_includes_context(hass: HomeAssistant) -> None:
    """Test the platform contributes the live-context and static-overview prompt."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert result.prompt is not None
    assert ha_llm.DYNAMIC_CONTEXT_PROMPT in result.prompt
    assert "Static Context:" in result.prompt
    assert "Kitchen Light" in result.prompt


async def test_prompt_no_entities(hass: HomeAssistant) -> None:
    """Test the platform contributes the no-entities prompt when nothing is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    assert result.prompt == ha_llm.NO_ENTITIES_PROMPT


async def test_get_live_context_no_exposed_entities(hass: HomeAssistant) -> None:
    """Test homeassistant__GetLiveContext reports an error when nothing is exposed."""
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(
        tool for tool in result.tools if tool.name == "homeassistant__GetLiveContext"
    )

    response = await tool.async_call(
        hass, llm.ToolInput("homeassistant__GetLiveContext", {}), llm_context
    )
    assert response == llm.ToolResult(
        data={"error": ha_llm.NO_ENTITIES_PROMPT}, error=True
    )


async def test_get_live_context_tool(hass: HomeAssistant) -> None:
    """Test homeassistant__GetLiveContext returns exposed entity state."""
    llm_context = _llm_context()
    result = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(
        (tool for tool in result.tools if tool.name == "homeassistant__GetLiveContext"),
        None,
    )
    assert tool is not None

    response = await tool.async_call(
        hass, llm.ToolInput("homeassistant__GetLiveContext", {}), llm_context
    )
    assert response.error is False
    assert "Kitchen Light" in response.data["result"]


async def test_get_exposed_entities_includes_light_color_temperature(
    hass: HomeAssistant,
) -> None:
    """Test that exposed lights include their color temperature."""
    hass.states.async_set(
        ENTITY_ID,
        "on",
        {"friendly_name": "Kitchen Light", "color_temp_kelvin": 2700},
    )

    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)

    assert exposed[ENTITY_ID]["attributes"]["color_temp_kelvin"] == "2700"


class MockFanMode(StrEnum):
    """Fan mode reported as an enum member."""

    HIGH = "high"


async def test_get_exposed_entities_includes_climate_fan_modes(
    hass: HomeAssistant,
) -> None:
    """Test that exposed climate entities include their fan mode and fan modes."""
    entity_id = "climate.living_room"
    hass.states.async_set(
        entity_id,
        "heat",
        {
            "friendly_name": "Living room AC",
            "fan_mode": "high",
            # Integrations may report enum members as fan modes
            "fan_modes": ["auto", MockFanMode.HIGH, "silent"],
        },
    )
    async_expose_entity(hass, "conversation", entity_id, True)

    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)

    assert exposed[entity_id]["attributes"] == {
        "fan_mode": "high",
        "fan_modes": ["auto", "high", "silent"],
    }

    # Values must be plain strings to be serializable in the live context
    assert all(
        type(mode) is str for mode in exposed[entity_id]["attributes"]["fan_modes"]
    )


async def test_get_exposed_entities_timestamp_conversion(hass: HomeAssistant) -> None:
    """Test that async_get_exposed_entities converts timestamp states to local time."""
    # Set the timezone to something other than UTC to ensure conversion is tested
    await hass.config.async_set_time_zone("America/New_York")

    # Set up a timestamp sensor with UTC time
    hass.states.async_set(
        "sensor.test_timestamp",
        "2024-01-15T10:30:00+00:00",
        {"device_class": "timestamp", "friendly_name": "Test Timestamp"},
    )
    # Also test with a non-timestamp sensor to ensure it's not affected
    hass.states.async_set(
        "sensor.regular_sensor",
        "2024-01-15T10:30:00+00:00",
        {"friendly_name": "Regular Sensor"},  # No device_class
    )
    # And test with invalid/empty timestamp
    hass.states.async_set(
        "sensor.invalid_timestamp",
        "not-a-timestamp",
        {"device_class": "timestamp", "friendly_name": "Invalid Timestamp"},
    )
    hass.states.async_set(
        "sensor.empty_timestamp",
        "",
        {"device_class": "timestamp", "friendly_name": "Empty Timestamp"},
    )
    for entity_id in (
        "sensor.test_timestamp",
        "sensor.regular_sensor",
        "sensor.invalid_timestamp",
        "sensor.empty_timestamp",
    ):
        async_expose_entity(hass, "conversation", entity_id, True)

    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)

    # Timestamp state is converted to local time
    assert exposed["sensor.test_timestamp"]["state"] == "2024-01-15T05:30:00-05:00"
    # Regular sensor without device_class keeps its original value
    assert exposed["sensor.regular_sensor"]["state"] == "2024-01-15T10:30:00+00:00"
    # Invalid timestamp remains as-is
    assert exposed["sensor.invalid_timestamp"]["state"] == "not-a-timestamp"
    # Empty timestamp remains empty
    assert exposed["sensor.empty_timestamp"]["state"] == ""

    # With include_state=False no state (and therefore no conversion) is included
    exposed_no_state = async_get_exposed_entities(
        hass, "conversation", include_state=False
    )
    assert "state" not in exposed_no_state["sensor.test_timestamp"]


async def test_get_exposed_entities_includes_floor(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test exposed entities include the floor of their area."""
    upstairs = floor_registry.async_create("Upstairs", aliases={"Top Floor", "Attic"})
    office = area_registry.async_create(
        "Office", aliases={"Workspace"}, floor_id=upstairs.floor_id
    )
    garage = area_registry.async_create("Garage")

    entry = MockConfigEntry(title=None)
    entry.add_to_hass(hass)
    office_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={("test", "office-floor-device")},
        suggested_area="Office",
    )
    direct_light = entity_registry.async_get_or_create(
        "light",
        "test",
        "direct_light",
        original_name="Direct Light",
        suggested_object_id="direct_light",
    )
    entity_registry.async_update_entity(direct_light.entity_id, area_id=office.id)
    device_switch = entity_registry.async_get_or_create(
        "switch",
        "test",
        "device_switch",
        original_name="Device Switch",
        device_id=office_device.id,
        suggested_object_id="device_switch",
    )
    garage_light = entity_registry.async_get_or_create(
        "light",
        "test",
        "garage_light",
        original_name="Garage Light",
        device_id=office_device.id,
        suggested_object_id="garage_light",
    )
    # The entity's area takes precedence over the device's floor.
    entity_registry.async_update_entity(garage_light.entity_id, area_id=garage.id)
    for entity_entry, friendly_name in (
        (direct_light, "Direct Light"),
        (device_switch, "Device Switch"),
        (garage_light, "Garage Light"),
    ):
        hass.states.async_set(
            entity_entry.entity_id, "on", {"friendly_name": friendly_name}
        )
        async_expose_entity(hass, "conversation", entity_entry.entity_id, True)

    exposed = async_get_exposed_entities(hass, "conversation", include_state=False)

    assert exposed[direct_light.entity_id]["areas"] == "Office, Workspace"
    assert exposed[direct_light.entity_id]["floors"] == "Upstairs, Attic, Top Floor"
    assert exposed[device_switch.entity_id]["areas"] == "Office, Workspace"
    assert exposed[device_switch.entity_id]["floors"] == "Upstairs, Attic, Top Floor"
    assert exposed[garage_light.entity_id]["areas"] == "Garage"
    assert "floors" not in exposed[garage_light.entity_id]

    exposed_with_state = async_get_exposed_entities(hass, "conversation")
    assert exposed_with_state[direct_light.entity_id]["floors"] == (
        "Upstairs, Attic, Top Floor"
    )


async def test_get_live_context_tool_filter(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test the filter parameters of the homeassistant__GetLiveContext tool."""
    # The autouse fixture exposes light.kitchen; drop it for a clean entity set.
    async_expose_entity(hass, "conversation", ENTITY_ID, False)
    assert await async_setup_component(hass, "intent", {})

    llm_context = _llm_context()

    entry = MockConfigEntry(title=None)
    entry.add_to_hass(hass)

    office = area_registry.async_create("Office")
    area_registry.async_update(office.id, aliases={"Workspace"})
    area_registry.async_create("Kitchen")

    office_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={("test", "office-1")},
        suggested_area="Office",
    )
    kitchen_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={("test", "kitchen-1")},
        suggested_area="Kitchen",
    )

    office_light = entity_registry.async_get_or_create(
        "light",
        "test",
        "office_light",
        original_name="Office Light",
        device_id=office_device.id,
        suggested_object_id="office_light",
    )
    kitchen_light = entity_registry.async_get_or_create(
        "light",
        "test",
        "kitchen_light",
        original_name="Kitchen Light",
        device_id=kitchen_device.id,
        suggested_object_id="kitchen_light",
    )
    office_switch = entity_registry.async_get_or_create(
        "switch",
        "test",
        "office_switch",
        original_name="Office Switch",
        device_id=office_device.id,
        suggested_object_id="office_switch",
    )
    front_door = entity_registry.async_get_or_create(
        "lock",
        "test",
        "front_door",
        original_name="Front Door",
        suggested_object_id="front_door",
    )
    # Two entities sharing the same name in different areas
    office_ac = entity_registry.async_get_or_create(
        "climate",
        "test",
        "office_ac",
        original_name="AC",
        device_id=office_device.id,
        suggested_object_id="office_ac",
    )
    kitchen_ac = entity_registry.async_get_or_create(
        "climate",
        "test",
        "kitchen_ac",
        original_name="AC",
        device_id=kitchen_device.id,
        suggested_object_id="kitchen_ac",
    )
    ac_booster = entity_registry.async_get_or_create(
        "switch",
        "test",
        "ac_booster",
        original_name="AC Booster",
        suggested_object_id="ac_booster",
    )
    entity_registry.async_update_entity(
        kitchen_light.entity_id, aliases=[er.COMPUTED_NAME, "Cooking Lamp"]
    )

    for entity_id in (
        office_light.entity_id,
        kitchen_light.entity_id,
        office_switch.entity_id,
        front_door.entity_id,
        office_ac.entity_id,
        kitchen_ac.entity_id,
        ac_booster.entity_id,
    ):
        async_expose_entity(hass, "conversation", entity_id, True)

    hass.states.async_set(office_light.entity_id, "on")
    hass.states.async_set(kitchen_light.entity_id, "off")
    hass.states.async_set(office_switch.entity_id, "on")
    hass.states.async_set(front_door.entity_id, "locked")
    hass.states.async_set(office_ac.entity_id, "cool")
    hass.states.async_set(kitchen_ac.entity_id, "heat")
    hass.states.async_set(ac_booster.entity_id, "off")

    await hass.async_block_till_done()
    tools = await llm_component.async_get_tools(hass, llm_context, "assist")
    tool = next(t for t in tools.tools if t.name == "homeassistant__GetLiveContext")

    async def _get_live_context(tool_args: dict) -> llm.ToolResult:
        return await tool.async_call(
            hass, llm.ToolInput("homeassistant__GetLiveContext", tool_args), llm_context
        )

    # Filter by area and domain (example 1)
    result = await _get_live_context({"area": "Office", "domain": "light"})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]
    assert "Office Switch" not in result.data["result"]
    assert "Front Door" not in result.data["result"]

    # Filter by name (example 2)
    result = await _get_live_context({"name": "Front Door"})
    assert result.error is False
    assert "Front Door" in result.data["result"]
    assert "Office Light" not in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]
    assert "Office Switch" not in result.data["result"]

    # Name filter is case insensitive
    result = await _get_live_context({"name": "front door"})
    assert result.error is False
    assert "Front Door" in result.data["result"]

    # Area filter matches area aliases
    result = await _get_live_context({"area": "workspace"})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Office Switch" in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]
    assert "Front Door" not in result.data["result"]

    # Domain filter accepts a list
    result = await _get_live_context({"domain": ["switch", "lock"]})
    assert result.error is False
    assert "Office Switch" in result.data["result"]
    assert "Front Door" in result.data["result"]
    assert "Office Light" not in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]

    # Domain filter is case insensitive
    result = await _get_live_context({"domain": "Light"})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Kitchen Light" in result.data["result"]
    assert "Office Switch" not in result.data["result"]
    assert "Front Door" not in result.data["result"]

    # No filters returns all exposed entities
    result = await _get_live_context({})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Kitchen Light" in result.data["result"]
    assert "Office Switch" in result.data["result"]
    assert "Front Door" in result.data["result"]

    # Filter that matches nothing returns a descriptive error
    result = await _get_live_context({"name": "Does Not Exist"})
    assert result == llm.ToolResult(
        data={"error": "No exposed entities matched name 'Does Not Exist'"},
        error=True,
    )

    # Without an exact match, the name filter returns the entities whose
    # names contain it
    result = await _get_live_context({"name": "light"})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Kitchen Light" in result.data["result"]
    assert "Office Switch" not in result.data["result"]
    assert "Front Door" not in result.data["result"]

    # Aliases and entity IDs are searched too, alongside names
    result = await _get_live_context({"name": "lamp"})
    assert result.error is False
    assert "Cooking Lamp" in result.data["result"]
    assert "Office Light" not in result.data["result"]

    result = await _get_live_context({"name": "office"})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "state: cool" in result.data["result"]
    assert "state: heat" not in result.data["result"]

    result = await _get_live_context({"name": "office_ac"})
    assert result.error is False
    assert "state: cool" in result.data["result"]
    assert "state: heat" not in result.data["result"]

    # The search honours the other filters
    result = await _get_live_context({"name": "office", "domain": "switch"})
    assert result.error is False
    assert "Office Switch" in result.data["result"]
    assert "Office Light" not in result.data["result"]

    result = await _get_live_context({"name": "light", "area": "Kitchen"})
    assert result.error is False
    assert "Kitchen Light" in result.data["result"]
    assert "Office Light" not in result.data["result"]

    # An exact match outside the area or domain filters doesn't stop the search
    result = await _get_live_context({"name": "AC", "domain": "switch"})
    assert result.error is False
    assert "AC Booster" in result.data["result"]
    assert "climate" not in result.data["result"]

    result = await _get_live_context({"name": "door", "domain": "light"})
    assert result == llm.ToolResult(
        data={"error": "No exposed entities matched name 'door'"},
        error=True,
    )

    result = await _get_live_context({"name": "door", "domain": "fan"})
    assert result == llm.ToolResult(
        data={"error": "No exposed entities found in domain(s): fan"},
        error=True,
    )

    # Name filter strips surrounding whitespace
    result = await _get_live_context({"name": "  Front Door  "})
    assert result.error is False
    assert "Front Door" in result.data["result"]

    # Area filter strips surrounding whitespace
    result = await _get_live_context({"area": "  Office  "})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Office Switch" in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]

    # Name filter accepts entity_id
    result = await _get_live_context({"name": office_light.entity_id})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]
    assert "Office Switch" not in result.data["result"]

    # Area filter accepts area_id
    result = await _get_live_context({"area": office.id})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Office Switch" in result.data["result"]
    assert "Kitchen Light" not in result.data["result"]
    assert "Front Door" not in result.data["result"]

    # Name filter matches entity aliases
    result = await _get_live_context({"name": "cooking lamp"})
    assert result.error is False
    assert "Kitchen Light" in result.data["result"]
    assert "Office Light" not in result.data["result"]

    # Combining name + area narrows the result
    result = await _get_live_context({"name": "Office Light", "area": "Office"})
    assert result.error is False
    assert "Office Light" in result.data["result"]
    assert "Office Switch" not in result.data["result"]

    # Combining name + area returns the failing constraint in the error
    result = await _get_live_context({"name": "Office Light", "area": "Kitchen"})
    assert result == llm.ToolResult(
        data={"error": "No exposed entities found in area 'Kitchen'"}, error=True
    )

    # Unknown area distinguishes "invalid area" from "no entities in area"
    result = await _get_live_context({"area": "Garage"})
    assert result == llm.ToolResult(
        data={"error": "Area 'Garage' does not exist"}, error=True
    )

    # Unknown domain reports which domain(s) failed
    result = await _get_live_context({"domain": "fan"})
    assert result == llm.ToolResult(
        data={"error": "No exposed entities found in domain(s): fan"}, error=True
    )

    # Entities sharing a name are all returned rather than failing as an
    # ambiguous match, since this tool only returns context.
    result = await _get_live_context({"name": "AC"})
    assert result.error is False
    assert result.data["result"].count("domain: climate") == 2
    assert "Office" in result.data["result"]
    assert "Kitchen" in result.data["result"]

    # Combining a shared name with an area narrows to the single match
    result = await _get_live_context({"name": "AC", "area": "Kitchen"})
    assert result.error is False
    assert result.data["result"].count("domain: climate") == 1
    assert "Kitchen" in result.data["result"]
    assert "Office" not in result.data["result"]


async def test_get_live_context_schema(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test that homeassistant__GetLiveContext tool parameters convert to a sane OpenAPI schema."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    tool = next(t for t in result.tools if t.name == "homeassistant__GetLiveContext")

    api = await llm.async_get_api(hass, "assist", _llm_context())
    schema = to_openapi(tool.parameters, custom_serializer=api.custom_serializer)

    assert schema == snapshot


async def test_call_action_schema(
    hass: HomeAssistant, snapshot: SnapshotAssertion
) -> None:
    """Test that homeassistant__call_action parameters convert to an OpenAPI schema."""
    result = await llm_component.async_get_tools(
        hass, _llm_context(), llm.LLM_API_HOME_ASSISTANT
    )
    tool = next(t for t in result.tools if t.name == CALL_ACTION_TOOL)

    api = await llm.async_get_api(hass, "assist", _llm_context())
    schema = to_openapi(tool.parameters, custom_serializer=api.custom_serializer)

    assert schema == snapshot


async def test_get_exposed_entities_brightness_percentage(hass: HomeAssistant) -> None:
    """Test that a light's brightness is also rendered as a percentage."""
    hass.states.async_set(
        ENTITY_ID, "on", {"friendly_name": "Kitchen Light", "brightness": 128}
    )
    async_expose_entity(hass, "conversation", ENTITY_ID, True)

    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)
    attributes = exposed[ENTITY_ID]["attributes"]

    # The raw attribute is unchanged, so anything reading it keeps working.
    assert attributes["brightness"] == "128"
    # The percentage is the inverse of the percentage-to-brightness conversion.
    assert attributes["brightness_pct"] == "50"

    hass.states.async_set(
        ENTITY_ID, "on", {"friendly_name": "Kitchen Light", "brightness": 255}
    )
    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)
    assert exposed[ENTITY_ID]["attributes"]["brightness_pct"] == "100"

    # A lit light never rounds down to nothing.
    hass.states.async_set(
        ENTITY_ID, "on", {"friendly_name": "Kitchen Light", "brightness": 1}
    )
    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)
    assert exposed[ENTITY_ID]["attributes"]["brightness_pct"] == "1"

    hass.states.async_set(ENTITY_ID, "off", {"friendly_name": "Kitchen Light"})
    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)
    assert "brightness_pct" not in exposed[ENTITY_ID].get("attributes", {})

    # Only lights get the percentage, whatever attribute another domain carries.
    hass.states.async_set(
        "fan.kitchen", "on", {"friendly_name": "Kitchen Fan", "brightness": 128}
    )
    async_expose_entity(hass, "conversation", "fan.kitchen", True)
    exposed = async_get_exposed_entities(hass, "conversation", include_state=True)
    assert exposed["fan.kitchen"]["attributes"]["brightness"] == "128"
    assert "brightness_pct" not in exposed["fan.kitchen"]["attributes"]


@pytest.mark.parametrize(
    "tool_name",
    [GET_EXPOSED_ENTITIES_TOOL, EXPOSE_ENTITIES_TOOL, SET_EXPOSE_NEW_ENTITIES_TOOL],
)
async def test_exposed_entities_tools_schema(
    hass: HomeAssistant, snapshot: SnapshotAssertion, tool_name: str
) -> None:
    """Test the exposed entities tools and their OpenAPI schemas."""
    result = await llm_component.async_get_tools(
        hass, _llm_context(), llm.LLM_API_HOME_ASSISTANT
    )
    tool = next(t for t in result.tools if t.name == tool_name)

    api = await llm.async_get_api(hass, "assist", _llm_context())
    assert {
        "title": tool.title,
        "description": tool.description,
        "annotations": tool.annotations,
        "parameters": to_openapi(
            tool.parameters,
            custom_serializer=api.custom_serializer,
            openapi_version="3.1.0",
        ),
    } == snapshot


@pytest.fixture
def exposed_entities(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> None:
    """Create entities with different expose settings.

    The kitchen light of the autouse fixture has a state and no registry entry.
    """
    # Exposed to Assist by default, and exposed to Alexa by the user
    entity_registry.async_get_or_create("light", "test", "bedroom")
    async_expose_entity(hass, "cloud.alexa", "light.test_bedroom", True)
    # Not exposed by default
    entity_registry.async_get_or_create("lock", "test", "door")
    # Exposed by default, but the user stopped that
    entity_registry.async_get_or_create("fan", "test", "office")
    async_expose_entity(hass, "conversation", "fan.test_office", False)
    hass.states.async_set("camera.yard", "off")
    async_expose_entity(hass, "cloud.google_assistant", "camera.yard", True)


@pytest.mark.usefixtures("exposed_entities")
@pytest.mark.parametrize(
    ("tool_args", "expected"),
    [
        pytest.param(
            {},
            {
                "cloud.alexa": {
                    "expose_new": False,
                    "entity_ids": ["light.test_bedroom"],
                },
                "cloud.google_assistant": {
                    "expose_new": False,
                    "entity_ids": ["camera.yard"],
                },
                "conversation": {
                    "expose_new": True,
                    "entity_ids": ["light.kitchen", "light.test_bedroom"],
                },
            },
            id="all",
        ),
        pytest.param(
            {"assistants": ["conversation"]},
            {
                "conversation": {
                    "expose_new": True,
                    "entity_ids": ["light.kitchen", "light.test_bedroom"],
                },
            },
            id="one_assistant",
        ),
        pytest.param(
            {
                "assistants": ["conversation", "cloud.alexa"],
                "entity_ids": ["light.test_bedroom", "fan.test_office"],
            },
            {
                "conversation": {
                    "expose_new": True,
                    "entity_ids": ["light.test_bedroom"],
                },
                "cloud.alexa": {
                    "expose_new": False,
                    "entity_ids": ["light.test_bedroom"],
                },
            },
            id="entities",
        ),
    ],
)
async def test_get_exposed_entities_tool(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    tool_args: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test the exposed entities of the assistants are returned."""
    options = {
        entity_id: entry.options
        for entity_id, entry in entity_registry.entities.items()
    }

    result = await _async_call_tool(hass, GET_EXPOSED_ENTITIES_TOOL, tool_args)

    assert result == llm.ToolResult(data={"assistants": expected})
    # Reading does not store the default expose settings
    assert {
        entity_id: entry.options
        for entity_id, entry in entity_registry.entities.items()
    } == options


@pytest.mark.usefixtures("exposed_entities")
async def test_set_expose_new_entities_tool(hass: HomeAssistant) -> None:
    """Test the default exposure of the assistants is changed."""
    exposed_entities = hass.data[ha_llm.DATA_EXPOSED_ENTITIES]
    # Assist exposes new entities by default, the cloud assistants do not
    tool_args = {"assistants": ["conversation", "cloud.alexa"], "expose_new": True}

    result = await _async_call_tool(hass, SET_EXPOSE_NEW_ENTITIES_TOOL, tool_args)

    assert result == llm.ToolResult(data={"changed_assistants": ["cloud.alexa"]})
    assert exposed_entities.async_get_expose_new_entities("conversation") is True
    assert exposed_entities.async_get_expose_new_entities("cloud.alexa") is True
    assert (
        exposed_entities.async_get_expose_new_entities("cloud.google_assistant")
        is False
    )
    # An entity without its own setting follows the new default
    assert exposed_entities.async_get_should_expose("cloud.alexa", ENTITY_ID) is True

    result = await _async_call_tool(hass, SET_EXPOSE_NEW_ENTITIES_TOOL, tool_args)

    assert result == llm.ToolResult(data={"changed_assistants": []})

    result = await _async_call_tool(
        hass,
        SET_EXPOSE_NEW_ENTITIES_TOOL,
        {"assistants": ["conversation"], "expose_new": False},
    )

    assert result == llm.ToolResult(data={"changed_assistants": ["conversation"]})
    assert exposed_entities.async_get_expose_new_entities("conversation") is False


@pytest.mark.usefixtures("exposed_entities")
async def test_get_exposed_entities_tool_expose_new(hass: HomeAssistant) -> None:
    """Test the entities that an assistant exposes by default are returned."""
    hass.data[ha_llm.DATA_EXPOSED_ENTITIES].async_set_expose_new_entities(
        "cloud.alexa", True
    )

    result = await _async_call_tool(
        hass, GET_EXPOSED_ENTITIES_TOOL, {"assistants": ["cloud.alexa"]}
    )

    assert result == llm.ToolResult(
        data={
            "assistants": {
                "cloud.alexa": {
                    "expose_new": True,
                    "entity_ids": [
                        "fan.test_office",
                        "light.kitchen",
                        "light.test_bedroom",
                    ],
                }
            }
        }
    )


@pytest.mark.usefixtures("exposed_entities")
@pytest.mark.parametrize(
    ("tool_args", "changed_entity_ids", "exposed"),
    [
        pytest.param(
            {
                "entity_ids": ["lock.test_door", "camera.yard", "light.kitchen"],
                "assistants": ["conversation"],
                "should_expose": True,
            },
            ["camera.yard", "lock.test_door"],
            {
                ("conversation", "lock.test_door"): True,
                ("conversation", "camera.yard"): True,
                ("conversation", "light.kitchen"): True,
                ("cloud.alexa", "lock.test_door"): False,
            },
            id="expose",
        ),
        pytest.param(
            {
                "entity_ids": ["light.test_bedroom", "fan.test_office"],
                "assistants": ["conversation", "cloud.alexa"],
                "should_expose": False,
            },
            ["light.test_bedroom"],
            {
                ("conversation", "light.test_bedroom"): False,
                ("cloud.alexa", "light.test_bedroom"): False,
                ("conversation", "fan.test_office"): False,
                ("cloud.alexa", "fan.test_office"): False,
            },
            id="stop_exposing",
        ),
    ],
)
async def test_expose_entities_tool(
    hass: HomeAssistant,
    tool_args: dict[str, Any],
    changed_entity_ids: list[str],
    exposed: dict[tuple[str, str], bool],
) -> None:
    """Test entities are exposed to assistants, and no longer exposed."""
    result = await _async_call_tool(hass, EXPOSE_ENTITIES_TOOL, tool_args)

    assert result == llm.ToolResult(data={"changed_entity_ids": changed_entity_ids})
    assert {
        (assistant, entity_id): async_should_expose(hass, assistant, entity_id)
        for assistant, entity_id in exposed
    } == exposed

    result = await _async_call_tool(hass, EXPOSE_ENTITIES_TOOL, tool_args)

    assert result == llm.ToolResult(data={"changed_entity_ids": []})


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(
            GET_EXPOSED_ENTITIES_TOOL,
            {"entity_ids": ["light.kitchen", "light.unknown", "switch.unknown"]},
            id="get",
        ),
        pytest.param(
            EXPOSE_ENTITIES_TOOL,
            {
                "entity_ids": ["light.kitchen", "light.unknown", "switch.unknown"],
                "assistants": ["conversation"],
                "should_expose": True,
            },
            id="expose",
        ),
    ],
)
async def test_exposed_entities_tools_unknown_entity(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test unknown entities are rejected, and nothing is exposed."""
    result = await _async_call_tool(hass, tool_name, tool_args)

    assert result == llm.ToolResult(
        data={"error": "Entities not found: light.unknown, switch.unknown"},
        error=True,
    )
    assert "light.unknown" not in hass.data[ha_llm.DATA_EXPOSED_ENTITIES].entities


@pytest.mark.parametrize(
    ("tool_name", "tool_args"),
    [
        pytest.param(
            GET_EXPOSED_ENTITIES_TOOL, {"assistants": []}, id="get_no_assistants"
        ),
        pytest.param(
            GET_EXPOSED_ENTITIES_TOOL,
            {"assistants": ["alexa"]},
            id="get_unknown_assistant",
        ),
        pytest.param(
            GET_EXPOSED_ENTITIES_TOOL, {"entity_ids": []}, id="get_no_entities"
        ),
        pytest.param(
            GET_EXPOSED_ENTITIES_TOOL,
            {"entity_ids": ["kitchen"]},
            id="get_invalid_entity_id",
        ),
        pytest.param(
            EXPOSE_ENTITIES_TOOL,
            {"entity_ids": [], "assistants": ["conversation"], "should_expose": True},
            id="expose_no_entities",
        ),
        pytest.param(
            EXPOSE_ENTITIES_TOOL,
            {"entity_ids": [ENTITY_ID], "assistants": [], "should_expose": True},
            id="expose_no_assistants",
        ),
        pytest.param(
            EXPOSE_ENTITIES_TOOL,
            {
                "entity_ids": [ENTITY_ID],
                "assistants": ["alexa"],
                "should_expose": True,
            },
            id="expose_unknown_assistant",
        ),
        pytest.param(
            EXPOSE_ENTITIES_TOOL,
            {"entity_ids": [ENTITY_ID], "assistants": ["conversation"]},
            id="expose_no_should_expose",
        ),
        pytest.param(
            SET_EXPOSE_NEW_ENTITIES_TOOL,
            {"assistants": [], "expose_new": True},
            id="expose_new_no_assistants",
        ),
        pytest.param(
            SET_EXPOSE_NEW_ENTITIES_TOOL,
            {"assistants": ["alexa"], "expose_new": True},
            id="expose_new_unknown_assistant",
        ),
        pytest.param(
            SET_EXPOSE_NEW_ENTITIES_TOOL,
            {"assistants": ["conversation"]},
            id="expose_new_no_value",
        ),
    ],
)
async def test_exposed_entities_tools_invalid_args(
    hass: HomeAssistant, tool_name: str, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments are rejected by the tool schemas."""
    with pytest.raises(probatio.Invalid):
        await _async_call_tool(hass, tool_name, tool_args)
