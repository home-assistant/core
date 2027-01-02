"""Tests for the llm helpers."""

from datetime import UTC, datetime
from decimal import Decimal
import time
from unittest.mock import AsyncMock, MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    mock_integration,
)

from homeassistant.components import llm as llm_component
from homeassistant.components.climate import ClimateEntityCapabilityAttribute, HVACMode
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.intent import async_register_timer_handler
from homeassistant.components.script import ScriptConfig
from homeassistant.components.timer_list import DOMAIN as TIMER_LIST_DOMAIN
from homeassistant.const import EntityStateAttribute
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    intent,
    llm,
    selector,
)
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType


@pytest.fixture(autouse=True)
async def setup_llm(hass: HomeAssistant) -> None:
    """Set up the llm integration so the Assist API can pull tools from it."""
    assert await async_setup_component(hass, "llm", {})


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return tool input context."""
    return llm.LLMContext(
        platform="",
        context=None,
        language=None,
        assistant="conversation",
        device_id=None,
    )


class MyAPI(llm.API):
    """Test API."""

    prompt: str = ""
    tools: list[llm.Tool] = []

    async def async_get_api_instance(self, _: llm.ToolInput) -> llm.APIInstance:
        """Return a list of tools."""
        return llm.APIInstance(self, self.prompt, llm_context, self.tools)


async def test_get_api_no_existing(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting an llm api where no config exists."""
    with pytest.raises(HomeAssistantError):
        await llm.async_get_api(hass, "non-existing", llm_context)


async def test_register_api(hass: HomeAssistant, llm_context: llm.LLMContext) -> None:
    """Test registering an llm api."""

    api = MyAPI(hass=hass, id="test", name="Test")
    llm.async_register_api(hass, api)

    instance = await llm.async_get_api(hass, "test", llm_context)
    assert instance.api is api
    assert api in llm.async_get_apis(hass)

    with pytest.raises(HomeAssistantError):
        llm.async_register_api(hass, api)


async def test_unregister_api(hass: HomeAssistant, llm_context: llm.LLMContext) -> None:
    """Test unregistering an llm api."""

    unreg = llm.async_register_api(hass, MyAPI(hass=hass, id="test", name="Test"))
    assert await llm.async_get_api(hass, "test", llm_context)
    unreg()
    with pytest.raises(HomeAssistantError):
        assert await llm.async_get_api(hass, "test", llm_context)


async def test_reregister_api(hass: HomeAssistant, llm_context: llm.LLMContext) -> None:
    """Test unregistering an llm api then re-registering with the same id."""

    unreg = llm.async_register_api(hass, MyAPI(hass=hass, id="test", name="Test"))
    assert await llm.async_get_api(hass, "test", llm_context)
    unreg()
    llm.async_register_api(hass, MyAPI(hass=hass, id="test", name="Test"))
    assert await llm.async_get_api(hass, "test", llm_context)


