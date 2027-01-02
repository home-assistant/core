"""Tests for code mode in conversations."""

from typing import override

import probatio
import pytest

from homeassistant.components.conversation import (
    ConversationInput,
    SystemContent,
    async_get_chat_log,
    trace,
)
from homeassistant.components.llm.code_mode import MAX_DIRECT_TOOLS
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import chat_session, llm
from homeassistant.setup import async_setup_component


class NamedTool(llm.Tool):
    """Tool that returns its name."""

    description = "Test tool"
    parameters = probatio.Schema({})

    def __init__(self, name: str) -> None:
        """Init the class."""
        self.name = name
        self.integration = name.split("__", maxsplit=1)[0]

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Return the name of the tool."""
        return llm.ToolResult(data={"name": self.name})


def _register_api(hass: HomeAssistant, api_id: str, tool_names: list[str]) -> None:
    """Register an API with tools."""
    llm.async_register_api(
        hass,
        llm.StaticAPI(
            hass=hass,
            id=api_id,
            name=api_id,
            api_prompt="",
            tools=[NamedTool(name) for name in tool_names],
        ),
    )


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations that a conversation needs and other APIs."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "conversation", {})
    small = [f"test__tool_{index}" for index in range(MAX_DIRECT_TOOLS)]
    _register_api(hass, "empty", [])
    _register_api(hass, "small", small)
    _register_api(hass, "large", [*small, "test__last_tool"])
    _register_api(hass, "extra", ["test__extra"])
    _register_api(hass, "time", [*small, "test__GetDateTime"])


async def _llm_data(
    hass: HomeAssistant, api_ids: str | list[str], *, code_mode: bool = True
) -> tuple[llm.APIInstance, str]:
    """Return the API instance and the system prompt that an agent gets."""
    user_input = ConversationInput(
        text="Hello",
        context=Context(),
        conversation_id=None,
        agent_id="mock-agent-id",
        device_id=None,
        satellite_id=None,
        language="en",
    )
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, user_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            user_input.as_llm_context("test"), api_ids, code_mode=code_mode
        )
        assert chat_log.llm_api is not None
        system_prompt = chat_log.content[0]
        assert isinstance(system_prompt, SystemContent)
        return chat_log.llm_api, system_prompt.content


@pytest.mark.parametrize(
    "api_ids",
    [
        llm.LLM_API_ASSIST,
        [llm.LLM_API_ASSIST],
        "empty",
        "small",
        ["small", "empty"],
        # The tools of Assist do not count
        [llm.LLM_API_ASSIST, "small"],
    ],
)
async def test_few_tools(hass: HomeAssistant, api_ids: str | list[str]) -> None:
    """Test the agent gets all tools directly when there are few."""
    api_instance, prompt = await _llm_data(hass, api_ids)

    tool_names = [tool.name for tool in api_instance.tools]
    assert "execute" not in tool_names
    assert "`execute` tool" not in prompt
    assert ("llm__GetDateTime" in tool_names) is (llm.LLM_API_ASSIST in api_ids)
    assert ("test__tool_0" in tool_names) is ("small" in api_ids)


@pytest.mark.parametrize("api_ids", ["large", ["small", "extra"]])
async def test_many_tools(hass: HomeAssistant, api_ids: str | list[str]) -> None:
    """Test the agent gets code mode when its APIs have many tools together."""
    api_instance, prompt = await _llm_data(hass, api_ids)

    assert [tool.name for tool in api_instance.tools] == ["search", "execute"]
    assert "`execute` tool" in prompt
    # The model can see which functions exist, also when it has one API
    assert prompt.count("test__tool_0,") == 1


@pytest.mark.parametrize(
    "api_ids", [[llm.LLM_API_ASSIST, "large"], ["large", llm.LLM_API_ASSIST]]
)
async def test_assist_tools_stay_direct(
    hass: HomeAssistant, api_ids: list[str]
) -> None:
    """Test the agent calls the tools of Assist directly in code mode."""
    assist, _ = await _llm_data(hass, llm.LLM_API_ASSIST)
    api_instance, _ = await _llm_data(hass, api_ids)

    assert [tool.name for tool in api_instance.tools] == [
        *(tool.name for tool in assist.tools),
        "search",
        "execute",
    ]
    result = await api_instance.async_call_tool(llm.ToolInput("llm__GetDateTime", {}))
    assert "date" in result.data
    result = await api_instance.async_call_tool(
        llm.ToolInput("search", {"query": "GetDateTime last tool"})
    )
    declarations = "\n".join(result.data["functions"])
    assert "test__last_tool" in declarations
    assert "llm__GetDateTime" not in declarations


async def test_assist_tool_with_shared_name(hass: HomeAssistant) -> None:
    """Test a tool of Assist stays direct when another API uses its name."""
    small = [f"llm__tool_{index}" for index in range(MAX_DIRECT_TOOLS)]
    _register_api(hass, "shared", [*small, "llm__GetDateTime"])

    api_instance, _ = await _llm_data(hass, ["shared", llm.LLM_API_ASSIST])

    tool_names = [tool.name for tool in api_instance.tools]
    assert "assist__llm__GetDateTime" in tool_names
    assert "shared__llm__GetDateTime" not in tool_names
    assert tool_names[-2:] == ["search", "execute"]


async def test_code_mode_disabled(hass: HomeAssistant) -> None:
    """Test an agent can get many tools directly."""
    api_instance, _ = await _llm_data(
        hass, [llm.LLM_API_ASSIST, "large"], code_mode=False
    )

    tool_names = [tool.name for tool in api_instance.tools]
    assert "llm__GetDateTime" in tool_names
    assert "test__last_tool" in tool_names
    assert "execute" not in tool_names


@pytest.mark.parametrize(
    ("api_ids", "expected"),
    [
        (llm.LLM_API_ASSIST, "call the `llm__GetDateTime` tool"),
        ([llm.LLM_API_ASSIST, "large"], "call the `llm__GetDateTime` tool"),
        ([llm.LLM_API_ASSIST, "time"], "call the `llm__GetDateTime` tool"),
        ("time", "call the `test__GetDateTime` function in code"),
        ("large", "Current time is"),
        ("small", "Current time is"),
    ],
)
async def test_date_time_prompt(
    hass: HomeAssistant, api_ids: str | list[str], expected: str
) -> None:
    """Test the prompt says how to get the time, or has the time."""
    _, prompt = await _llm_data(hass, api_ids)

    assert [
        text
        for text in (
            "call the `llm__GetDateTime` tool",
            "call the `test__GetDateTime` function in code",
            "Current time is",
        )
        if text in prompt
    ] == [expected]


async def test_conversation_trace(hass: HomeAssistant) -> None:
    """Test that the trace of a conversation has the tools of code mode."""
    with trace.async_conversation_trace() as conversation_trace:
        await _llm_data(hass, "large")

    (tools,) = [
        event["data"]["tools"]
        for event in conversation_trace.as_dict()["events"]
        if "tools" in event["data"]
    ]
    assert [tool.name for tool in tools] == ["search", "execute"]
