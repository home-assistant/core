"""Tests for code mode."""

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, override
from unittest.mock import patch

import probatio
import psutil
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from yarl import URL

from homeassistant.components.llm import code_mode as code_mode_api
from homeassistant.components.llm.llm import GetDateTimeTool
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session, config_validation as cv, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


class GetStateTool(llm.Tool):
    """Tool that returns a fake state."""

    name = "test__get-state"
    title = "Read a light"
    description = "Get the state\nof an entity"
    parameters = probatio.Schema(
        {
            probatio.Required("entity_id", description="The entity"): cv.string,
            probatio.Optional("attributes"): [probatio.In(["brightness", "color"])],
            probatio.Optional("retries"): probatio.Any(int, None),
        }
    )
    integration = "test"

    def __init__(self) -> None:
        """Init the class."""
        self.calls: list[str] = []
        self.llm_contexts: list[llm.LLMContext] = []

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Return a fake state."""
        entity_id = tool_input.tool_args["entity_id"]
        if entity_id == "light.broken":
            raise HomeAssistantError("Light is broken")
        if entity_id == "light.failed":
            return llm.ToolResult(
                data={"reason": "No power", "url": URL("http://example.com")},
                error=True,
            )
        if entity_id == "light.slow":
            await asyncio.sleep(10)
        self.calls.append(entity_id)
        self.llm_contexts.append(llm_context)
        state = "on" if entity_id.endswith(("0", "5")) else "off"
        return llm.ToolResult(data={"entity_id": entity_id, "state": state})


class DataTool(llm.Tool):
    """Tool that keeps its arguments and returns fixed data."""

    name = "test__data"
    description = "Save data"
    parameters = probatio.Schema({probatio.Optional("value"): object})
    integration = "test"

    def __init__(self, data: Any = None) -> None:
        """Init the class."""
        self.data = data or {}
        self.calls: list[dict[str, Any]] = []

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Return the data."""
        self.calls.append(tool_input.tool_args)
        return llm.ToolResult(data=self.data)


class TestAPI(llm.API):
    """API with a test tool."""

    __test__ = False

    def __init__(
        self, hass: HomeAssistant, tool: llm.Tool, api_id: str = "test"
    ) -> None:
        """Init the class."""
        super().__init__(hass=hass, id=api_id, name="Test")
        self.tool = tool

    @override
    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Return the instance of the API."""
        return llm.APIInstance(
            api=self,
            api_prompt="Test prompt.",
            llm_context=llm_context,
            tools=[self.tool],
            custom_serializer=llm.selector_serializer,
        )


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="*",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
def state_tool() -> GetStateTool:
    """Return the test tool."""
    return GetStateTool()


@pytest.fixture(autouse=True)
def no_direct_tools() -> Generator[None]:
    """Use code mode for any number of tools."""
    with patch.object(code_mode_api, "MAX_DIRECT_TOOLS", 0):
        yield


@pytest.fixture(autouse=True)
async def setup_integration(hass: HomeAssistant, state_tool: GetStateTool) -> None:
    """Set up Code Mode and the test API."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "llm", {})
    llm.async_register_api(hass, TestAPI(hass, state_tool))
    llm.async_register_api(hass, TestAPI(hass, GetDateTimeTool(), "time"))


@pytest.fixture
def conversation_id(hass: HomeAssistant) -> str:
    """Return the conversation ID of a chat session."""
    with chat_session.async_get_chat_session(hass, context=None) as session:
        return session.conversation_id