async def test_unregister_twice(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test unregistering an llm api twice."""

    unreg = llm.async_register_api(hass, MyAPI(hass=hass, id="test", name="Test"))
    assert await llm.async_get_api(hass, "test", llm_context)
    unreg()

    # Unregistering twice is a bug that should not happen
    with pytest.raises(KeyError):
        unreg()


async def test_multiple_apis(hass: HomeAssistant, llm_context: llm.LLMContext) -> None:
    """Test registering multiple APIs."""

    unreg1 = llm.async_register_api(hass, MyAPI(hass=hass, id="test-1", name="Test 1"))
    llm.async_register_api(hass, MyAPI(hass=hass, id="test-2", name="Test 2"))

    # Verify both Apis are registered
    assert await llm.async_get_api(hass, "test-1", llm_context)
    assert await llm.async_get_api(hass, "test-2", llm_context)

    # Unregister and verify only one is left
    unreg1()

    with pytest.raises(HomeAssistantError):
        assert await llm.async_get_api(hass, "test-1", llm_context)

    assert await llm.async_get_api(hass, "test-2", llm_context)


async def test_get_api_with_api_objects(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting an API from a list of ids and API objects."""
    llm.async_register_api(hass, MyAPI(hass=hass, id="test-1", name="Test 1"))
    unregistered_api = MyAPI(hass=hass, id="test-2", name="Test 2")

    instance = await llm.async_get_api(hass, [unregistered_api], llm_context)
    assert instance.api is unregistered_api

    instance = await llm.async_get_api(hass, ["test-1", unregistered_api], llm_context)
    assert isinstance(instance.api, llm.MergedAPI)
    assert instance.api.id == "test-1|test-2"
    assert instance.api.llm_apis[1] is unregistered_api

    with pytest.raises(HomeAssistantError, match="API test-3 not found"):
        await llm.async_get_api(hass, ["test-3", unregistered_api], llm_context)


async def test_static_api(hass: HomeAssistant, llm_context: llm.LLMContext) -> None:
    """Test an API made from a prompt and tools."""

    class MyTool(llm.Tool):
        name = "test_domain__test_tool"
        description = "Test tool"
        parameters = probatio.Schema({})
        integration = "test_domain"

        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            return llm.ToolResult(data={"called": True})

    tool = MyTool()
    api = llm.StaticAPI(
        hass=hass, id="test-api", name="Test", api_prompt="Test prompt", tools=[tool]
    )
    instance = await llm.async_get_api(hass, [api], llm_context)

    assert instance.api is api
    assert instance.api_prompt == "Test prompt"
    assert instance.tools == [tool]
    result = await instance.async_call_tool(
        llm.ToolInput(tool_name="test_domain__test_tool", tool_args={})
    )
    assert result.data == {"called": True}


@pytest.mark.parametrize("name", ["test_tool", "test-api__test_tool"])
def test_static_api_rejects_unprefixed_tool_name(
    hass: HomeAssistant, name: str
) -> None:
    """A tool name has to start with the domain of its integration."""
    tool = llm.Tool()
    tool.name = name
    tool.integration = "test_domain"

    with pytest.raises(ValueError, match="has to start with 'test_domain__'"):
        llm.StaticAPI(
            hass=hass,
            id="test-api",
            name="Test",
            api_prompt="Test prompt",
            tools=[tool],
        )


async def test_static_api_tool_without_integration(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """A tool that no integration provides keeps its name."""
    tool = llm.Tool()
    tool.name = "test_tool"
    api = llm.StaticAPI(
        hass=hass, id="test-api", name="Test", api_prompt="Test prompt", tools=[tool]
    )
    instance = await llm.async_get_api(hass, [api], llm_context)

    assert instance.tools == [tool]


async def test_get_api_requires_admin(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
) -> None:
    """Test async_get_api enforces requires_admin."""
    admin_api = MyAPI(hass=hass, id="admin-api", name="Admin API", requires_admin=True)
    user_api = MyAPI(hass=hass, id="user-api", name="User API", requires_admin=False)
    llm.async_register_api(hass, admin_api)
    llm.async_register_api(hass, user_api)

    admin_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    read_only_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_read_only_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    no_user_context = llm.LLMContext(
        platform="test",
        context=None,
        language="*",
        assistant="conversation",
        device_id=None,
    )

    # Allowed for user API regardless of user
    assert await llm.async_get_api(hass, "user-api", read_only_context)
    assert await llm.async_get_api(hass, "user-api", no_user_context)

    # Allowed for admin API with admin user
    assert await llm.async_get_api(hass, "admin-api", admin_context)

    # Denied for admin API without admin user
    with pytest.raises(Unauthorized):
        await llm.async_get_api(hass, "admin-api", read_only_context)

    with pytest.raises(Unauthorized):
        await llm.async_get_api(hass, "admin-api", no_user_context)

    # Merged API requiring admin also enforces check
    assert await llm.async_get_api(hass, ["user-api", "admin-api"], admin_context)

    with pytest.raises(Unauthorized):
        await llm.async_get_api(hass, ["user-api", "admin-api"], read_only_context)

    # An API object that is not registered also enforces the check
    admin_api = MyAPI(
        hass=hass, id="unregistered-admin-api", name="Admin", requires_admin=True
    )
    assert await llm.async_get_api(hass, ["user-api", admin_api], admin_context)

    with pytest.raises(Unauthorized):
        await llm.async_get_api(hass, ["user-api", admin_api], read_only_context)


async def test_call_tool_no_existing(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test calling an llm tool where no config exists."""
    instance = await llm.async_get_api(hass, "assist", llm_context)
    with pytest.raises(HomeAssistantError):
        await instance.async_call_tool(
            llm.ToolInput("test_tool", {}),
        )


async def test_call_non_intent_tool_preserves_blank_arguments(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test blank arguments are preserved for non-intent tools."""
    tool_args = {"name": "", "response": " ", "other": None}
    tool = MagicMock(spec=llm.Tool)
    tool.name = "test_tool"
    tool.async_call = AsyncMock(
        return_value=llm.ToolResult(data={"tool_args": tool_args})
    )
    instance = llm.APIInstance(
        MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
    )

    result = await instance.async_call_tool(llm.ToolInput(tool.name, tool_args))

    assert result.data == {"tool_args": tool_args}
    assert tool.async_call.await_args.args[1].tool_args is tool_args


async def test_call_tool_result(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test a tool result is returned as is."""
    expected = llm.ToolResult(data={"answer": 42}, error=True)
    tool = MagicMock(spec=llm.Tool)
    tool.name = "test_tool"
    tool.async_call = AsyncMock(return_value=expected)
    instance = llm.APIInstance(
        MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
    )

    assert await instance.async_call_tool(llm.ToolInput(tool.name, {})) == expected


@pytest.mark.usefixtures("mock_integration_frame")
async def test_call_tool_deprecated_json_object(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test returning a JSON object from a tool is reported."""
    tool = MagicMock(spec=llm.Tool)
    tool.name = "test_tool"
    tool.async_call = AsyncMock(return_value={"answer": 42})
    instance = llm.APIInstance(
        MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
    )

    with pytest.raises(RuntimeError, match="returns a JSON object from a tool"):
        await instance.async_call_tool(llm.ToolInput(tool.name, {}))


async def test_call_tool_deprecated_json_object_custom_integration(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a custom integration tool returning a JSON object is logged, not raised."""
    mock_integration(hass, MockModule("my_custom"), built_in=False)

    class CustomTool(llm.Tool):
        """Tool provided by a custom integration."""

        name = "test_tool"

        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> JsonObjectType:
            """Return a plain JSON object."""
            return {"answer": 42}

    # The tool call has returned by the time it is reported, so the domain is
    # taken from the tool rather than the stack.
    CustomTool.__module__ = "custom_components.my_custom.llm"
    tool = CustomTool()
    instance = llm.APIInstance(
        MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
    )

    assert await instance.async_call_tool(
        llm.ToolInput(tool.name, {})
    ) == llm.ToolResult(data={"answer": 42})
    assert "returns a JSON object from a tool" in caplog.text


def _untagged_tool(module: str) -> llm.Tool:
    """Return a tool that does not record the integration providing it."""

    class UntaggedTool(llm.Tool):
        """Tool that declares no integration."""

        name = "test_tool"

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, _: llm.LLMContext
        ) -> llm.ToolResult:
            return llm.ToolResult(data={})

    # The tool is reported against the integration its class comes from.
    UntaggedTool.__module__ = module
    return UntaggedTool()


async def test_api_instance_reports_untagged_tool_for_custom_integration(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a custom integration is warned about a tool without an integration."""
    mock_integration(hass, MockModule("my_custom"), built_in=False)
    tool = _untagged_tool("custom_components.my_custom.llm")

    llm.APIInstance(MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool])

    assert "provides the LLM tool test_tool without an integration" in caplog.text


async def test_api_instance_raises_untagged_tool_for_core_integration(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
) -> None:
    """Test a core integration must record the integration on its tools."""
    mock_integration(hass, MockModule("my_core"))
    tool = _untagged_tool("homeassistant.components.my_core.llm")

    with pytest.raises(
        RuntimeError, match="provides the LLM tool test_tool without an integration"
    ):
        llm.APIInstance(
            MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
        )


async def test_api_instance_reports_untagged_tool_from_the_api(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a tool defined outside an integration is reported against its API."""
    mock_integration(hass, MockModule("my_custom"), built_in=False)
    tool = _untagged_tool("homeassistant.helpers.llm")

    class CustomAPI(MyAPI):
        """API provided by a custom integration."""

    CustomAPI.__module__ = "custom_components.my_custom.llm_api"
    llm.APIInstance(
        CustomAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
    )

    assert (
        "custom integration 'my_custom' provides the LLM tool test_tool without an "
        "integration" in caplog.text
    )
    # The tool carries the domain until the requirement is enforced.
    assert tool.integration == "my_custom"


async def test_merged_api_reports_untagged_tool_once(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a merged API reports the wrapped tool under its own name."""
    mock_integration(hass, MockModule("my_custom"), built_in=False)

    api = MyAPI(hass=hass, id="api-1", name="API 1")
    api.tools = [_untagged_tool("custom_components.my_custom.llm")]
    llm.async_register_api(hass, api)
    other = MyAPI(hass=hass, id="api-2", name="API 2")
    llm.async_register_api(hass, other)

    await llm.async_get_api(hass, ["api-1", "api-2"], llm_context)

    assert "provides the LLM tool test_tool without an integration" in caplog.text
    # The wrapper reports the tool it wraps, so the report is not repeated.
    assert caplog.text.count("without an integration") == 1


def test_tool_metadata_defaults() -> None:
    """Test a tool that declares no metadata is taken to be unsafe."""

    class MyTool(llm.Tool):
        name = "test_tool"

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, _: llm.LLMContext
        ) -> llm.ToolResult:
            return llm.ToolResult(data={})

    tool = MyTool()
    assert tool.title is None
    assert tool.integration is None
    assert tool.annotations == llm.ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=True
    )


def test_intent_tool_metadata() -> None:
    """Test an intent tool takes the metadata of the integration exposing it."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"

    annotations = llm.ToolAnnotations(read_only=True, open_world=False)
    tool = llm.IntentTool(
        "test_tool",
        MyIntentHandler(),
        title="Test tool",
        integration="my_integration",
        annotations=annotations,
    )

    assert tool.title == "Test tool"
    assert tool.integration == "my_integration"
    assert tool.annotations == annotations

    # An intent tool that declares nothing keeps the unsafe defaults.
    tool = llm.IntentTool("test_tool", MyIntentHandler())
    assert tool.title is None
    assert tool.integration is None
    assert tool.annotations == llm.ToolAnnotations()


def test_namespaced_tool_keeps_metadata() -> None:
    """Test a namespaced tool carries the metadata of the tool it wraps."""

    class MyTool(llm.Tool):
        name = "test_tool"
        title = "Test tool"
        annotations = llm.ToolAnnotations(read_only=True, open_world=False)
        integration = "my_integration"

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, _: llm.LLMContext
        ) -> llm.ToolResult:
            return llm.ToolResult(data={})

    tool = MyTool()
    namespaced = llm.NamespacedTool("test_api", tool)

    assert namespaced.name == "test_api__test_tool"
    assert namespaced.title == tool.title
    assert namespaced.annotations == tool.annotations
    assert namespaced.integration == tool.integration


@pytest.mark.parametrize("namespaced", [False, True])
async def test_intent_tool_omits_blank_arguments(
    hass: HomeAssistant, llm_context: llm.LLMContext, namespaced: bool
) -> None:
    """Test direct and namespaced intent tools omit blank arguments."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"
        slot_schema = {
            probatio.Optional("name"): intent.non_empty_string,
            probatio.Optional("response"): cv.string,
            probatio.Optional("count"): probatio.Coerce(int),
            probatio.Optional("enabled"): cv.boolean,
        }

    intent_tool = llm.IntentTool("test_intent", MyIntentHandler(), integration="test")
    tool: llm.Tool = (
        llm.NamespacedTool("test_api", intent_tool) if namespaced else intent_tool
    )
    tool_args = {
        "name": "",
        "response": " \t",
        "other": None,
        "count": 0,
        "enabled": False,
    }
    tool_input = llm.ToolInput(tool.name, tool_args)
    instance = llm.APIInstance(
        MyAPI(hass=hass, id="test", name="Test"), "", llm_context, [tool]
    )
    intent_response = intent.IntentResponse("*")

    with patch(
        "homeassistant.helpers.intent.async_handle", return_value=intent_response
    ) as mock_intent_handle:
        await instance.async_call_tool(tool_input)

    assert mock_intent_handle.await_args.kwargs["slots"] == {
        "count": {"value": 0},
        "enabled": {"value": False},
    }
    assert tool_input.tool_args is tool_args
    assert tool_args == {
        "name": "",
        "response": " \t",
        "other": None,
        "count": 0,
        "enabled": False,
    }


@pytest.mark.parametrize(
    ("tool_args", "unknown"),
    [
        ({"entity_id": "light.kitchen", "brightness": 20}, "entity_id"),
        (
            {"name": "Kitchen", "entityId": "light.kitchen", "other": 1},
            "entityId, other",
        ),
        # The tool fills this slot from the context of the call.
        ({"name": "Kitchen", "preferred_area_id": "kitchen"}, "preferred_area_id"),
    ],
)
async def test_intent_tool_rejects_unknown_arguments(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tool_args: dict[str, object],
    unknown: str,
) -> None:
    """Test an intent tool refuses an argument that the intent does not have."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"
        slot_schema = {
            probatio.Any("name", "area"): intent.non_empty_string,
            probatio.Optional("brightness"): probatio.Coerce(int),
            probatio.Optional("preferred_area_id"): cv.string,
        }

    tool = llm.IntentTool("test_intent", MyIntentHandler(), integration="test")

    with (
        patch("homeassistant.helpers.intent.async_handle") as mock_intent_handle,
        pytest.raises(
            probatio.Invalid,
            match=(
                f"^Unknown arguments: {unknown}\\."
                " Valid arguments: area, brightness, name$"
            ),
        ),
    ):
        await tool.async_call(hass, llm.ToolInput(tool.name, tool_args), llm_context)

    mock_intent_handle.assert_not_called()


async def test_intent_tool_accepts_marker_wrapped_alternatives(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test an intent tool accepts each name of a required set of alternatives."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"
        slot_schema = {
            probatio.Required(probatio.Any("hours", "minutes")): cv.positive_int,
        }

    tool = llm.IntentTool("test_intent", MyIntentHandler(), integration="test")

    with patch(
        "homeassistant.helpers.intent.async_handle",
        return_value=intent.IntentResponse("*"),
    ) as mock_intent_handle:
        await tool.async_call(
            hass, llm.ToolInput(tool.name, {"minutes": 5}), llm_context
        )

    assert mock_intent_handle.await_args.kwargs["slots"] == {"minutes": {"value": 5}}

    with pytest.raises(
        probatio.Invalid,
        match=r"^Unknown arguments: days\. Valid arguments: hours, minutes$",
    ):
        await tool.async_call(hass, llm.ToolInput(tool.name, {"days": 1}), llm_context)


async def test_intent_tool_refuses_argument_removed_from_parameters(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test an intent tool refuses an argument that its parameters no longer have."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"
        slot_schema = {
            probatio.Optional("name"): cv.string,
            probatio.Optional("hidden"): cv.string,
        }

    tool = llm.IntentTool("test_intent", MyIntentHandler(), integration="test")
    tool.parameters = probatio.Schema({probatio.Optional("name"): cv.string})

    with pytest.raises(
        probatio.Invalid, match=r"^Unknown arguments: hidden\. Valid arguments: name$"
    ):
        await tool.async_call(
            hass, llm.ToolInput(tool.name, {"hidden": "value"}), llm_context
        )


async def test_intent_tool_without_slot_schema_passes_arguments(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test an intent tool passes all arguments to an intent without a slot schema."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"

    tool = llm.IntentTool("test_intent", MyIntentHandler(), integration="test")

    with patch(
        "homeassistant.helpers.intent.async_handle",
        return_value=intent.IntentResponse("*"),
    ) as mock_intent_handle:
        await tool.async_call(
            hass, llm.ToolInput(tool.name, {"anything": "value"}), llm_context
        )

    assert mock_intent_handle.await_args.kwargs["slots"] == {
        "anything": {"value": "value"}
    }


async def test_assist_api(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test calling an IntentTool through the Assist API."""
    assert await async_setup_component(hass, "homeassistant", {})

    test_context = Context()
    llm_context = llm.LLMContext(
        platform="test_platform",
        context=test_context,
        language="*",
        assistant="conversation",
        device_id=None,
        agent_id="conversation.test_agent",
    )
    schema = {
        probatio.Optional("area"): cv.string,
        probatio.Optional("floor"): cv.string,
        probatio.Optional("preferred_area_id"): cv.string,
        probatio.Optional("preferred_floor_id"): cv.string,
    }

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"
        slot_schema = schema

    intent_handler = MyIntentHandler()

    tool = llm.IntentTool("test_intent", intent_handler, integration="test")
    assert tool.name == "test_intent"
    assert tool.description == "Execute Home Assistant test_intent intent"
    assert tool.parameters == probatio.Schema(
        {
            probatio.Optional("area"): cv.string,
            probatio.Optional("floor"): cv.string,
            # No preferred_area_id, preferred_floor_id
        }
    )
    assert str(tool) == "<IntentTool - test_intent>"

    api = next(api for api in llm.async_get_apis(hass) if api.id == "assist")
    instance = llm.APIInstance(
        api=api,
        api_prompt="",
        llm_context=llm_context,
        tools=[tool],
    )

    assert test_context.json_fragment  # To reproduce an error case in tracing
    intent_response = intent.IntentResponse("*")
    intent_response.async_set_states(
        [State("light.matched", "on")], [State("light.unmatched", "on")]
    )
    intent_response.async_set_speech("Some speech")
    intent_response.async_set_card("Card title", "card content")
    intent_response.async_set_speech_slots({"hello": 1})
    intent_response.async_set_reprompt("Do it again")
    tool_input = llm.ToolInput(
        tool_name="test_intent",
        tool_args={"area": "kitchen", "floor": "ground_floor"},
    )

    with patch(
        "homeassistant.helpers.intent.async_handle", return_value=intent_response
    ) as mock_intent_handle:
        response = await instance.async_call_tool(tool_input)

    mock_intent_handle.assert_awaited_once_with(
        hass=hass,
        platform="test_platform",
        intent_type="test_intent",
        slots={
            "area": {"value": "kitchen"},
            "floor": {"value": "ground_floor"},
        },
        text_input=None,
        context=test_context,
        language="*",
        assistant="conversation",
        device_id=None,
        conversation_agent_id="conversation.test_agent",
    )
    assert response.data == {
        "data": {
            "failed": [],
            "success": [],
        },
        "reprompt": {
            "plain": {
                "extra_data": None,
                "reprompt": "Do it again",
            },
        },
        "response_type": "action_done",
        "speech": {
            "plain": {
                "extra_data": None,
                "speech": "Some speech",
            },
        },
        "speech_slots": {
            "hello": 1,
        },
    }

    # Call with a device/area/floor
    entry = MockConfigEntry(title=None)
    entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={("test", "1234")},
        suggested_area="Test Area",
    )
    area = area_registry.async_get_area_by_name("Test Area")
    floor = floor_registry.async_create("2")
    area_registry.async_update(area.id, floor_id=floor.floor_id)
    llm_context.device_id = device.id

    with patch(
        "homeassistant.helpers.intent.async_handle", return_value=intent_response
    ) as mock_intent_handle:
        response = await instance.async_call_tool(tool_input)

    mock_intent_handle.assert_awaited_once_with(
        hass=hass,
        platform="test_platform",
        intent_type="test_intent",
        slots={
            "area": {"value": "kitchen"},
            "floor": {"value": "ground_floor"},
            "preferred_area_id": {"value": area.id},
            "preferred_floor_id": {"value": floor.floor_id},
        },
        text_input=None,
        context=test_context,
        language="*",
        assistant="conversation",
        device_id=device.id,
        conversation_agent_id="conversation.test_agent",
    )
    assert response.data == {
        "data": {
            "failed": [],
            "success": [],
        },
        "response_type": "action_done",
        "reprompt": {
            "plain": {
                "extra_data": None,
                "reprompt": "Do it again",
            },
        },
        "speech": {
            "plain": {
                "extra_data": None,
                "speech": "Some speech",
            },
        },
        "speech_slots": {
            "hello": 1,
        },
    }


async def test_assist_api_get_timer_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test getting timer tools with Assist API."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    api = await llm.async_get_api(hass, "assist", llm_context)

    assert "intent__HassStartTimer" not in [tool.name for tool in api.tools]

    llm_context.device_id = "test_device"

    async_register_timer_handler(hass, "test_device", lambda *args: None)

    api = await llm.async_get_api(hass, "assist", llm_context)
    assert "intent__HassStartTimer" in [tool.name for tool in api.tools]


async def test_assist_api_description(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test that the intent handler description is used for the tool."""

    class MyIntentHandler(intent.IntentHandler):
        intent_type = "test_intent"
        description = "my intent handler"

    tool = llm.IntentTool("test_intent", MyIntentHandler(), integration="test")
    assert tool.name == "test_intent"
    assert tool.description == "my intent handler"


async def test_assist_api_prompt(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test prompt for the assist API."""
    assert await async_setup_component(hass, TIMER_LIST_DOMAIN, {})
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    context = Context()
    llm_context = llm.LLMContext(
        platform="test_platform",
        context=context,
        language="*",
        assistant="conversation",
        device_id=None,
    )
    api = await llm.async_get_api(hass, "assist", llm_context)

    assert api.api_prompt == (
        "Only if the user wants to control a device, tell them to expose"
        " entities to their "
        "voice assistant in Home Assistant."
    )

    # Expose entities

    # Create a script with a unique ID
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "test_script": {
                    "description": "This is a test script",
                    "sequence": [],
                    "fields": {
                        "beer": {"description": "Number of beers"},
                        "wine": {},
                    },
                },
                "script_with_no_fields": {
                    "description": "This is another test script",
                    "sequence": [],
                },
            }
        },
    )
    async_expose_entity(hass, "conversation", "script.test_script", True)
    async_expose_entity(hass, "conversation", "script.script_with_no_fields", True)

    entry = MockConfigEntry(title=None)
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={("test", "123456")},
        suggested_area="Test Area",
    )
    area = area_registry.async_get_area_by_name("Test Area")
    area_registry.async_update(area.id, aliases=["Alternative name"])
    entry1 = entity_registry.async_get_or_create(
        "light",
        "kitchen",
        "mock-id-kitchen",
        original_name="Kitchen",
        suggested_object_id="kitchen",
    )
    entry2 = entity_registry.async_get_or_create(
        "light",
        "living_room",
        "mock-id-living-room",
        original_name="Living Room",
        suggested_object_id="living_room",
        device_id=device.id,
    )
    hass.states.async_set(
        entry1.entity_id,
        "on",
        {
            "friendly_name": "Kitchen",
            "temperature": Decimal("0.9"),
            "humidity": 65,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "°C",
        },
    )
    hass.states.async_set(entry2.entity_id, "on", {"friendly_name": "Living Room"})
    thermostat_id = "climate.thermostat"
    hass.states.async_set(
        thermostat_id,
        HVACMode.HEAT,
        {
            "friendly_name": "Thermostat",
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.OFF,
                HVACMode.HEAT,
                HVACMode.COOL,
            ],
        },
    )
    async_expose_entity(hass, "conversation", thermostat_id, True)

    # Create two sensors with different display precisions
    power1 = entity_registry.async_get_or_create(
        "sensor",
        "power1",
        "mock-id-power-1",
        original_name="Power 1",
        suggested_object_id="power1",
        device_id=device.id,
    )
    entity_registry.async_update_entity_options(
        power1.entity_id,
        "sensor",
        {"display_precision": 0},
    )
    hass.states.async_set(
        power1.entity_id,
        "1234.1234",
        {"friendly_name": "Power 1"},
    )
    async_expose_entity(hass, "conversation", power1.entity_id, True)
    power2 = entity_registry.async_get_or_create(
        "sensor",
        "power2",
        "mock-id-power-2",
        original_name="Power 2",
        suggested_object_id="power2",
        device_id=device.id,
    )
    entity_registry.async_update_entity_options(
        power2.entity_id,
        "sensor",
        {"suggested_display_precision": 2},
    )
    hass.states.async_set(
        power2.entity_id,
        "1234.1234",
        {"friendly_name": "Power 2"},
    )
    async_expose_entity(hass, "conversation", power2.entity_id, True)

    def create_entity(
        device: dr.DeviceEntry,
        write_state=True,
        aliases: list[er.AliasEntry] | None = None,
    ) -> None:
        """Create an entity for a device and track entity_id."""
        entity = entity_registry.async_get_or_create(
            "light",
            "test",
            device.id,
            device_id=device.id,
            original_name=str(device.name or "Unnamed Device"),
            suggested_object_id=str(device.name or "unnamed_device"),
        )
        if aliases:
            entity_registry.async_update_entity(entity.entity_id, aliases=aliases)
        if write_state:
            entity.write_unavailable_state(hass)

    create_entity(
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={("test", "1234")},
            name="Test Device",
            manufacturer="Test Manufacturer",
            model="Test Model",
            suggested_area="Test Area",
        ),
        aliases=[er.COMPUTED_NAME, "my test light"],
    )
    for i in range(3):
        create_entity(
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                connections={("test", f"{i}abcd")},
                name="Test Service",
                manufacturer="Test Manufacturer",
                model="Test Model",
                suggested_area="Test Area",
                entry_type=dr.DeviceEntryType.SERVICE,
            )
        )
    create_entity(
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={("test", "5678")},
            name="Test Device 2",
            manufacturer="Test Manufacturer 2",
            model="Device 2",
            suggested_area="Test Area 2",
        )
    )
    create_entity(
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={("test", "9876")},
            name="Test Device 3",
            manufacturer="Test Manufacturer 3",
            model="Test Model 3A",
            suggested_area="Test Area 2",
        )
    )
    create_entity(
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={("test", "qwer")},
            name="Test Device 4",
            suggested_area="Test Area 2",
        )
    )
    device2 = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={("test", "9876-disabled")},
        name="Test Device 3 - disabled",
        manufacturer="Test Manufacturer 3",
        model="Test Model 3A",
        suggested_area="Test Area 2",
    )
    device_registry.async_update_device(
        device2.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    create_entity(device2, False)
    create_entity(
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={("test", "9876-no-name")},
            manufacturer="Test Manufacturer NoName",
            model="Test Model NoName",
            suggested_area="Test Area 2",
        )
    )
    create_entity(
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={("test", "9876-integer-values")},
            name="1",
            manufacturer="2",
            model="3",
            suggested_area="Test Area 2",
        )
    )
    exposed_entities_prompt = """\
Live Context: An overview of the areas and the devices in this smart home:
- names: '1'
  domain: light
  state: unavailable
  areas: Test Area 2
- names: Kitchen
  domain: light
  state: 'on'
  attributes:
    temperature: '0.9'
    humidity: '65'
    unit_of_measurement: °C
- names: Living Room
  domain: light
  state: 'on'
  areas: Test Area, Alternative name
- names: Power 1
  domain: sensor
  state: '1234'
  areas: Test Area, Alternative name
- names: Power 2
  domain: sensor
  state: '1234.12'
  areas: Test Area, Alternative name
- names: Test Device, my test light
  domain: light
  state: unavailable
  areas: Test Area, Alternative name
- names: Test Device 2
  domain: light
  state: unavailable
  areas: Test Area 2
- names: Test Device 3
  domain: light
  state: unavailable
  areas: Test Area 2
- names: Test Device 4
  domain: light
  state: unavailable
  areas: Test Area 2
- names: Test Service
  domain: light
  state: unavailable
  areas: Test Area, Alternative name
- names: Test Service
  domain: light
  state: unavailable
  areas: Test Area, Alternative name
- names: Test Service
  domain: light
  state: unavailable
  areas: Test Area, Alternative name
- names: Thermostat
  domain: climate
  state: heat
  attributes:
    hvac_modes:
    - 'off'
    - heat
    - cool
- names: Unnamed Device
  domain: light
  state: unavailable
  areas: Test Area 2
"""
    stateless_exposed_entities_prompt = """\
Static Context: An overview of the areas and the devices in this smart home:
- names: '1'
  domain: light
  areas: Test Area 2
- names: Kitchen
  domain: light
- names: Living Room
  domain: light
  areas: Test Area, Alternative name
- names: Power 1
  domain: sensor
  areas: Test Area, Alternative name
- names: Power 2
  domain: sensor
  areas: Test Area, Alternative name
- names: Test Device, my test light
  domain: light
  areas: Test Area, Alternative name
- names: Test Device 2
  domain: light
  areas: Test Area 2
- names: Test Device 3
  domain: light
  areas: Test Area 2
- names: Test Device 4
  domain: light
  areas: Test Area 2
- names: Test Service
  domain: light
  areas: Test Area, Alternative name
- names: Test Service
  domain: light
  areas: Test Area, Alternative name
- names: Test Service
  domain: light
  areas: Test Area, Alternative name
- names: Thermostat
  domain: climate
- names: Unnamed Device
  domain: light
  areas: Test Area 2
"""
    first_part_prompt = (
        "When controlling Home Assistant always call the intent tools. "
        "Use intent__HassTurnOn to lock and intent__HassTurnOff to unlock a lock. "
        "When controlling a device, prefer passing just name and domain. "
        "When controlling an area, prefer passing just area name and domain."
    )
    no_timer_prompt = "This device is not able to start timers."

    area_prompt = (
        "When a user asks to turn on all devices of a specific type, "
        "ask the user to specify an area, unless there is only one device of that type."
    )
    dynamic_context_prompt = (
        "You ARE equipped to answer questions about the"
        " current state of\nthe home by retrieving"
        " live context. This is a primary"
        " function. Do not state you lack the\n"
        "functionality if the question requires live"
        " data.\nIf the user asks about device"
        ' existence/type (e.g., "Do I have lights in'
        ' the bedroom?"): Answer\nfrom the static'
        " context below.\nIf the user asks about the"
        ' CURRENT state, value, or mode (e.g., "Is'
        ' the lock locked?",\n"Is the fan on?",'
        ' "What mode is the thermostat in?", "What'
        ' is the temperature outside?"):\n'
        "    1.  Recognize this requires live data.\n"
        "    2.  You MUST use the provided tool to retrieve live context. This"
        " tool will provide the needed real-time"
        " information (like temperature from the local"
        " weather, lock status, etc.).\n"
        "    3.  Use the tool's response to answer"
        " the user accurately, stating the actual value"
        " or state it returned.\n"
        "    4.  You MUST call the live context tool again for every new"
        " question about current state. This includes repeated questions"
        " and questions about devices already listed in an earlier result."
        " The data from previous turns could be outdated.\n"
        "For general knowledge questions not about the"
        " home: Answer truthfully from internal"
        " knowledge.\n"
    )
    api = await llm.async_get_api(hass, "assist", llm_context)
    assert api.api_prompt == (
        f"""{dynamic_context_prompt}
{stateless_exposed_entities_prompt}
{first_part_prompt}
{area_prompt}
{no_timer_prompt}"""
    )

    # Verify that the homeassistant__GetLiveContext tool returns the same results
    # as the exposed_entities_prompt
    result = await api.async_call_tool(
        llm.ToolInput(tool_name="homeassistant__GetLiveContext", tool_args={})
    )
    assert result.data == {"result": exposed_entities_prompt}

    # Fake that request is made from a specific device ID with an area
    llm_context.device_id = device.id
    area_prompt = (
        "You are in area Test Area and all generic commands like 'turn on the lights' "
        "should target this area."
    )
    api = await llm.async_get_api(hass, "assist", llm_context)
    assert api.api_prompt == (
        f"""{dynamic_context_prompt}
{stateless_exposed_entities_prompt}
{first_part_prompt}
{area_prompt}
{no_timer_prompt}"""
    )

    # Add floor
    floor = floor_registry.async_create("2")
    area_registry.async_update(area.id, floor_id=floor.floor_id)
    area_prompt = (
        "You are in area Test Area (floor 2) and all generic commands"
        " like 'turn on the lights' "
        "should target this area."
    )
    api = await llm.async_get_api(hass, "assist", llm_context)
    assert api.api_prompt == (
        f"""{dynamic_context_prompt}
{stateless_exposed_entities_prompt}
{first_part_prompt}
{area_prompt}
{no_timer_prompt}"""
    )

    # Register device for timers
    async_register_timer_handler(hass, device.id, lambda *args: None)

    api = await llm.async_get_api(hass, "assist", llm_context)
    # The no_timer_prompt is gone
    assert api.api_prompt == (
        f"""{dynamic_context_prompt}
{stateless_exposed_entities_prompt}
{first_part_prompt}
{area_prompt}"""
    )


