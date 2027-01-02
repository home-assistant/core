"""Tests for the config LLM tools with helpers that have no config entry."""

from typing import Any

import pytest
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.config.llm import async_get_tools
from homeassistant.const import ATTR_ICON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.helpers.json import json_dumps
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType, json_loads

GUEST_MODE = "input_boolean.guest_mode"
VISITORS = "counter.visitors"

HELPER_DOMAINS = [
    "counter",
    "input_boolean",
    "input_button",
    "input_datetime",
    "input_number",
    "input_select",
    "input_text",
    "schedule",
    "timer",
]


class ToolCaller:
    """Call the config LLM tools by name."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the caller with the tools of the Home Assistant API."""
        self._hass = hass
        self._llm_context = llm.LLMContext(
            platform="test",
            context=None,
            language="en",
            assistant="conversation",
            device_id=None,
        )
        llm_tools = async_get_tools(hass, self._llm_context, llm.LLM_API_HOME_ASSISTANT)
        assert llm_tools is not None
        self._tools = {tool.name: tool for tool in llm_tools.tools}

    async def __call__(self, name: str, tool_args: JsonObjectType) -> llm.ToolResult:
        """Call a tool."""
        return await self._tools[name].async_call(
            self._hass, llm.ToolInput(name, tool_args), self._llm_context
        )

    async def start(self, **tool_args: Any) -> dict[str, Any]:
        """Start a flow and return its first step."""
        result = await self("config__start_flow", tool_args)
        assert result.error is False
        return result.data["result"]

    async def submit(self, flow_id: str, user_input: JsonObjectType) -> llm.ToolResult:
        """Submit a step of a flow."""
        return await self(
            "config__configure_flow", {"flow_id": flow_id, "user_input": user_input}
        )

    async def create(self, domain: str, user_input: JsonObjectType) -> str:
        """Create a helper and return its entity_id."""
        step = await self.start(domain=domain)
        result = await self.submit(step["flow_id"], user_input)
        assert result.data["result"]["type"] == "create_entry"
        return result.data["result"]["entity_id"]


@pytest.fixture
async def call(hass: HomeAssistant) -> ToolCaller:
    """Set up the helper domains and return a caller for the tools."""
    for domain in HELPER_DOMAINS:
        assert await async_setup_component(
            hass,
            domain,
            {"input_boolean": {"yaml_toggle": {"name": "YAML"}}},
        )
    return ToolCaller(hass)


def _suggested_values(step: dict[str, Any]) -> dict[str, Any]:
    """Return the suggested values of a form step."""
    return {
        field["name"]: field["suggested_value"]
        for field in step["fields"]
        if "suggested_value" in field
    }


@pytest.mark.parametrize("domain", HELPER_DOMAINS)
async def test_search_integrations(call: ToolCaller, domain: str) -> None:
    """Test the helpers are found like integrations with a config flow."""
    result = await call(
        "config__search_integrations", {"query": domain, "category": "helpers"}
    )
    assert domain in [item["domain"] for item in result.data["result"]]


async def test_search_integrations_not_set_up(hass: HomeAssistant) -> None:
    """Test a helper that is not set up is not found, as it cannot be created."""
    result = await ToolCaller(hass)(
        "config__search_integrations", {"query": "counter", "category": "helpers"}
    )
    assert result.data["result"] == []


@pytest.mark.parametrize("domain", HELPER_DOMAINS)
async def test_create_form(
    call: ToolCaller, domain: str, snapshot: SnapshotAssertion
) -> None:
    """Test the form to create a helper describes its fields."""
    step = await call.start(domain=domain)
    assert step.pop("flow_id").startswith(f"{domain}:")
    # The weekdays of a schedule come from a set, so their order is random
    step["fields"].sort(key=lambda field: field["name"])
    # The result is sent to the LLM as JSON
    assert json_loads(json_dumps(step)) == snapshot


async def test_schedule_form_allows_custom_data(call: ToolCaller) -> None:
    """Test the form does not limit the values of a time range to strings."""
    step = await call.start(domain="schedule")
    monday = next(field for field in step["fields"] if field["name"] == "monday")
    assert {"type": "string"} not in [
        schema["items"].get("additionalProperties") for schema in monday["allOf"]
    ]


async def test_create_and_change_helper(hass: HomeAssistant, call: ToolCaller) -> None:
    """Test creating a helper and changing it."""
    step = await call.start(domain="input_boolean")
    result = await call.submit(
        step["flow_id"], {"name": "Guest mode", "icon": "mdi:account"}
    )
    assert result == llm.ToolResult(
        data={
            "result": {
                "flow_id": step["flow_id"],
                "type": "create_entry",
                "title": "Guest mode",
                "entity_id": GUEST_MODE,
            }
        }
    )
    state = hass.states.get(GUEST_MODE)
    assert state is not None
    assert state.attributes[ATTR_ICON] == "mdi:account"

    step = await call.start(flow_type="options", entity_id=GUEST_MODE)
    assert step["type"] == "form"
    assert _suggested_values(step) == {"name": "Guest mode", "icon": "mdi:account"}

    result = await call.submit(step["flow_id"], {"name": "Guests", "initial": True})
    assert result.data["result"]["type"] == "create_entry"
    assert result.data["result"]["entity_id"] == GUEST_MODE
    await hass.async_block_till_done()
    state = hass.states.get(GUEST_MODE)
    assert state is not None
    assert state.name == "Guests"
    assert ATTR_ICON not in state.attributes

    step = await call.start(flow_type="options", entity_id=GUEST_MODE)
    assert _suggested_values(step) == {"name": "Guests", "initial": True}