@pytest.fixture
async def api_instance(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> llm.APIInstance:
    """Return two APIs with their tools as code."""
    return code_mode_api.async_create_api_instance(
        await llm.async_get_api(hass, ["test", "time"], llm_context),
        conversation_id,
    )


async def _execute(api_instance: llm.APIInstance, code: str) -> llm.ToolResult:
    """Run code with the code tool."""
    return await api_instance.async_call_tool(llm.ToolInput("run_code", {"code": code}))


async def _search(api_instance: llm.APIInstance, query: str) -> list[str]:
    """Return the declarations that the search tool finds."""
    result = await api_instance.async_call_tool(
        llm.ToolInput("find_functions", {"query": query})
    )
    functions: list[str] = result.data["functions"]
    return functions


async def test_api_instance(api_instance: llm.APIInstance) -> None:
    """Test the API has two tools and a prompt without the functions."""
    assert [tool.name for tool in api_instance.tools] == ["find_functions", "run_code"]
    assert api_instance.api.id == "test|time"
    assert "Test prompt." in api_instance.api_prompt
    assert "`find_functions`" in api_instance.api_prompt
    assert "async def" not in api_instance.api_prompt


async def test_search(api_instance: llm.APIInstance) -> None:
    """Test search returns the declarations of the functions that match."""
    assert (await _search(api_instance, "state of an entity"))[0] == (
        """async def test__get_state(
    *,
    entity_id: str,  # The entity
    attributes: list[Literal['brightness', 'color']] = ...,
    retries: int | None = ...,
) -> dict:
    \"\"\"Read a light. Get the state of an entity\"\"\""""
    )
    # The title of a tool is part of the search.
    assert (await _search(api_instance, "read light"))[0].startswith(
        "async def test__get_state("
    )
    assert (await _search(api_instance, "GetDateTime"))[0] == (
        "async def llm__GetDateTime() -> dict:\n"
        '    """Get date and time. Provides the current date and time."""'
    )
    assert await _search(api_instance, "vacuum") == []


@pytest.mark.parametrize(
    ("title", "query"),
    [
        ("Включить свет", "включить свет"),
        ("Küche aufräumen", "küche"),
        ("打开灯", "打开灯"),
    ],
)
async def test_search_other_languages(
    hass: HomeAssistant,
    llm_context: llm.LLMContext,
    conversation_id: str,
    title: str,
    query: str,
) -> None:
    """Test search finds a tool by a title that is not in English."""

    class TitledTool(llm.Tool):
        """Tool with a title, like a script that a user named."""

        name = "script__s1"
        integration = "test"

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            """Return nothing."""
            return llm.ToolResult(data={})

    tool = TitledTool()
    tool.title = title
    api_instance = code_mode_api.async_create_api_instance(
        llm.APIInstance(
            api=TestAPI(hass, tool),
            api_prompt="",
            llm_context=llm_context,
            tools=[tool],
        ),
        conversation_id,
    )

    assert await _search(api_instance, query) == [
        f'async def script__s1() -> dict:\n    """{title}"""'
    ]
    assert await _search(api_instance, "vacuum") == []


async def test_search_ranks_rare_words(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test a word that few functions have counts more than common words."""

    class DescribedTool(DataTool):
        """Tool with a name and a description."""

        def __init__(self, name: str, description: str) -> None:
            """Init the class."""
            super().__init__()
            self.name = name
            self.description = description

    names = ("area", "floor", "helper", "person", "scene", "script", "tag", "zone")
    tools: list[llm.Tool] = [
        *(
            DescribedTool(f"{name}__create_new_{name}", f"Create a new {name}")
            for name in names
        ),
        DescribedTool("registry__add", "Add labels and categories"),
    ]
    api_instance = code_mode_api.async_create_api_instance(
        llm.APIInstance(
            api=TestAPI(hass, tools[0]),
            api_prompt="",
            llm_context=llm_context,
            tools=tools,
        ),
        conversation_id,
    )

    for query in ("create label", "create category"):
        assert (await _search(api_instance, query))[0].startswith(
            "async def registry__add("
        )
    assert "- person: create new\n- registry: add\n" in api_instance.api_prompt


async def test_search_usage(api_instance: llm.APIInstance) -> None:
    """Test the search result says how to call the best function."""
    result = await api_instance.async_call_tool(
        llm.ToolInput("find_functions", {"query": "state"})
    )
    assert "`await test__get_state(...)`" in result.data["usage"]

    result = await api_instance.async_call_tool(
        llm.ToolInput("find_functions", {"query": "vacuum"})
    )
    assert result.data == {
        "functions": [],
        "usage": "No function matches. Search again with other words.",
    }


async def test_search_finds_exact_name(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test a query with the name of a function finds it among similar names."""

    class NamedTool(llm.Tool):
        """Tool with a name."""

        integration = "test"

        def __init__(self, name: str) -> None:
            """Init the class."""
            self.name = name

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            """Return nothing."""
            return llm.ToolResult(data={})

    tools: list[llm.Tool] = [
        *(NamedTool(f"test__get_state_{index}") for index in range(20)),
        # Names with the same words as the name in the query.
        *(NamedTool(f"test{'_' * count}state_get") for count in range(3, 15)),
        NamedTool("test__get_state"),
    ]
    api_instance = code_mode_api.async_create_api_instance(
        llm.APIInstance(
            api=TestAPI(hass, tools[0]),
            api_prompt="",
            llm_context=llm_context,
            tools=tools,
        ),
        conversation_id,
    )

    functions = await _search(api_instance, "call test__get_state now")

    assert len(functions) == code_mode_api.SEARCH_LIMIT
    assert functions[0].startswith("async def test__get_state() -> dict:")


async def test_non_identifier_parameters(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test a tool can receive keys that Python cannot use as keyword arguments."""

    class EchoTool(llm.Tool):
        """Return the arguments."""

        name = "echo_args"
        description = "Return the arguments"
        integration = "test"
        parameters = probatio.Schema(
            {probatio.Required("from"): str, probatio.Optional("entity-id"): str}
        )

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            return llm.ToolResult(data=tool_input.tool_args)

    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(hass, EchoTool()).async_get_api_instance(llm_context),
        conversation_id,
    )

    (declaration,) = await _search(api_instance, "echo_args")
    assert declaration.startswith("async def echo_args(**kwargs) -> dict:")
    assert '# "from": str,' in declaration
    assert '# "entity-id": str = ...,' in declaration
    result = await _execute(
        api_instance, 'await echo_args(**{"from": "office", "entity-id": "light.desk"})'
    )
    assert result.data["result"] == {"from": "office", "entity-id": "light.desk"}


async def test_date_time_prompt_function_name(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test the prompt has the name that the code must use for the time tool."""

    class RemoteDateTimeTool(GetDateTimeTool):
        """Time tool with a name that is not a Python name."""

        name = "remote-api__GetDateTime"

    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(hass, RemoteDateTimeTool()).async_get_api_instance(llm_context),
        conversation_id,
    )

    assert "call the `remote_api__GetDateTime` function" in api_instance.api_prompt
    result = await _execute(api_instance, "await remote_api__GetDateTime()")
    assert not result.error


async def test_nested_parameters(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test the declaration shows the keys of dict parameters."""

    class MemoryTool(llm.Tool):
        """Tool with nested parameters."""

        name = "save_memory"
        description = "Save a memory"
        integration = "test"
        parameters = probatio.Schema(
            {
                probatio.Required("context"): {
                    probatio.Required("fact"): str,
                    probatio.Optional("tags"): [str],
                    probatio.Optional("source"): {
                        probatio.Required("url"): str,
                        probatio.Optional("meta"): {
                            probatio.Optional("deep"): {
                                probatio.Optional("deeper"): str
                            }
                        },
                    },
                },
                probatio.Optional("items"): [{probatio.Required("id"): int}],
            }
        )

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            """Return the fact."""
            return llm.ToolResult(data={"saved": tool_input.tool_args["context"]})

    api_instance = code_mode_api.async_create_api_instance(
        llm.APIInstance(
            api=TestAPI(hass, MemoryTool()),
            api_prompt="",
            llm_context=llm_context,
            tools=[MemoryTool()],
        ),
        conversation_id,
    )

    assert (await _search(api_instance, "memory"))[0].startswith(
        """async def save_memory(
    *,
    context: {"fact": str, "tags"?: list[str], "source"?: {"url": str, "meta"?: {"deep"?: {"deeper"?: str}}}},
    items: list[{"id": int}] = ...,
) -> dict:"""
    )

    result = await _execute(
        api_instance, 'await save_memory(context={"fact": "Likes tea"})'
    )
    assert result.data["result"] == {"saved": {"fact": "Likes tea"}}


@pytest.mark.parametrize(
    ("schema", "python_type"),
    [
        (
            {
                "type": "array",
                "prefixItems": [{"type": "integer"}, {"type": "string"}],
                "items": False,
            },
            "tuple[int, str]",
        ),
        (
            {"type": "array", "prefixItems": [{"type": "integer"}]},
            "tuple[int, ...]",
        ),
        ({"type": "array", "items": True}, "list[Any]"),
    ],
)
def test_array_types(schema: dict[str, Any], python_type: str) -> None:
    """Test the types of arrays with fixed items or items of any type."""
    assert code_mode_api._python_type(schema) == python_type


async def test_fixed_length_parameter(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test a tool can have a parameter with a fixed number of items."""

    class ColorTool(llm.Tool):
        """Tool with a color parameter."""

        name = "set_color"
        description = "Set a color"
        integration = "test"
        parameters = probatio.Schema(
            {probatio.Required("rgb"): probatio.ExactSequence([int, int, int])}
        )

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            """Return the color."""
            return llm.ToolResult(data=self.parameters(tool_input.tool_args))

    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(hass, ColorTool()).async_get_api_instance(llm_context),
        conversation_id,
    )

    assert "rgb: tuple[int, int, int]," in (await _search(api_instance, "color"))[0]
    for color in ("(1, 2, 3)", "[1, 2, 3]"):
        result = await _execute(api_instance, f"await set_color(rgb={color})")
        assert result.data["result"] == {"rgb": [1, 2, 3]}


async def test_execute_calls_tools(
    api_instance: llm.APIInstance, state_tool: GetStateTool
) -> None:
    """Test the code calls tools from every wrapped API in parallel."""
    result = await _execute(
        api_instance,
        """
import asyncio
ids = [f"light.room_{i}" for i in range(10)]
states = await asyncio.gather(*[test__get_state(entity_id=i) for i in ids])
now = await llm__GetDateTime()
print("checked", len(states))
{"on": [s["entity_id"] for s in states if s["state"] == "on"], "has_date": "date" in now}
""",
    )

    assert result.error is False
    assert result.data == {
        "result": {"on": ["light.room_0", "light.room_5"], "has_date": True},
        "output": "checked 10\n",
        # The code did not return these results as they are.
        "function_results": {
            "test__get_state": '{"entity_id": str, "state": str}',
            "llm__GetDateTime": (
                '{"datetime": str, "date": str, "time": str, "timezone": str, '
                '"weekday": str}'
            ),
        },
    }
    assert len(state_tool.calls) == 10


async def test_modules_without_import(api_instance: llm.APIInstance) -> None:
    """Test the code can use the listed modules without an import."""
    result = await _execute(
        api_instance,
        """
states = await asyncio.gather(
    test__get_state(entity_id="light.room_0"), test__get_state(entity_id="light.room_1")
)
[
    [state["state"] for state in states],
    json.dumps({"a": 1}),
    math.floor(2.5),
    str(datetime.date(2026, 1, 2)),
    re.sub("a", "b", "aa"),
]
""",
    )

    assert result.data["result"] == [["on", "off"], '{"a": 1}', 2, "2026-01-02", "bb"]


@pytest.mark.parametrize(
    ("entity_id", "message"),
    [
        ("light.broken", "HomeAssistantError: Light is broken"),
        # A tool result with the error flag.
        ("light.failed", "{'reason': 'No power', 'url': URL('http://example.com')}"),
    ],
)
async def test_tool_error_raises_in_code(
    api_instance: llm.APIInstance, entity_id: str, message: str
) -> None:
    """Test a failing tool raises an exception that the code can catch."""
    result = await _execute(
        api_instance,
        f"""
try:
    await test__get_state(entity_id="{entity_id}")
except Exception as err:
    caught = [type(err).__name__, str(err)]
caught
""",
    )
    assert result.data["result"] == ["Exception", message]

    result = await _execute(
        api_instance, f'await test__get_state(entity_id="{entity_id}")'
    )
    assert result.error is True
    assert result.data["error"] == f"Exception: {message}"


async def test_invalid_arguments_in_code(api_instance: llm.APIInstance) -> None:
    """Test the error of a call with wrong arguments has the declaration."""
    result = await _execute(api_instance, 'await find_functions(text="state")')

    assert result.error is True
    assert "Invalid: " in result.data["error"]
    assert "async def find_functions(" in result.data["error"]


@pytest.mark.parametrize(
    ("code", "hint"),
    [
        ("await get_state(entity_id='light.a')", "async def test__get_state("),
        ("await vacuum_house()", "Use `find_functions` to find the function"),
        ("await run_code(code='1')", "This code already runs in `run_code`"),
    ],
)
async def test_unknown_function(
    api_instance: llm.APIInstance, code: str, hint: str
) -> None:
    """Test the error of an unknown name says how to find the function."""
    result = await _execute(api_instance, code)

    assert result.error is True
    assert "NameError" in result.data["error"]
    assert hint in result.data["error"]


async def test_call_without_await(
    api_instance: llm.APIInstance, state_tool: GetStateTool
) -> None:
    """Test the code does not run when it does not wait for a call."""
    result = await _execute(
        api_instance,
        """
await test__get_state(entity_id="light.room_0")
test__get_state(entity_id="light.room_1")
""",
    )

    assert result.error is True
    assert "Nothing ran" in result.data["error"]
    assert "Write `await test__get_state(...)`" in result.data["error"]
    assert state_tool.calls == []


@pytest.mark.parametrize(
    "code",
    [
        # Returns the coroutine.
        'state = test__get_state(entity_id="light.room_1")\nstate',
        # The call still runs when the code ends.
        'state = test__get_state(entity_id="light.slow")\n1',
    ],
)
async def test_code_does_not_wait(api_instance: llm.APIInstance, code: str) -> None:
    """Test an error when the code ends and did not wait for a call."""
    result = await _execute(api_instance, code)

    assert result.error is True
    assert "did not wait for a call" in result.data["error"]


async def test_call_starts_after_the_code_ended(
    api_instance: llm.APIInstance, state_tool: GetStateTool
) -> None:
    """Test a tool does not run when the event loop starts its call too late."""
    run = code_mode_api.CodeRun()
    function = code_mode_api.ToolFunction(
        llm.APIInstance(
            api=api_instance.api,
            api_prompt="",
            llm_context=api_instance.llm_context,
            tools=[state_tool],
        ),
        state_tool,
        "test__get_state",
    )

    call = function.create(run)(entity_id="light.room_1")
    assert run.unstarted == 1
    run.ended = True

    with pytest.raises(code_mode_api.ToolError, match="The code ended"):
        await call
    assert state_tool.calls == []


@pytest.mark.parametrize(
    "code",
    [
        'state = await test__get_state(entity_id="light.room_0")',
        """
state = await test__get_state(
    entity_id="light.room_0",
)
""",
        """
state: dict = await test__get_state(entity_id="light.room_0")
# Done
""",
    ],
)
async def test_last_assignment_is_returned(
    api_instance: llm.APIInstance, code: str
) -> None:
    """Test code that ends with an assignment returns the value."""
    result = await _execute(api_instance, code)

    assert result.data == {
        "result": {"entity_id": "light.room_0", "state": "on"},
        "output": "",
    }


@pytest.mark.parametrize("code", ["if True:\n    x = 1", "x = None"])
async def test_nothing_returned(api_instance: llm.APIInstance, code: str) -> None:
    """Test the model hears that its code returned nothing."""
    result = await _execute(api_instance, code)

    assert result.error is False
    assert result.data["result"] is None
    assert "returned and printed nothing" in result.data["note"]


TWO_CALLS = """
await test__get_state(entity_id="light.room_0")
await test__get_state(entity_id="light.room_1")
"""


async def test_results_of_earlier_calls(api_instance: llm.APIInstance) -> None:
    """Test the model gets all results when the code returns only the last one."""
    result = await _execute(api_instance, TWO_CALLS)

    assert result.data == {
        "result": {"entity_id": "light.room_1", "state": "off"},
        "output": "",
        "results_of_earlier_calls": [
            {
                "function": "test__get_state",
                "result": {"entity_id": "light.room_0", "state": "on"},
            }
        ],
    }


async def test_large_results_of_earlier_calls(api_instance: llm.APIInstance) -> None:
    """Test the model gets the keys of earlier results that are large."""
    with patch.object(code_mode_api, "MAX_EARLIER_RESULTS_SIZE", 10):
        result = await _execute(api_instance, TWO_CALLS)

    assert "results_of_earlier_calls" not in result.data
    assert "only the result of the last one" in result.data["note"]
    assert result.data["function_results"] == {
        "test__get_state": '{"entity_id": str, "state": str}'
    }


async def test_calls_before_the_error(api_instance: llm.APIInstance) -> None:
    """Test the model gets the results of the calls before the code failed."""
    code = (
        'state = await test__get_state(entity_id="light.room_0")\nstate["brightness"]'
    )
    result = await _execute(api_instance, code)

    assert result.error is True
    assert "KeyError" in result.data["error"]
    assert result.data["calls_before_the_error"] == [
        {
            "function": "test__get_state",
            "result": {"entity_id": "light.room_0", "state": "on"},
        }
    ]
    assert "Do not run them again" in result.data["note"]

    with patch.object(code_mode_api, "MAX_EARLIER_RESULTS_SIZE", 10):
        result = await _execute(api_instance, code)

    assert result.error is True
    assert "calls_before_the_error" not in result.data
    assert result.data["function_results"] == {
        "test__get_state": '{"entity_id": str, "state": str}'
    }


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("b'abc'", "The result cannot be converted to JSON"),
        (
            'state = test__get_state(entity_id="light.slow")\n1',
            "The code did not wait for a call",
        ),
        (
            'while True:\n    await test__get_state(entity_id="light.room_1")',
            "suspension limit 3 exceeded",
        ),
    ],
)
async def test_finished_calls_stay_known(
    api_instance: llm.APIInstance, code: str, error: str
) -> None:
    """Test the model hears about the calls that ran when the code is wrong."""
    with patch.dict(code_mode_api.LIMITS, {"max_suspensions": 3}):
        result = await _execute(
            api_instance, f'await test__get_state(entity_id="light.room_0")\n{code}'
        )

    assert result.error is True
    assert error in result.data["error"]
    assert result.data["calls_before_the_error"][0] == {
        "function": "test__get_state",
        "result": {"entity_id": "light.room_0", "state": "on"},
    }