async def test_action_tool(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test ActionTool schema, area/floor resolution and parameter caching.

    Exercised through scripts, the only ActionTool the assist API builds.
    """
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    context = Context()
    llm_context = llm.LLMContext(
        platform="test_platform",
        context=context,
        language="*",
        assistant="conversation",
        device_id=None,
    )

    # Create a script with a unique ID
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "test_script": {
                    "alias": "test script",
                    "description": "This is a test script",
                    "sequence": [
                        {"variables": {"result": {"drinks": 2}}},
                        {"stop": True, "response_variable": "result"},
                    ],
                    "fields": {
                        "beer": {"description": "Number of beers", "required": True},
                        "wine": {"selector": {"number": {"min": 0, "max": 3}}},
                        "where": {"selector": {"area": {}}},
                        "area_list": {"selector": {"area": {"multiple": True}}},
                        "floor": {"selector": {"floor": {}}},
                        "floor_list": {"selector": {"floor": {"multiple": True}}},
                        "extra_field": {"selector": {"area": {}}},
                    },
                },
                "script_with_no_fields": {
                    "alias": "test script 2",
                    "description": "This is another test script",
                    "sequence": [],
                },
                "unexposed_script": {
                    "sequence": [],
                },
            }
        },
    )
    async_expose_entity(hass, "conversation", "script.test_script", True)
    async_expose_entity(hass, "conversation", "script.script_with_no_fields", True)

    entity_registry.async_update_entity(
        "script.test_script",
        name="script name",
        aliases=[er.COMPUTED_NAME, "script alias"],
    )

    area = area_registry.async_create("Living room")
    floor = floor_registry.async_create("2")

    assert llm.ACTION_PARAMETERS_CACHE not in hass.data

    api = await llm.async_get_api(hass, "assist", llm_context)

    tools = [tool for tool in api.tools if isinstance(tool, llm.ActionTool)]
    assert len(tools) == 2

    tool = tools[0]
    assert tool.name == "script__test_script"
    assert (
        tool.description
        == "This is a test script. Aliases: ['script alias', 'script name']"
    )
    schema = {
        probatio.Required("beer", description="Number of beers"): cv.string,
        probatio.Optional("wine"): selector.NumberSelector({"min": 0, "max": 3}),
        probatio.Optional("where"): selector.AreaSelector(),
        probatio.Optional("area_list"): selector.AreaSelector({"multiple": True}),
        probatio.Optional("floor"): selector.FloorSelector(),
        probatio.Optional("floor_list"): selector.FloorSelector({"multiple": True}),
        probatio.Optional("extra_field"): selector.AreaSelector(),
    }
    assert tool.parameters.schema == schema

    # The parameter cache stores the base description; ScriptTool appends aliases.
    assert hass.data[llm.ACTION_PARAMETERS_CACHE]["script"] == {
        "test_script": ("This is a test script", probatio.Schema(schema)),
        "script_with_no_fields": ("This is another test script", probatio.Schema({})),
    }

    # Test script with response
    tool_input = llm.ToolInput(
        tool_name="script__test_script",
        tool_args={
            "beer": "3",
            "wine": 0,
            "where": "Living room",
            "area_list": ["Living room"],
            "floor": "2",
            "floor_list": ["2"],
        },
    )

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        side_effect=hass.services.async_call,
    ) as mock_service_call:
        response = await api.async_call_tool(tool_input)

    mock_service_call.assert_awaited_once_with(
        "script",
        "test_script",
        {
            "beer": "3",
            "wine": 0,
            "where": area.id,
            "area_list": [area.id],
            "floor": floor.floor_id,
            "floor_list": [floor.floor_id],
        },
        context=context,
        blocking=True,
        return_response=True,
    )
    assert response.data == {"result": {"drinks": 2}}

    # Test script with no response
    tool_input = llm.ToolInput(
        tool_name="script__script_with_no_fields",
        tool_args={},
    )

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        side_effect=hass.services.async_call,
    ) as mock_service_call:
        response = await api.async_call_tool(tool_input)

    mock_service_call.assert_awaited_once_with(
        "script",
        "script_with_no_fields",
        {},
        context=context,
        blocking=True,
        return_response=True,
    )
    assert response.data == {"result": {}}

    # Test reload script with new parameters
    config = {
        "script": {
            "test_script": ScriptConfig(
                {
                    "description": "This is a new test script",
                    "sequence": [],
                    "mode": "single",
                    "max": 2,
                    "max_exceeded": "WARNING",
                    "trace": {},
                    "fields": {
                        "beer": {"description": "Number of beers", "required": True},
                    },
                }
            )
        }
    }

    with patch(
        "homeassistant.helpers.entity_component.EntityComponent.async_prepare_reload",
        return_value=config,
    ):
        await hass.services.async_call("script", "reload", blocking=True)

    assert hass.data[llm.ACTION_PARAMETERS_CACHE]["script"] == {}

    api = await llm.async_get_api(hass, "assist", llm_context)

    tools = [tool for tool in api.tools if isinstance(tool, llm.ActionTool)]
    assert len(tools) == 2

    tool = tools[0]
    assert tool.name == "script__test_script"
    assert (
        tool.description
        == "This is a new test script. Aliases: ['script alias', 'script name']"
    )
    schema = {probatio.Required("beer", description="Number of beers"): cv.string}
    assert tool.parameters.schema == schema

    assert hass.data[llm.ACTION_PARAMETERS_CACHE]["script"] == {
        "test_script": ("This is a new test script", probatio.Schema(schema)),
        "script_with_no_fields": ("This is another test script", probatio.Schema({})),
    }


async def test_selector_serializer(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Test serialization of Selectors in Open API format."""
    api = await llm.async_get_api(hass, "assist", llm_context)
    selector_serializer = api.custom_serializer

    assert selector_serializer(cv.string) == {"type": "string"}
    assert selector_serializer(cv.boolean) == {"type": "boolean"}
    assert selector_serializer(cv.service) == {"type": "string"}
    assert selector_serializer(intent.non_empty_string) == {"type": "string"}

    assert selector_serializer(selector.ActionSelector()) == {"type": "string"}
    assert selector_serializer(selector.AddonSelector()) == {"type": "string"}
    assert selector_serializer(selector.AreaSelector()) == {"type": "string"}
    assert selector_serializer(selector.AreaSelector({"multiple": True})) == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert selector_serializer(selector.AssistPipelineSelector()) == {"type": "string"}
    assert selector_serializer(
        selector.AttributeSelector({"entity_id": "sensor.test"})
    ) == {"type": "string"}
    assert selector_serializer(selector.BackupLocationSelector()) == {
        "type": "string",
        "pattern": "^(?:\\/backup|\\w+)$",
    }
    assert selector_serializer(selector.BooleanSelector()) == {"type": "boolean"}
    assert selector_serializer(selector.ColorRGBSelector()) == {
        "type": "array",
        "items": {"type": "number"},
        "maxItems": 3,
        "minItems": 3,
        "format": "RGB",
    }
    assert selector_serializer(selector.ColorTempSelector()) == {"type": "number"}
    assert selector_serializer(selector.ColorTempSelector({"min": 0, "max": 1000})) == {
        "type": "number",
        "minimum": 0,
        "maximum": 1000,
    }
    assert selector_serializer(
        selector.ColorTempSelector({"min_mireds": 100, "max_mireds": 1000})
    ) == {"type": "number", "minimum": 100, "maximum": 1000}
    assert selector_serializer(selector.ConditionSelector()) == {
        "type": "array",
        "items": {"nullable": True},
    }
    assert selector_serializer(selector.ConfigEntrySelector()) == {"type": "string"}
    assert selector_serializer(selector.ConstantSelector({"value": "test"})) == {
        "type": "string",
        "enum": ["test"],
    }
    assert selector_serializer(selector.ConstantSelector({"value": 1})) == {
        "type": "integer",
        "enum": [1],
    }
    assert selector_serializer(selector.ConstantSelector({"value": True})) == {
        "type": "boolean",
        "enum": [True],
    }
    assert selector_serializer(selector.QrCodeSelector({"data": "test"})) == {
        "type": "string"
    }
    assert selector_serializer(selector.ConversationAgentSelector()) == {
        "type": "string"
    }
    assert selector_serializer(selector.CountrySelector()) == {
        "type": "string",
        "format": "ISO 3166-1 alpha-2",
    }
    assert selector_serializer(
        selector.CountrySelector({"countries": ["GB", "FR"]})
    ) == {"type": "string", "enum": ["GB", "FR"]}
    assert selector_serializer(selector.DateSelector()) == {
        "type": "string",
        "format": "date",
    }
    assert selector_serializer(selector.DateTimeSelector()) == {
        "type": "string",
        "format": "date-time",
    }
    assert selector_serializer(selector.DeviceSelector()) == {"type": "string"}
    assert selector_serializer(selector.DeviceSelector({"multiple": True})) == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert selector_serializer(selector.DurationSelector()) == {
        "type": "object",
        "properties": {
            "days": {"type": "number"},
            "hours": {"type": "number"},
            "minutes": {"type": "number"},
            "seconds": {"type": "number"},
            "milliseconds": {"type": "number"},
        },
        "additionalProperties": False,
    }
    assert selector_serializer(selector.EntitySelector()) == {
        "type": "string",
        "format": "entity_id",
    }
    assert selector_serializer(selector.EntitySelector({"multiple": True})) == {
        "type": "array",
        "items": {"type": "string", "format": "entity_id"},
    }
    assert selector_serializer(selector.FloorSelector()) == {"type": "string"}
    assert selector_serializer(selector.FloorSelector({"multiple": True})) == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert selector_serializer(selector.IconSelector()) == {"type": "string"}
    assert selector_serializer(selector.LabelSelector()) == {"type": "string"}
    assert selector_serializer(selector.LabelSelector({"multiple": True})) == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert selector_serializer(selector.LanguageSelector()) == {
        "type": "string",
        "format": "RFC 5646",
    }
    assert selector_serializer(
        selector.LanguageSelector({"languages": ["en", "fr"]})
    ) == {"type": "string", "enum": ["en", "fr"]}
    assert selector_serializer(selector.LocationSelector()) == {
        "type": "object",
        "properties": {
            "latitude": {"maximum": 90, "minimum": -90, "type": "number"},
            "longitude": {"maximum": 180, "minimum": -180, "type": "number"},
            "radius": {"type": "number"},
        },
        "required": ["latitude", "longitude"],
        "additionalProperties": False,
    }
    assert selector_serializer(selector.MediaSelector()) == {
        "type": "object",
        "properties": {
            "entity_id": {"type": "string"},
            "media_content_id": {"type": "string"},
            "media_content_type": {"type": "string"},
            "metadata": {"type": "object", "additionalProperties": True},
        },
        "required": ["media_content_id", "media_content_type"],
        "additionalProperties": False,
    }
    assert selector_serializer(selector.MediaSelector({"multiple": True})) == {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "media_content_id": {"type": "string"},
                "media_content_type": {"type": "string"},
                "metadata": {"type": "object", "additionalProperties": True},
            },
            "required": ["media_content_id", "media_content_type"],
            "additionalProperties": False,
        },
    }
    assert selector_serializer(selector.NumberSelector({"mode": "box"})) == {
        "type": "number"
    }
    assert selector_serializer(selector.NumberSelector({"min": 30, "max": 100})) == {
        "type": "number",
        "minimum": 30,
        "maximum": 100,
    }
    assert selector_serializer(selector.ObjectSelector()) == {
        "type": "object",
        "additionalProperties": True,
    }
    assert selector_serializer(
        selector.ObjectSelector(
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": {"text": {}},
                    },
                    "percentage": {
                        "selector": {"number": {"min": 30, "max": 100}},
                    },
                },
                "multiple": False,
                "label_field": "name",
            },
        )
    ) == {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "percentage": {"type": "number", "minimum": 30, "maximum": 100},
        },
        "required": ["name"],
    }
    assert selector_serializer(
        selector.ObjectSelector(
            {
                "fields": {
                    "name": {
                        "required": True,
                        "selector": {"text": {}},
                    },
                    "percentage": {
                        "selector": {"number": {"min": 30, "max": 100}},
                    },
                },
                "multiple": True,
                "label_field": "name",
            },
        )
    ) == {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "percentage": {
                    "type": "number",
                    "minimum": 30,
                    "maximum": 100,
                },
            },
            "required": ["name"],
        },
    }
    assert selector_serializer(
        selector.SelectSelector(
            {
                "options": [
                    {"value": "A", "label": "Letter A"},
                    {"value": "B", "label": "Letter B"},
                    {"value": "C", "label": "Letter C"},
                ]
            }
        )
    ) == {"type": "string", "enum": ["A", "B", "C"]}
    assert selector_serializer(
        selector.SelectSelector({"options": ["A", "B", "C"], "multiple": True})
    ) == {
        "type": "array",
        "items": {"type": "string", "enum": ["A", "B", "C"]},
        "uniqueItems": True,
    }
    assert selector_serializer(
        selector.StateSelector({"entity_id": "sensor.test"})
    ) == {"type": "string"}
    target_schema = selector_serializer(selector.TargetSelector())
    assert target_schema == {
        "type": "object",
        "properties": {
            "area_id": {"items": {"type": "string"}, "type": "array"},
            "device_id": {"items": {"type": "string"}, "type": "array"},
            "entity_id": {"items": {"type": "string"}, "type": "array"},
            "floor_id": {"items": {"type": "string"}, "type": "array"},
            "label_id": {"items": {"type": "string"}, "type": "array"},
        },
        "additionalProperties": False,
    }

    assert selector_serializer(selector.TemplateSelector()) == {
        "type": "string",
        "format": "jinja2",
    }
    assert selector_serializer(selector.TextSelector()) == {"type": "string"}
    assert selector_serializer(selector.TextSelector({"multiple": True})) == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert selector_serializer(selector.ThemeSelector()) == {"type": "string"}
    assert selector_serializer(selector.TimeSelector()) == {
        "type": "string",
        "format": "time",
    }
    assert selector_serializer(selector.TriggerSelector()) == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert selector_serializer(selector.FileSelector({"accept": ".txt"})) == {
        "type": "string"
    }


