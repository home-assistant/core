"""Code mode: expose the tools of an LLM API as functions for sandboxed code."""

import asyncio
import builtins
from collections.abc import Callable, Coroutine
from contextlib import AsyncExitStack
from functools import partial
import json
import keyword
import re
from typing import TYPE_CHECKING, Any, Self, override

import probatio
from pydantic_monty import AsyncMonty, CollectString, MontyError, ResourceLimits

from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session, config_validation as cv
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    APIInstance,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import JsonObjectType, json_loads

from .const import DOMAIN

# With more tools than this, next to the tools of Assist, the model gets code mode.
MAX_DIRECT_TOOLS = 20
# The sandbox clock stops while a tool call runs, so the wall clock has its own limit.
TIMEOUT = 60
LIMITS = ResourceLimits(
    max_feed_duration_secs=10,
    max_memory=64 * 1024 * 1024,
    max_suspensions=200,
)
# For writing out the result of the code.
RESULT_LIMITS = ResourceLimits(max_feed_duration_secs=10, max_memory=16 * 1024 * 1024)
MAX_OUTPUT_BYTES = 64 * 1024
# Code can raise an error with a message of any size.
MAX_ERROR_SIZE = 4096
SEARCH_LIMIT = 10
EXACT_NAME_SCORE = 1000
# Modules that the code can use without an import.
IMPORTED_MODULES = ("asyncio", "datetime", "json", "math", "re")
# Sandbox processes for all chat sessions. A run waits when all are in use.
MAX_SANDBOXES = 10


class Sandboxes:
    """The pool of sandbox processes and the chat sessions that keep it running."""

    def __init__(self) -> None:
        """Init the class."""
        self.lock = asyncio.Lock()
        self.pool: AsyncMonty | None = None
        self.conversation_ids: set[str] = set()
        self.async_stop: CALLBACK_TYPE | None = None


DATA_SANDBOXES: HassKey[Sandboxes] = HassKey("llm_code_mode_sandboxes")

PROMPT = (
    "Call the tools in your tool list directly. All other tools are Python "
    "functions. You cannot call those directly: write Python code that calls "
    "them and run it with the `execute` tool. The code cannot call the tools in "
    "your tool list.\n"
    "- Find functions with the `search` tool. It returns their declarations. "
    "Do not guess the name or the parameters of a function.\n"
    "- Every function is async and takes keyword arguments: "
    "`result = await name(param=value)`. The result is a dict.\n"
    '- A parameter type like `{"key": str, "other"?: int}` is a dict with '
    "those keys. A key with `?` is optional.\n"
    "- A parameter with `= ...` is optional. Leave it out when you do not need it.\n"
    "- The modules `asyncio`, `datetime`, `json`, `math` and `re` are already "
    "imported. Do not import them.\n"
    "- Run independent calls in parallel with `asyncio.gather`.\n"
    "- `execute` returns the value of the last expression and the printed "
    "output. Return only the data that you need.\n"
    "- The code cannot access files or the network, and most other modules "
    "do not exist.\n"
)

GET_DATE_TIME_PROMPT = (
    "Before you use a date or time, call the `{function_name}` function in code "
    "that you run with the `execute` tool to get the current one.\n"
)

# The places in a name like HassTurnOn or llm__GetDateTime2 where a word starts.
_CAMEL_CASE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)"
)

_JSON_TYPES = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "object": "dict",
    "null": "None",
}