@pytest.mark.parametrize("quotes", ['"""', "'''"])
async def test_function_name_in_string(
    api_instance: llm.APIInstance, quotes: str
) -> None:
    """Test a string with many lines does not count as code."""
    result = await _execute(
        api_instance,
        f"""
await test__get_state(entity_id={quotes}light
test__get_state(entity_id=1)
text = 1
  {quotes})
None
""",
    )

    assert result.error is False
    assert result.data["result"] is None


@pytest.mark.parametrize(
    ("value", "shape"),
    [
        ({"a": [1, 2], "b": None}, '{"a": [int, ...] (2 items), "b": None}'),
        ({"a": [], "b": {}}, '{"a": [] (empty), "b": {}}'),
        ({"a": {"b": {"c": {"d": {"e": 1}}}}}, '{"a": {"b": {"c": {"d": {...}}}}}'),
        ({"a": {"b": {"c": [[1]]}}}, '{"a": {"b": {"c": [[...], ...] (1 items)}}}'),
        (
            {str(index): index for index in range(20)},
            f"{{{', '.join(f'"{index}": int' for index in range(15))}, ...}}",
        ),
    ],
)
def test_shape(value: dict[str, Any], shape: str) -> None:
    """Test the description of a result without its data."""
    assert code_mode_api._shape(value) == shape