async def test_no_tools_exposed(hass: HomeAssistant) -> None:
    """Test that tools are not exposed when no entities are exposed."""
    assert await async_setup_component(hass, "homeassistant", {})
    context = Context()
    llm_context = llm.LLMContext(
        platform="test_platform",
        context=context,
        language="*",
        assistant="conversation",
        device_id=None,
    )
    api = await llm.async_get_api(hass, "assist", llm_context)
    # homeassistant__GetLiveContext is always offered; it reports when nothing is exposed.
    assert [tool.name for tool in api.tools] == [
        "homeassistant__GetLiveContext",
        "llm__GetDateTime",
    ]


@pytest.mark.parametrize(
    ("first_name", "second_name"),
    [("API 1", "API 2"), ("Renamed API", "Other API"), ("Same name", "Same name")],
)
async def test_merged_api(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    first_name: str,
    second_name: str,
) -> None:
    """Test an API instance that merges multiple llm apis."""

    class MyTool(llm.Tool):
        def __init__(self, name: str, description: str) -> None:
            self.name = name
            self.description = description
            self.integration = "test"

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, _: llm.LLMContext
        ) -> llm.ToolResult:
            return llm.ToolResult(
                data={"result": {tool_input.tool_name: tool_input.tool_args}}
            )

    api1 = MyAPI(hass=hass, id="api-1", name=first_name)
    api1.prompt = "This is prompt 1"
    api1.tools = [MyTool(name="Tool_1", description="Description 1")]
    llm.async_register_api(hass, api1)

    api2 = MyAPI(hass=hass, id="api-2", name=second_name)
    api2.prompt = "This is prompt 2"
    api2.tools = [MyTool(name="Tool_2", description="Description 2")]
    llm.async_register_api(hass, api2)

    instance = await llm.async_get_api(hass, ["api-1", "api-2"], llm_context)
    assert instance.api.id == "api-1|api-2"
    assert instance.api.requires_admin is False

    assert (
        instance.api_prompt
        == """Follow these instructions for tools from "api-1" (Tool_1):
This is prompt 1

Follow these instructions for tools from "api-2" (Tool_2):
This is prompt 2

"""
    )
    assert [(tool.name, tool.description) for tool in instance.tools] == [
        ("Tool_1", "Description 1"),
        ("Tool_2", "Description 2"),
    ]

    # The test tool returns back the provided arguments so we can verify
    # the original tool is invoked with the correct tool name and args.
    result = await instance.async_call_tool(
        llm.ToolInput(tool_name="Tool_1", tool_args={"arg1": "value1"})
    )
    assert result.data == {"result": {"Tool_1": {"arg1": "value1"}}}

    result = await instance.async_call_tool(
        llm.ToolInput(tool_name="Tool_2", tool_args={"arg2": "value2"})
    )
    assert result.data == {"result": {"Tool_2": {"arg2": "value2"}}}