@callback
def async_create_api_instance(
    api_instance: APIInstance, conversation_id: str
) -> APIInstance:
    """Return an API instance that has code mode when there are many tools.

    Code mode replaces the tools with a search tool and an execute tool. The
    tools of Assist stay, because a search would slow down common commands.

    The sandboxes that run the code stop when the chat session of the
    conversation is cleaned up.
    """
    if api_instance.api.id == LLM_API_ASSIST:
        return api_instance
    assist_names = api_instance.tool_names_by_api.get(LLM_API_ASSIST, [])
    direct_tools = [tool for tool in api_instance.tools if tool.name in assist_names]
    code_tools = [tool for tool in api_instance.tools if tool.name not in assist_names]
    if len(code_tools) <= MAX_DIRECT_TOOLS:
        return api_instance

    hass = api_instance.api.hass
    sandboxes = hass.data.setdefault(DATA_SANDBOXES, Sandboxes())
    if conversation_id not in sandboxes.conversation_ids:
        sandboxes.conversation_ids.add(conversation_id)
        with chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session:
            session.async_on_cleanup(
                partial(_async_release_pool, hass, conversation_id)
            )

    functions: list[ToolFunction] = []
    names: dict[str, None] = {}
    for tool in code_tools:
        base = re.sub(r"\W", "_", tool.name)
        # A name of a builtin or of an imported module would hide the function.
        if (
            not base.isidentifier()
            or keyword.iskeyword(base)
            or hasattr(builtins, base)
            or base in IMPORTED_MODULES
        ):
            base = f"tool_{base}"
        # Different tool names can give the same Python name.
        name = base
        suffix = 1
        while name in names:
            suffix += 1
            name = f"{base}_{suffix}"
        names[name] = None
        functions.append(ToolFunction(api_instance, tool, name))

    prompt = PROMPT
    # The prompt of a merged API already has the names of the tools.
    if not api_instance.tool_names_by_api:
        prompt += f"- The functions are: {', '.join(names)}\n"
    if not any(tool.name.endswith("GetDateTime") for tool in direct_tools) and (
        time_function_name := next(
            (
                function.name
                for tool, function in zip(code_tools, functions, strict=True)
                if tool.name.endswith("GetDateTime")
            ),
            None,
        )
    ):
        prompt += GET_DATE_TIME_PROMPT.format(function_name=time_function_name)
    return APIInstance(
        api=api_instance.api,
        api_prompt=f"{api_instance.api_prompt}\n{prompt}",
        llm_context=api_instance.llm_context,
        tools=[
            *direct_tools,
            SearchTool(functions),
            ExecuteTool(api_instance, functions),
        ],
        custom_serializer=api_instance.custom_serializer,
    )


class ToolError(Exception):
    """Error that a failed tool call raises in the code.

    The sandbox does not have the error classes of Home Assistant. The code
    gets an Exception with the message of this error.
    """


class ToolFunction:
    """A tool as a function that code can call."""

    def __init__(self, api_instance: APIInstance, tool: Tool, name: str) -> None:
        """Init the class."""
        self._api_instance = api_instance
        self._tool_name = tool.name
        self.name = name
        # The title can be the only text that says what the tool does, like
        # the name that a user gave a script.
        self.description = ". ".join(
            text for text in (tool.title, tool.description) if text
        )
        schema = probatio.to_openapi(
            tool.parameters,
            custom_serializer=api_instance.custom_serializer,
            openapi_version="3.1.0",
        )
        properties: dict[str, Any] = schema.get("properties", {})
        required = set(schema.get("required", []))
        self.parameters = list(properties)
        docstring = f'    """{" ".join(self.description.split())}"""'
        use_kwargs = any(
            not key.isidentifier() or keyword.iskeyword(key) for key in properties
        )
        lines = []
        for param, prop in sorted(
            properties.items(), key=lambda item: item[0] not in required
        ):
            # Not None, because most optional parameters do not accept None.
            default = "" if param in required else " = ..."
            comment = (
                f"  # {' '.join(description.split())}"
                if (description := prop.get("description"))
                else ""
            )
            if use_kwargs:
                param = f"# {json.dumps(param)}"
            lines.append(f"    {param}: {_python_type(prop)}{default},{comment}")

        if use_kwargs:
            self.declaration = "\n".join(
                [
                    f"async def {self.name}(**kwargs) -> dict:",
                    docstring,
                    f"    # Call with await {self.name}(**kwargs) using these keys:",
                    *lines,
                ]
            )
        else:
            signature = (
                "\n".join([f"async def {self.name}(", "    *,", *lines, ") -> dict:"])
                if properties
                else f"async def {self.name}() -> dict:"
            )
            self.declaration = f"{signature}\n{docstring}"

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        """Return this object, because a conversation trace copies its tools.

        A copy would also copy Home Assistant, which fails.
        """
        return self

    def create(
        self, tasks: set[asyncio.Task[Any]]
    ) -> Callable[..., Coroutine[Any, Any, JsonObjectType]]:
        """Return the sandbox function, which records its running calls in tasks."""

        async def call_tool(**kwargs: Any) -> JsonObjectType:
            task = asyncio.current_task()
            if TYPE_CHECKING:
                assert task is not None
            tasks.add(task)
            try:
                result = await self._api_instance.async_call_tool(
                    ToolInput(tool_name=self._tool_name, tool_args=kwargs)
                )
            except (HomeAssistantError, probatio.Invalid) as err:
                raise ToolError(f"{type(err).__name__}: {err}") from err
            finally:
                tasks.discard(task)
            if result.error:
                # The data can have values that are not JSON, such as a URL object.
                raise ToolError(str(result.data))
            return result.data

        return call_tool