@pytest.mark.parametrize(
    ("domain", "user_input", "expected"),
    [
        pytest.param(
            "schedule",
            {"name": "Work", "monday": [{"from": "07:00", "to": "16:00"}]},
            {"monday": [{"from": "07:00:00", "to": "16:00:00"}]},
            id="schedule",
        ),
        pytest.param(
            "schedule",
            {
                "name": "Heat",
                "monday": [{"from": "07:00", "to": "16:00", "data": {"temp": 21}}],
            },
            {"monday": [{"from": "07:00:00", "to": "16:00:00", "data": {"temp": 21}}]},
            id="schedule_custom_data",
        ),
        pytest.param(
            "schedule",
            {"name": "Night", "monday": [{"from": "22:00:00", "to": "24:00:00"}]},
            {"monday": [{"from": "22:00:00", "to": "24:00:00"}]},
            id="schedule_end_of_day",
        ),
        pytest.param(
            "timer",
            {"name": "Tea", "duration": {"minutes": 5}},
            {"duration": "0:05:00"},
            id="timer",
        ),
    ],
)
async def test_config_is_normalized(
    call: ToolCaller,
    domain: str,
    user_input: JsonObjectType,
    expected: dict[str, Any],
) -> None:
    """Test the config is normalized like in the websocket API."""
    entity_id = await call.create(domain, user_input)
    step = await call.start(flow_type="options", entity_id=entity_id)
    assert expected.items() <= _suggested_values(step).items()
    assert json_dumps(step)


async def test_invalid_field(call: ToolCaller, hass: HomeAssistant) -> None:
    """Test an invalid field keeps the flow open and creates nothing."""
    step = await call.start(domain="counter")
    result = await call.submit(step["flow_id"], {"name": "Visitors", "step": "x"})
    assert result.error is True
    assert "step" in result.data["error"]
    assert hass.states.async_entity_ids("counter") == []

    result = await call.submit(step["flow_id"], {"name": "Visitors", "step": 2})
    assert result.data["result"]["entity_id"] == VISITORS


async def test_invalid_combination(call: ToolCaller) -> None:
    """Test fields that do not fit together show the form again with the error."""
    entity_id = await call.create("input_number", {"name": "Level", "min": 0, "max": 9})
    step = await call.start(flow_type="options", entity_id=entity_id)
    result = await call.submit(step["flow_id"], {"name": "Level", "min": 9, "max": 0})
    assert result.data["result"]["type"] == "form"
    assert "is not greater than minimum" in result.data["result"]["errors"]["base"]

    step = await call.start(flow_type="options", entity_id=entity_id)
    assert _suggested_values(step)["max"] == 9


async def test_helper_deleted_during_flow(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    call: ToolCaller,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the flow aborts when the helper is deleted before the submit."""
    entity_id = await call.create("counter", {"name": "Visitors"})
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    step = await call.start(flow_type="options", entity_id=entity_id)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "counter/delete", "counter_id": entry.unique_id}
    )
    assert (await client.receive_json())["success"]

    result = await call.submit(step["flow_id"], {"name": "Visitors"})
    assert result.data["result"]["type"] == "abort"
    assert result.data["result"]["reason"] == "helper_not_found"


async def test_abort_flow(call: ToolCaller) -> None:
    """Test a helper flow can be aborted."""
    step = await call.start(domain="counter")
    flow_id = step["flow_id"]
    result = await call("config__configure_flow", {"flow_id": flow_id, "abort": True})
    assert result.data["result"]["type"] == "abort"

    result = await call("config__configure_flow", {"flow_id": flow_id})
    assert result.data == {"error": f"Flow '{flow_id}' not found."}


ENTITY_ID_ERROR = (
    "'entity_id' is only valid when flow_type is 'options', without 'domain' and "
    "'entry_id'."
)


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param(
            {"flow_type": "options", "entity_id": "input_boolean.yaml_toggle"},
            "Helper 'input_boolean.yaml_toggle' is defined in YAML and cannot be "
            "changed here.",
            id="yaml",
        ),
        pytest.param(
            {"flow_type": "options", "entity_id": "sensor.unknown"},
            "Entity 'sensor.unknown' cannot be configured by 'entity_id'. If it has "
            "a config entry, use its 'entry_id'.",
            id="not_a_storage_helper",
        ),
        pytest.param({"entity_id": VISITORS}, ENTITY_ID_ERROR, id="config_flow"),
        pytest.param(
            {
                "flow_type": "options",
                "entity_id": VISITORS,
                "domain": "counter",
            },
            ENTITY_ID_ERROR,
            id="with_domain",
        ),
        pytest.param(
            {
                "flow_type": "options",
                "entity_id": VISITORS,
                "entry_id": "hue:8K2M",
            },
            ENTITY_ID_ERROR,
            id="with_entry_id",
        ),
    ],
)
async def test_start_flow_errors(
    call: ToolCaller, tool_args: JsonObjectType, error: str
) -> None:
    """Test errors when a helper flow is started."""
    result = await call("config__start_flow", tool_args)
    assert result == llm.ToolResult(data={"error": error}, error=True)