@pytest.mark.parametrize(
    ("tool_name", "expected_api"),
    [
        ("first__test_tool", "first"),
        ("second__test_tool", "second"),
    ],
)
async def test_merged_api_conflicting_names(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    tool_name: str,
    expected_api: str,
) -> None:
    """Conflicting tool names use API IDs regardless of their display names."""

    class MyTool(llm.Tool):
        name = "test_tool"
        integration = "test"

        def __init__(self, api_id: str) -> None:
            self.api_id = api_id

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, _: llm.LLMContext
        ) -> llm.ToolResult:
            return llm.ToolResult(
                data={"api": self.api_id, "tool": tool_input.tool_name}
            )

    first = MyAPI(hass=hass, id="first", name="Second")
    first.tools = [MyTool("first")]
    second = MyAPI(hass=hass, id="second", name="First")
    second.tools = [MyTool("second")]
    llm.async_register_api(hass, first)
    llm.async_register_api(hass, second)

    instance = await llm.async_get_api(hass, ["first", "second"], llm_context)
    assert [tool.name for tool in instance.tools] == [
        "first__test_tool",
        "second__test_tool",
    ]
    result = await instance.async_call_tool(
        llm.ToolInput(tool_name=tool_name, tool_args={})
    )
    assert result.data == {"api": expected_api, "tool": "test_tool"}