async def test_code_calls_direct_tools(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test the code can call the direct tools and search for functions."""
    api_instance = code_mode_api.async_create_api_instance(
        await llm.async_get_api(hass, [llm.LLM_API_ASSIST, "test"], llm_context),
        conversation_id,
    )
    direct_names = [tool.name for tool in api_instance.tools]
    assert "llm__GetDateTime" in direct_names

    result = await _execute(
        api_instance,
        """
now = await llm__GetDateTime()
found = await find_functions(query="date time state")
["date" in now, found["functions"]]
""",
    )

    has_date, functions = result.data["result"]
    assert has_date is True
    # A search finds only the functions that are not direct tools.
    assert [function.split("(")[0] for function in functions] == [
        "async def test__get_state"
    ]


@pytest.mark.parametrize(
    "code",
    [
        "x = 'a' * 300_000",
        "x = [1] * 300_000",
        "x = 2 ** 1_000_000",
        # Small in memory, but huge when something writes it out.
        "x = [1] * 10\nfor _ in range(20):\n    x = [x] * 10",
        "x = {'a': 'b' * 1000}\nfor _ in range(20):\n    x = {'a': x, 'b': (x, x)}",
        "class Box:\n    def __init__(self, x):\n        self.x = x\nx = Box('a' * 300_000)",
    ],
)
async def test_arguments_are_too_large(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str, code: str
) -> None:
    """Test a tool does not run when its arguments are too large."""
    tool = DataTool()
    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(hass, tool).async_get_api_instance(llm_context), conversation_id
    )

    result = await _execute(api_instance, f"{code}\nawait test__data(value=x)")

    assert result.error is True
    assert result.data["error"] == "Exception: The arguments are larger than 256 KB"
    assert tool.calls == []


async def test_large_arguments(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test a tool gets arguments that are below the limit."""
    tool = DataTool()
    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(hass, tool).async_get_api_instance(llm_context), conversation_id
    )

    result = await _execute(
        api_instance, "await test__data(value={'a': ['b' * 200_000, 1, None]})"
    )

    assert result.error is False
    assert tool.calls == [{"value": {"a": ["b" * 200_000, 1, None]}}]