def _python_type(schema: dict[str, Any] | bool) -> str:
    """Return the Python type hint for a JSON schema.

    A dict with known keys is written as `{"key": type, "optional_key"?: type}`.
    """
    if isinstance(schema, bool):
        return "Any"
    if "enum" in schema:
        return f"Literal[{', '.join(repr(value) for value in schema['enum'])}]"
    if variants := schema.get("anyOf") or schema.get("oneOf"):
        return " | ".join(dict.fromkeys(_python_type(variant) for variant in variants))
    json_type = schema.get("type")
    if isinstance(json_type, list):
        return " | ".join(_python_type({**schema, "type": item}) for item in json_type)
    if json_type == "array":
        if prefix_items := schema.get("prefixItems"):
            types = [_python_type(item) for item in prefix_items]
            if schema.get("items") is not False:
                types.append("...")
            return f"tuple[{', '.join(types)}]"
        return f"list[{_python_type(schema.get('items', {}))}]"
    if json_type == "object" and (properties := schema.get("properties")):
        required = set(schema.get("required", []))
        keys = ", ".join(
            f"{json.dumps(key)}{'' if key in required else '?'}: {_python_type(prop)}"
            for key, prop in properties.items()
        )
        return f"{{{keys}}}"
    return _JSON_TYPES.get(str(json_type), "Any")


async def _async_get_pool(hass: HomeAssistant) -> AsyncMonty:
    """Return the pool of sandbox processes, and start it when it does not run."""
    sandboxes = hass.data[DATA_SANDBOXES]
    async with sandboxes.lock:
        if sandboxes.pool is not None:
            return sandboxes.pool
        stack = AsyncExitStack()

        async def _async_stop_on_close(_: Event) -> None:
            # The lock waits for a pool that is still starting.
            async with sandboxes.lock:
                sandboxes.pool = sandboxes.async_stop = None
                await stack.aclose()

        unsub = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_CLOSE, _async_stop_on_close
        )
        try:
            pool = await stack.enter_async_context(
                AsyncMonty(min_processes=0, max_processes=MAX_SANDBOXES)
            )
        except BaseException:
            unsub()
            raise

        @callback
        def _async_stop() -> None:
            unsub()
            hass.async_create_task(stack.aclose(), "code_mode_stop_sandboxes")

        sandboxes.pool = pool
        sandboxes.async_stop = _async_stop
        return pool


@callback
def _async_release_pool(hass: HomeAssistant, conversation_id: str) -> None:
    """Remove a chat session, and stop the sandbox pool after the last one."""
    sandboxes = hass.data[DATA_SANDBOXES]
    sandboxes.conversation_ids.discard(conversation_id)
    _async_stop_unused_pool(sandboxes)


@callback
def _async_stop_unused_pool(sandboxes: Sandboxes) -> None:
    """Stop the sandbox pool when no chat session uses it."""
    if not sandboxes.conversation_ids and sandboxes.async_stop is not None:
        sandboxes.async_stop()
        sandboxes.pool = sandboxes.async_stop = None