async def test_merged_api_equal_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Equal tools are advertised once without an API prefix."""
    first = MyAPI(hass=hass, id="first", name="Same name")
    first.tools = (
        await llm_component.async_get_tools(hass, llm_context, "first")
    ).tools
    second = MyAPI(hass=hass, id="second", name="Same name")
    second.tools = (
        await llm_component.async_get_tools(hass, llm_context, "second")
    ).tools

    instance = await llm.MergedAPI([first, second]).async_get_api_instance(llm_context)

    assert [tool.name for tool in instance.tools] == ["llm__GetDateTime"]
    result = await instance.async_call_tool(llm.ToolInput("llm__GetDateTime", {}))
    assert "date" in result.data
    assert "time" in result.data


async def test_merged_api_equal_tools_with_conflict(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Prompts reference the shared tool's namespace when another tool conflicts."""
    first = MyAPI(hass=hass, id="first", name="First")
    first.tools = (
        await llm_component.async_get_tools(hass, llm_context, "first")
    ).tools
    first.prompt = "First instructions"
    second = MyAPI(hass=hass, id="second", name="Second")
    second.tools = (
        await llm_component.async_get_tools(hass, llm_context, "second")
    ).tools
    second.prompt = "Second instructions"
    third = MyAPI(hass=hass, id="third", name="Third")
    conflicting_tool = llm.Tool()
    conflicting_tool.name = "llm__GetDateTime"
    conflicting_tool.integration = "test"
    third.tools = [conflicting_tool]
    third.prompt = "Third instructions"

    instance = await llm.MergedAPI([first, second, third]).async_get_api_instance(
        llm_context
    )

    assert [tool.name for tool in instance.tools] == [
        "first__llm__GetDateTime",
        "third__llm__GetDateTime",
    ]
    assert instance.api_prompt == (
        'Follow these instructions for tools from "first" (first__llm__GetDateTime):\n'
        "First instructions\n\n"
        'Follow these instructions for tools from "second" (first__llm__GetDateTime):\n'
        "Second instructions\n\n"
        'Follow these instructions for tools from "third" (third__llm__GetDateTime):\n'
        "Third instructions\n\n"
    )
    result = await instance.async_call_tool(
        llm.ToolInput("first__llm__GetDateTime", {})
    )
    assert "date" in result.data
    assert "time" in result.data