async def test_tool_returns_objects(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test the code gets the result of a tool as JSON data."""
    now = dt_util.utcnow()
    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(
            hass, DataTool({"time": now, "ids": {1}, "sun": State("sun.sun", "up")})
        ).async_get_api_instance(llm_context),
        conversation_id,
    )

    result = await _execute(
        api_instance, 'r = await test__data()\n[r["time"], r["ids"], r["sun"]["state"]]'
    )

    assert result.data["result"] == [now.isoformat(), [1], "up"]


async def test_tool_result_is_not_json(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test the code gets an error when JSON cannot represent a tool result."""
    api_instance = code_mode_api.async_create_api_instance(
        await TestAPI(hass, DataTool({"value": object()})).async_get_api_instance(
            llm_context
        ),
        conversation_id,
    )

    result = await _execute(api_instance, "await test__data()")

    assert result.error is True
    assert "The call ran, but its result is not JSON" in result.data["error"]


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("open('/etc/passwd').read()", "PermissionError"),
        ("import socket", "ModuleNotFoundError"),
        ("().__class__", "AttributeError"),
        ("x = 'a' * 10**10", "MemoryError"),
        ("1 +", "Expected an expression"),
    ],
)
async def test_sandbox(api_instance: llm.APIInstance, code: str, error: str) -> None:
    """Test the sandbox blocks access and reports errors."""
    result = await _execute(api_instance, code)

    assert result.error is True
    assert error in result.data["error"]