class SearchTool(Tool):
    """Tool that finds the functions that code can call."""

    name = "search"
    title = "Search functions"
    description = (
        "Find functions to call from the code of the `execute` tool. "
        "Returns the Python declaration of each function that matches."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "query", description="Function names or words that describe the task"
            ): cv.string
        }
    )
    annotations = ToolAnnotations(read_only=True, open_world=False)
    integration = DOMAIN

    def __init__(self, functions: list[ToolFunction]) -> None:
        """Init the class."""
        self._functions = functions

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        """Return the functions that match the query best."""
        query = self.parameters(tool_input.tool_args)["query"]
        words = set(_words(query))
        names = set(re.findall(r"\w+", query))
        scored = []
        for function in self._functions:
            name_words = set(_words(function.name))
            other_words = set(
                _words(f"{function.description} {' '.join(function.parameters)}")
            )
            # A word in the name says more than a word in the description.
            if score := 3 * len(words & name_words) + len(words & other_words):
                # A query that has the name must find the function, also when
                # many functions share the words of the name.
                if function.name in names:
                    score += EXACT_NAME_SCORE
                scored.append((score, function))
        scored.sort(key=lambda item: item[0], reverse=True)
        return ToolResult(
            data={
                "functions": [
                    function.declaration for _, function in scored[:SEARCH_LIMIT]
                ]
            }
        )


def _words(text: str) -> list[str]:
    """Split text into lower case words, also at camel case and underscores."""
    return [word.lower() for word in re.findall(r"[^\W_]+", _CAMEL_CASE.sub(" ", text))]


class ExecuteTool(Tool):
    """Tool that runs code that calls the functions."""

    name = "execute"
    title = "Execute code"
    description = (
        "Run Python code in a sandbox. The code calls functions from `search`. "
        "Returns the value of the last expression and the printed output."
    )
    parameters = probatio.Schema(
        {probatio.Required("code", description="Python source code"): cv.string}
    )
    integration = DOMAIN

    def __init__(
        self, api_instance: APIInstance, functions: list[ToolFunction]
    ) -> None:
        """Init the class."""
        self._api_instance = api_instance
        self._functions = functions

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        """Return this object, because a conversation trace copies its tools.

        A copy would also copy Home Assistant, which fails.
        """
        return self

    @override
    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        """Run the code in a sandbox."""
        code = self.parameters(tool_input.tool_args)["code"]
        # The chat log keeps this tool between turns, so the tools must get
        # the context of the current turn.
        self._api_instance.llm_context = llm_context
        try:
            return await self._async_run(await _async_get_pool(hass), code)
        # RuntimeError: the pool stopped during the run.
        except (MontyError, OSError, RuntimeError) as err:
            return ToolResult(
                data={"error": str(err)[:MAX_ERROR_SIZE], "output": ""}, error=True
            )
        finally:
            # The chat session can end before this call or while the pool starts.
            _async_stop_unused_pool(hass.data[DATA_SANDBOXES])

    async def _async_run(self, pool: AsyncMonty, code: str) -> ToolResult:
        """Run the code in a sandbox of the pool."""
        tasks: set[asyncio.Task[Any]] = set()
        output = CollectString(MAX_OUTPUT_BYTES)
        try:
            async with (
                asyncio.timeout(TIMEOUT),
                pool.checkout(limits=LIMITS) as session,
            ):
                await session.feed_run(f"import {', '.join(IMPORTED_MODULES)}")
                result = await session.feed_run(
                    code,
                    external_lookup={
                        function.name: function.create(tasks)
                        for function in self._functions
                    },
                    print_callback=output,
                )
            # The result can contain the same list many times, and JSON writes
            # out each one. That could fill the memory of Home Assistant, so a
            # sandbox writes out the result first.
            async with (
                asyncio.timeout(TIMEOUT),
                pool.checkout(limits=RESULT_LIMITS) as session,
            ):
                await session.feed_run("len(repr(result))", inputs={"result": result})
        except (MontyError, TimeoutError) as err:
            return ToolResult(
                data={
                    "error": str(err)[:MAX_ERROR_SIZE] or "Timeout",
                    "output": output.output,
                },
                error=True,
            )
        finally:
            # The sandbox does not stop tool calls that run when the code ends.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            # The code can return values that are not JSON, such as a set.
            json_result = json_loads(json_bytes(result))
        except TypeError as err:
            return ToolResult(
                data={
                    "error": f"The result cannot be converted to JSON: {err}",
                    "output": output.output,
                },
                error=True,
            )
        return ToolResult(data={"result": json_result, "output": output.output})