async def test_merged_api_generated_name_collision(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> None:
    """Reject collisions between generated prefixes and existing tool names."""
    first = MyAPI(hass=hass, id="first", name="First")
    first_tool = llm.Tool()
    first_tool.name = "test_tool"
    first_tool.integration = "test"
    first.tools = [first_tool]
    second = MyAPI(hass=hass, id="second", name="Second")
    second_tool = llm.Tool()
    second_tool.name = "test_tool"
    second_tool.integration = "test"
    colliding_tool = llm.Tool()
    colliding_tool.name = "first__test_tool"
    colliding_tool.integration = "test"
    second.tools = [second_tool, colliding_tool]

    with pytest.raises(ValueError, match="Merged tool names must be unique"):
        await llm.MergedAPI([first, second]).async_get_api_instance(llm_context)


@pytest.mark.parametrize("api_ids", [("first", "second"), ("second", "first")])
async def test_merged_api_distinct_names(
    hass: HomeAssistant, llm_context: llm.LLMContext, api_ids: tuple[str, str]
) -> None:
    """Distinct tool names stay unchanged even when one contains an API prefix."""

    class MyTool(llm.Tool):
        integration = "test"

        def __init__(self, name: str) -> None:
            self.name = name

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, _: llm.LLMContext
        ) -> llm.ToolResult:
            return llm.ToolResult(data={"tool": tool_input.tool_name})

    first = MyAPI(hass=hass, id="first", name="First")
    first.tools = [MyTool("test_tool")]
    second = MyAPI(hass=hass, id="second", name="Second")
    second.tools = [MyTool("first__test_tool")]
    llm.async_register_api(hass, first)
    llm.async_register_api(hass, second)

    instance = await llm.async_get_api(hass, list(api_ids), llm_context)
    assert {tool.name for tool in instance.tools} == {
        "test_tool",
        "first__test_tool",
    }
    result = await instance.async_call_tool(llm.ToolInput("test_tool", {}))
    assert result.data == {"tool": "test_tool"}
    result = await instance.async_call_tool(llm.ToolInput("first__test_tool", {}))
    assert result.data == {"tool": "first__test_tool"}