async def test_error_size_limit(api_instance: llm.APIInstance) -> None:
    """Test a large error message of the code is cut."""
    result = await _execute(api_instance, "raise ValueError('a' * 1000000)")

    assert result.error is True
    assert result.data["error"].startswith("ValueError: aaa")
    assert len(result.data["error"]) == code_mode_api.MAX_ERROR_SIZE


async def test_cpu_limit(api_instance: llm.APIInstance) -> None:
    """Test a busy loop is stopped."""
    with patch.dict(code_mode_api.LIMITS, {"max_feed_duration_secs": 0.1}):
        result = await _execute(api_instance, "while True: pass")

    assert result.error is True
    assert "TimeoutError" in result.data["error"]


async def test_wall_clock_limit(api_instance: llm.APIInstance) -> None:
    """Test a slow tool call is stopped."""
    with patch.object(code_mode_api, "TIMEOUT", 0.1):
        result = await _execute(
            api_instance, 'await test__get_state(entity_id="light.slow")'
        )

    assert result.error is True
    assert result.data == {"error": "Timeout", "output": ""}


async def test_sandbox_cannot_start(api_instance: llm.APIInstance) -> None:
    """Test an error is returned when the sandbox process cannot start."""
    with patch.object(code_mode_api, "AsyncMonty", autospec=True) as mock_pool:
        mock_pool.return_value.__aenter__.side_effect = OSError("No binary")
        result = await _execute(api_instance, "1")

    assert result.error is True
    assert result.data == {"error": "No binary", "output": ""}


def _sandbox_count() -> int:
    """Return the number of running sandbox processes."""
    count = 0
    for child in psutil.Process().children(recursive=True):
        try:
            # A cancelled worker can remain in the process table until Monty reaps it.
            if child.name() == "monty" and child.status() != psutil.STATUS_ZOMBIE:
                count += 1
        except psutil.NoSuchProcess:
            continue
    return count


async def test_sandbox_lives_with_chat_session(
    hass: HomeAssistant, api_instance: llm.APIInstance
) -> None:
    """Test the sandbox stays between runs and stops with the chat session."""
    assert _sandbox_count() == 0

    for value in (1, 2):
        result = await _execute(api_instance, str(value))
        assert result.data["result"] == value
        # The sandbox stays for the next run of the conversation.
        assert _sandbox_count() == 1

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT + timedelta(seconds=2),
    )
    await hass.async_block_till_done()

    assert _sandbox_count() == 0


async def test_sandbox_limit(
    hass: HomeAssistant, api_instance: llm.APIInstance
) -> None:
    """Test runs wait for a sandbox when the maximum number is in use."""
    sandbox_counts: list[int] = []

    async def run(value: int) -> int:
        result = await _execute(
            api_instance,
            f'await test__get_state(entity_id="light.room_{value}")\n{value}',
        )
        sandbox_counts.append(_sandbox_count())
        return result.data["result"]

    with patch.object(code_mode_api, "MAX_SANDBOXES", 2):
        assert await asyncio.gather(*[run(value) for value in range(6)]) == [
            0,
            1,
            2,
            3,
            4,
            5,
        ]
    assert max(sandbox_counts) == 2

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT + timedelta(seconds=2),
    )
    await hass.async_block_till_done()

    assert _sandbox_count() == 0
    assert hass.data[code_mode_api.DATA_SANDBOXES].conversation_ids == set()


async def test_sandbox_stops_with_home_assistant(
    hass: HomeAssistant, api_instance: llm.APIInstance
) -> None:
    """Test the sandbox stops when Home Assistant stops."""
    await _execute(api_instance, "1")
    assert _sandbox_count() == 1

    await hass.async_stop()

    assert _sandbox_count() == 0


def _end_chat_session(hass: HomeAssistant) -> None:
    """End the chat session of the conversation."""
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT + timedelta(seconds=2),
    )


def _close(hass: HomeAssistant) -> None:
    """Send the event of Home Assistant that stops the sandboxes."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_CLOSE)


@pytest.mark.parametrize("stop", [_end_chat_session, _close])
async def test_sandbox_stops_when_it_was_starting(
    hass: HomeAssistant,
    api_instance: llm.APIInstance,
    stop: Callable[[HomeAssistant], None],
) -> None:
    """Test no sandbox stays when its reason to run ends while the pool starts."""
    async_monty = code_mode_api.AsyncMonty
    starting = asyncio.Event()
    can_start = asyncio.Event()

    @asynccontextmanager
    async def slow_pool(**kwargs: Any) -> AsyncGenerator[Any]:
        starting.set()
        await can_start.wait()
        async with async_monty(**kwargs) as pool:
            yield pool

    with patch.object(code_mode_api, "AsyncMonty", slow_pool):
        task = hass.async_create_task(_execute(api_instance, "1"))
        await starting.wait()
        stop(hass)
        await asyncio.sleep(0)
        can_start.set()
        await task
    await hass.async_block_till_done()

    assert _sandbox_count() == 0
    assert hass.data[code_mode_api.DATA_SANDBOXES].pool is None


async def test_execute_after_chat_session(
    hass: HomeAssistant, api_instance: llm.APIInstance
) -> None:
    """Test no sandbox stays when code runs after the chat session ended."""
    _end_chat_session(hass)
    await hass.async_block_till_done()

    result = await _execute(api_instance, "1")
    await hass.async_block_till_done()

    assert result.data["result"] == 1
    assert _sandbox_count() == 0


async def test_result_is_json(api_instance: llm.APIInstance) -> None:
    """Test the result is converted with the JSON encoder of Home Assistant."""
    result = await _execute(api_instance, "{'items': (1, 2), 'ids': {1}, 5: 'five'}")

    assert result.data["result"] == {"items": [1, 2], "ids": [1], "5": "five"}


@pytest.mark.parametrize("code", ["{(1, 2): None}", "2**100", "type(1)", "b'abc'"])
async def test_result_is_not_json(api_instance: llm.APIInstance, code: str) -> None:
    """Test a result that JSON cannot represent gives an error."""
    result = await _execute(api_instance, f"print('ran')\n{code}")

    assert result.error is True
    assert result.data["error"].startswith("The result cannot be converted to JSON: ")
    assert result.data["output"] == "ran\n"


@pytest.mark.parametrize("item", ["[]", "'x' * 1024"])
async def test_result_is_too_large(api_instance: llm.APIInstance, item: str) -> None:
    """Test a small result that is huge as JSON gives an error."""
    result = await _execute(
        api_instance,
        f"""