async def test_deprecated_async_render_no_api_prompt(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the deprecated async_render_no_api_prompt helper."""
    assert llm.async_render_no_api_prompt(hass) == ""
    assert (
        "The deprecated function async_render_no_api_prompt was called. It will be "
        "removed in HA Core 2027.2. Use an empty string instead"
    ) in caplog.text


@pytest.mark.parametrize(
    ("pairs", "expected"),
    [
        pytest.param([], {}, id="empty"),
        pytest.param(
            [("hue", "01aa1234"), ("zha", "01bb5678")],
            {"01aa1234": "hue:1234", "01bb5678": "zha:5678"},
            id="unique_suffixes",
        ),
        pytest.param(
            [("hue", "01aa1234"), ("hue", "01bb1234")],
            {"01aa1234": "hue:a1234", "01bb1234": "hue:b1234"},
            id="shared_suffix_expands",
        ),
        pytest.param(
            [("hue", "01aa1234"), ("zha", "01bb1234")],
            {"01aa1234": "hue:1234", "01bb1234": "zha:1234"},
            id="shared_suffix_other_prefix",
        ),
        pytest.param(
            [("hue", "01aa1234"), ("hue", "01aa1234"), ("hue", "01bb5678")],
            {"01aa1234": "hue:1234", "01bb5678": "hue:5678"},
            id="duplicate_id",
        ),
    ],
)
def test_format_short_ids(
    pairs: list[tuple[str, str]], expected: dict[str, str]
) -> None:
    """Test full IDs get the shortest suffix that is unique for their prefix."""
    assert llm.format_short_ids(pairs) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(
            "2026-12-29T10:00:00+01:00",
            datetime(2026, 12, 29, 9, tzinfo=UTC),
            id="offset",
        ),
        # The time zone of the tests is US/Pacific
        pytest.param(
            "2026-12-29T10:00:00",
            datetime(2026, 12, 29, 18, tzinfo=UTC),
            id="local_time",
        ),
    ],
)
async def test_parse_datetime_as_utc(
    hass: HomeAssistant, value: str, expected: datetime
) -> None:
    """Test a tool argument is parsed as a datetime in UTC."""
    result = llm.parse_datetime_as_utc(value)

    assert result == expected
    # Equal aware datetimes can still have different offsets
    assert result.tzinfo is UTC


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("2026-12-29T25:00:00", id="invalid_time"),
        pytest.param("yesterday", id="not_a_datetime"),
    ],
)
async def test_parse_datetime_as_utc_invalid(hass: HomeAssistant, value: str) -> None:
    """Test an invalid tool argument is not parsed."""
    assert llm.parse_datetime_as_utc(value) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("wifi_psk=s3cr3t", "wifi_psk=***", id="psk"),
        pytest.param("pwd: s3cr3t, a: 1", "pwd: ***, a: 1", id="pwd"),
        pytest.param(
            '{"passphrase": "my s3cr3t", "a": 1}',
            '{"passphrase": "***", "a": 1}',
            id="passphrase",
        ),
        pytest.param("private_key='s3cr3t'", "private_key='***'", id="private_key"),
        pytest.param('{"privateKey": "s3"}', '{"privateKey": "***"}', id="camel_case"),
        pytest.param("network-key=0x01", "network-key=***", id="network_key"),
        pytest.param("pin_code=1234", "pin_code=***", id="pin_code"),
        pytest.param(
            '{"network_key": [1, 3, 5], "channel": 11}',
            '{"network_key": ***, "channel": 11}',
            id="list",
        ),
        pytest.param(
            "tokens=['abc', 'def'] loaded", "tokens=*** loaded", id="list_of_strings"
        ),
        pytest.param('{"network_key": [1, 3', '{"network_key": ***', id="cut_off_list"),
        pytest.param('tokens=["abc", "de f', "tokens=***", id="cut_off_list_item"),
        pytest.param("tokens=['abc de", "tokens=***", id="cut_off_first_list_item"),
        pytest.param(
            r'tokens=["abc", "de\"f', "tokens=***", id="cut_off_list_item_with_escape"
        ),
        pytest.param('tokens=["abc\\', "tokens=***", id="cut_off_list_item_in_escape"),
        pytest.param(
            "network_key=[1, 3,], a=1", "network_key=***, a=1", id="trailing_comma"
        ),
        pytest.param(
            """tokens=["a]b", 'c'], a=1""", "tokens=***, a=1", id="bracket_in_list_item"
        ),
        pytest.param(
            "password=[abc]def, a=1", "password=***, a=1", id="bracket_prefix"
        ),
        pytest.param(
            "password=[abc, user=paulus",
            "password=***, user=paulus",
            id="bracket_prefix_not_closed",
        ),
        pytest.param(
            "psk={password: 's3cr3t'}", "psk=*** '***'}", id="secret_key_in_object"
        ),
        pytest.param(
            'tokens=[{"password":"abc]def"}]',
            'tokens=***"password":"***"}]',
            id="secret_key_in_list_of_objects",
        ),
    ],
)
def test_mask_secrets_in_text(text: str, expected: str) -> None:
    """Test the values of keys that name a secret are masked."""
    assert llm.mask_secrets_in_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("ping: 12, mapping: [1, 2]", id="pin"),
        pytest.param("gpio_pin=4", id="gpio_pin"),
        pytest.param("error_code=404", id="code"),
        pytest.param('{"key": "temperature", "keys": [1, 2]}', id="key"),
        pytest.param("passed=3 bypass=on", id="pass"),
    ],
)
def test_mask_secrets_in_text_keeps_other_keys(text: str) -> None:
    """Test the values of keys that only look like a secret are kept."""
    assert llm.mask_secrets_in_text(text) == text


def test_mask_secrets_in_text_long_value() -> None:
    """Test masking a long value that holds many secret keys takes linear time."""
    start = time.monotonic()
    result = llm.mask_secrets_in_text("password=" + "token:" * 40_000)

    # Quadratic masking takes much longer for this value
    assert time.monotonic() - start < 2
    assert result == "password=***"