print('ran')
result = {item}
for _ in range(60):
    result = [result, result]
result
""",
    )

    assert result.error is True
    assert "MemoryError" in result.data["error"]
    assert result.data["output"] == "ran\n"
    # The next call gets a working sandbox.
    assert (await _execute(api_instance, "1")).data["result"] == 1


async def test_python_names_are_unique(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test tools whose names give the same Python name stay separate."""

    class NameTool(llm.Tool):
        """Tool that returns its name."""

        integration = "test"

        def __init__(self, name: str) -> None:
            """Init the class."""
            self.name = name

        @override
        async def async_call(
            self,
            hass: HomeAssistant,
            tool_input: llm.ToolInput,
            llm_context: llm.LLMContext,
        ) -> llm.ToolResult:
            """Return the name of the tool."""
            return llm.ToolResult(data={"name": self.name})

    api_instance = code_mode_api.async_create_api_instance(
        llm.APIInstance(
            api=TestAPI(hass, NameTool("unused")),
            api_prompt="",
            llm_context=llm_context,
            tools=[
                NameTool("foo-bar"),
                NameTool("foo_bar"),
                NameTool("foo.bar"),
                NameTool("class"),
                NameTool("123status"),
                NameTool("len"),
                NameTool("asyncio"),
                NameTool("run_code"),
            ],
        ),
        conversation_id,
    )

    names = (
        "foo_bar",
        "foo_bar_2",
        "foo_bar_3",
        "tool_class",
        "tool_123status",
        "tool_len",
        "tool_asyncio",
        "run_code_2",
    )
    for name in names:
        assert any(
            declaration.startswith(f"async def {name}() -> dict:")
            for declaration in await _search(api_instance, name)
        )
    result = await _execute(
        api_instance, f"[{', '.join(f'await {name}()' for name in names)}]"
    )
    assert result.data["result"] == [
        {"name": "foo-bar"},
        {"name": "foo_bar"},
        {"name": "foo.bar"},
        {"name": "class"},
        {"name": "123status"},
        {"name": "len"},
        {"name": "asyncio"},
        {"name": "run_code"},
    ]


@pytest.mark.parametrize("tool_args", [{}, {"code": None}, {"code": "1", "extra": 1}])
async def test_invalid_arguments(
    api_instance: llm.APIInstance, tool_args: dict[str, Any]
) -> None:
    """Test invalid arguments raise the error that the chat log handles."""
    with pytest.raises(probatio.Invalid):
        await api_instance.async_call_tool(llm.ToolInput("run_code", tool_args))


async def test_custom_serializer_is_kept(
    hass: HomeAssistant, llm_context: llm.LLMContext, conversation_id: str
) -> None:
    """Test the API instance keeps the serializer for schemas of the provider."""
    merged = await llm.async_get_api(hass, [llm.LLM_API_ASSIST, "test"], llm_context)
    assert merged.custom_serializer is not None

    api_instance = code_mode_api.async_create_api_instance(merged, conversation_id)

    assert api_instance is not merged
    assert api_instance.custom_serializer is merged.custom_serializer


async def test_tools_get_current_context(
    api_instance: llm.APIInstance, state_tool: GetStateTool
) -> None:
    """Test tools get the context of the turn that runs the code."""
    # The chat log replaces the context of a kept API instance for each turn.
    api_instance.llm_context = llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="nl",
        assistant="conversation",
        device_id=None,
    )

    await _execute(api_instance, 'await test__get_state(entity_id="light.room_1")')

    assert state_tool.llm_contexts == [api_instance.llm_context]
