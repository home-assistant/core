"""Code mode: expose the tools of an LLM API as functions for sandboxed code."""

import asyncio
import builtins
from collections.abc import Callable, Coroutine
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from functools import partial
import json
import keyword
import math
import re
from typing import TYPE_CHECKING, Any, Self, override

import probatio
from pydantic_monty import (
    AsyncMonty,
    CollectString,
    MontyClassProxy,
    MontyError,
    ResourceLimits,
)
import slugify as unicode_slug

from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session, config_validation as cv
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    MERGED_API_PROMPT,
    APIInstance,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import (
    JsonObjectType,
    JsonValueType,
    json_loads,
    json_loads_object,
)

from .const import DOMAIN

# With more tools than this, next to the tools of Assist, the model gets code mode.
MAX_DIRECT_TOOLS = 20
# Most tasks need the ID of an entity, a device or an area first.
ALWAYS_DIRECT_TOOLS = ("search__search",)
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
# For the arguments of one call, counted as if each shared object is written out.
MAX_ARGUMENTS_SIZE = 256 * 1024
# For the results of earlier calls that the code did not return.
MAX_EARLIER_RESULTS_SIZE = 16 * 1024
# Code can raise an error with a message of any size.
MAX_ERROR_SIZE = 4096
# The keys and types of a result that the code did not return.
MAX_SHAPE_SIZE = 600
MAX_SHAPE_KEYS = 15
MAX_SHAPES = 20
SEARCH_LIMIT = 10
EXACT_NAME_SCORE = 1000
# Modules that the code can use without an import.
IMPORTED_MODULES = ("asyncio", "datetime", "json", "math", "re")
# How the sandbox returns the coroutine of a call without `await`.
UNAWAITED_CALL = b'"<coroutine external_future('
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

SEARCH_TOOL = "find_functions"
CODE_TOOL = "run_code"

PROMPT = (
    "# More functions\n"
    "Your tool list has only {direct}. You can do much more: this home has "
    "{count} more functions, for:\n"
    "{topics}\n"
    "When no tool in your tool list does exactly what the user asks:\n"
    f"1. Call `{SEARCH_TOOL}` with words for the task, such as `create label`. It "
    "returns the matching functions.\n"
    f"2. Call `{CODE_TOOL}` with Python code that calls those functions, such as "
    "`await name(param=value)`.\n"
    "The functions are not tools, so only code can call them. Never guess the name "
    "or the parameters of a function.\n"
    "Do the whole task yourself. Do not show code to the user and do not tell the "
    "user to do it.\n"
    "When the request can mean more than one device, entity or area, ask the user "
    "which one before you change anything.\n"
    "Never say that you cannot do something, or that something does not exist, "
    f"before you called `{SEARCH_TOOL}`.\n"
)

GET_DATE_TIME_PROMPT = (
    "Before you use a date or time, call the `{function_name}` function in code "
    f"that you run with the `{CODE_TOOL}` tool to get the current one.\n"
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

    Code mode replaces the tools with a tool that finds functions and a tool that
    runs code. The tools of Assist stay, because a search would slow down common
    commands.

    The sandboxes that run the code stop when the chat session of the
    conversation is cleaned up.
    """
    if api_instance.api.id == LLM_API_ASSIST:
        return api_instance
    direct_names = {
        *api_instance.tool_names_by_api.get(LLM_API_ASSIST, []),
        *ALWAYS_DIRECT_TOOLS,
    }
    direct_tools = [tool for tool in api_instance.tools if tool.name in direct_names]
    code_tools = [tool for tool in api_instance.tools if tool.name not in direct_names]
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

    all_functions: list[ToolFunction] = []
    names = {SEARCH_TOOL, CODE_TOOL}
    for tool in (*code_tools, *direct_tools):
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
        names.add(name)
        all_functions.append(ToolFunction(api_instance, tool, name))
    functions = all_functions[: len(code_tools)]

    search_tool = SearchTool(functions)
    # The code can also search.
    all_functions.append(
        ToolFunction(
            replace(api_instance, tools=[search_tool]), search_tool, SEARCH_TOOL
        )
    )

    # The prompt of a merged API has the names of all tools.
    api_prompt = api_instance.api_prompt
    for api_id, tool_names in api_instance.tool_names_by_api.items():
        if api_id != LLM_API_ASSIST:
            api_prompt = api_prompt.replace(
                MERGED_API_PROMPT.format(
                    api=unicode_slug.slugify(api_id), tools=", ".join(tool_names)
                ),
                "",
            )
    if len(direct_tools) > 1:
        direct = "the everyday commands"
    elif direct_tools:
        direct = "a search for entities, devices and areas"
    else:
        direct = f"`{SEARCH_TOOL}` and `{CODE_TOOL}`"
    prompt = PROMPT.format(
        direct=direct, count=len(functions), topics=_topics(functions)
    )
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
        api_prompt=f"{api_prompt.rstrip()}\n{prompt}",
        llm_context=api_instance.llm_context,
        tools=[
            *direct_tools,
            search_tool,
            CodeTool(api_instance, all_functions),
        ],
        custom_serializer=api_instance.custom_serializer,
    )


def _topics(functions: list[ToolFunction]) -> str:
    """Return a line for each integration that says what its functions do."""
    topics: dict[str, list[str]] = {}
    for function in functions:
        prefix, _, name = function.name.rpartition("__")
        topic = " ".join(_words(prefix))
        # In automation__get_automation_config, the topic already says automation.
        words = [word for word in _words(name) if word not in (topic, f"{topic}s")]
        topics.setdefault(topic or "other", []).append(" ".join(words) or topic)
    return "\n".join(
        f"- {topic}: {', '.join(phrases)}" for topic, phrases in sorted(topics.items())
    )


@dataclass
class FinishedCall:
    """A tool call that the code made.

    It has the whole result only when that is small, because code can make many
    calls.
    """

    name: str
    shape: str
    size: int
    digest: int
    result: JsonObjectType | None


@dataclass
class CodeRun:
    """The tool calls of one run of code."""

    tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    finished: list[FinishedCall] = field(default_factory=list)
    # Calls that the code made, but that the event loop did not start yet.
    unstarted: int = 0
    ended: bool = False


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
        self.name_words = _search_words(name)
        self.other_words = _search_words(f"{self.description} {' '.join(properties)}")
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
        self, run: CodeRun
    ) -> Callable[..., Coroutine[Any, Any, JsonObjectType]]:
        """Return the sandbox function, which records its calls in the run."""

        async def async_call(kwargs: dict[str, Any]) -> JsonObjectType:
            run.unstarted -= 1
            if run.ended:
                raise ToolError("The code ended before this call")
            if _is_larger(kwargs, MAX_ARGUMENTS_SIZE):
                raise ToolError(
                    f"The arguments are larger than {MAX_ARGUMENTS_SIZE // 1024} KB"
                )
            task = asyncio.current_task()
            if TYPE_CHECKING:
                assert task is not None
            run.tasks.add(task)
            try:
                result = await self._api_instance.async_call_tool(
                    ToolInput(tool_name=self._tool_name, tool_args=kwargs)
                )
            except probatio.Invalid as err:
                raise ToolError(
                    f"{type(err).__name__}: {err}\n{self.declaration}"
                ) from err
            except HomeAssistantError as err:
                raise ToolError(f"{type(err).__name__}: {err}") from err
            finally:
                run.tasks.discard(task)
            if result.error:
                # The data can have values that are not JSON, such as a URL object.
                raise ToolError(str(result.data))
            try:
                # A tool can return objects that the sandbox does not know.
                raw = json_bytes(result.data)
            except TypeError as err:
                raise ToolError(
                    f"The call ran, but its result is not JSON: {err}"
                ) from err
            data = json_loads_object(raw)
            run.finished.append(
                FinishedCall(
                    name=self.name,
                    shape=_shape(data)[:MAX_SHAPE_SIZE],
                    size=len(raw),
                    digest=hash(raw),
                    result=data if len(raw) <= MAX_EARLIER_RESULTS_SIZE else None,
                )
            )
            return data

        def call_tool(**kwargs: Any) -> Coroutine[Any, Any, JsonObjectType]:
            run.unstarted += 1
            return async_call(kwargs)

        return call_tool


def _is_larger(value: Any, limit: int) -> bool:
    """Return if a value from the sandbox is larger than the limit when written out.

    Code can put the same list in a list many times. That takes little memory until
    something writes out each one, so this stops when it reaches the limit.
    """
    values = [value]
    while values and limit >= 0:
        value = values.pop()
        if isinstance(value, MontyClassProxy):
            value = value.attributes
        if isinstance(value, (str, bytes)):
            limit -= len(value)
        elif isinstance(value, int):
            limit -= 1 + value.bit_length() // 3
        elif isinstance(value, dict):
            limit -= 1 + len(value)
            values.extend(value.keys())
            values.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            limit -= 1 + len(value)
            values.extend(value)
        else:
            limit -= 1
    return limit < 0


def _shape(value: Any, depth: int = 4) -> str:
    """Return the keys and types of a JSON value, without its data."""
    if isinstance(value, dict):
        if not value or not depth:
            return "{...}" if value else "{}"
        keys = [
            f"{json.dumps(key)}: {_shape(item, depth - 1)}"
            for key, item in list(value.items())[:MAX_SHAPE_KEYS]
        ]
        if len(value) > MAX_SHAPE_KEYS:
            keys.append("...")
        return f"{{{', '.join(keys)}}}"
    if isinstance(value, list):
        if not value:
            return "[] (empty)"
        if not depth:
            return "[...]"
        return f"[{_shape(value[0], depth - 1)}, ...] ({len(value)} items)"
    return "None" if value is None else type(value).__name__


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

    name = SEARCH_TOOL
    title = "Find functions"
    description = (
        "Find more things that you can do in this home. Use this when no other tool "
        "does exactly what the user asks, and before you say that something is not "
        "possible. It does not search for devices or entities. Returns Python "
        f"functions for the `{CODE_TOOL}` tool."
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
        names = set(re.findall(r"\w+", query))
        # A word that few functions have says more than a common word.
        weights = {}
        for word in _search_words(query):
            count = sum(
                word in function.name_words or word in function.other_words
                for function in self._functions
            )
            weights[word] = math.log(
                1 + (len(self._functions) - count + 0.5) / (count + 0.5)
            )
        scored = []
        for function in self._functions:
            # A word in the name says more than a word in the description.
            if score := sum(
                weight
                * (2 * (word in function.name_words) + (word in function.other_words))
                for word, weight in weights.items()
            ):
                # A query that has the name must find the function, also when
                # many functions share the words of the name.
                if function.name in names:
                    score += EXACT_NAME_SCORE
                scored.append((score, function))
        if not scored:
            return ToolResult(
                data={
                    "functions": [],
                    "usage": "No function matches. Search again with other words.",
                }
            )
        scored.sort(key=lambda item: item[0], reverse=True)
        return ToolResult(
            data={
                "functions": [
                    function.declaration for _, function in scored[:SEARCH_LIMIT]
                ],
                "usage": (
                    "These are Python functions, not tools. To call one, use the "
                    f"`{CODE_TOOL}` tool with code such as "
                    f"`await {scored[0][1].name}(...)`. Code that you write in your "
                    "answer does not run. You do not know the keys of a result yet. "
                    "So run one call, read its result, and then write the next call."
                ),
            }
        )


def _words(text: str) -> list[str]:
    """Split text into lower case words, also at camel case and underscores."""
    return [word.lower() for word in re.findall(r"[^\W_]+", _CAMEL_CASE.sub(" ", text))]


def _search_words(text: str) -> set[str]:
    """Return the words of the text, with an English plural as its singular."""
    words = set()
    for word in _words(text):
        if word.endswith("ies"):
            word = f"{word[:-3]}y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.add(word)
    return words


def _without_long_strings(code: str) -> str:
    """Return the code with empty strings in place of strings with many lines."""
    return re.sub(r"(\"{3}|'{3}).*?\1", '""', code, flags=re.DOTALL)


def _last_assigned_name(code: str) -> str | None:
    """Return the variable when the last statement of the code assigns one."""
    # Lines that start a statement, so not the end of one with more lines.
    lines = re.findall(r"^[^\s)\]}#].*", _without_long_strings(code), re.MULTILINE)
    if lines and (match := re.match(r"(\w+) *(?::[^=]+)?= *[^=\s]", lines[-1])):
        return match[1]
    return None


class CodeTool(Tool):
    """Tool that runs code that calls the functions."""

    name = CODE_TOOL
    title = "Run code"
    description = (
        f"Run Python code in a sandbox. The code calls the functions that "
        f"`{SEARCH_TOOL}` returned. Returns the value of the last expression and the "
        "printed output.\n"
        "- Every function is async, takes only keyword arguments and returns a dict: "
        "`await name(param=value)`.\n"
        '- The parameter type `{"key": str, "other"?: int}` is a dict. A key with `?` '
        "is optional. A parameter with `= ...` is optional: leave it out.\n"
        "- `asyncio`, `datetime`, `json`, `math` and `re` are already imported. Other "
        "modules, files and the network are not available.\n"
        "- Use `asyncio.gather` for independent calls. Return only the data that you "
        "need.\n"
        "- The declaration does not tell which keys a result has. Do not guess them. "
        "First run only `await name(param=value)` and read the result. Then write the "
        "code that uses it.\n"
        f"- The code can also call `{SEARCH_TOOL}` and the other tools in your tool "
        "list, in the same way: `await name(param=value)`."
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
        # The code would not wait for such a call and would hide its error.
        names = "|".join(function.name for function in self._functions)
        if match := re.search(
            rf"^({names})\(", _without_long_strings(code), re.MULTILINE
        ):
            return ToolResult(
                data={
                    "error": f"Nothing ran, because the call of `{match[1]}` has no "
                    f"`await`. Write `await {match[1]}(...)`."
                },
                error=True,
            )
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
        run = CodeRun()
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
                        function.name: function.create(run)
                        for function in self._functions
                    },
                    print_callback=output,
                )
                if (
                    result is None
                    and not output.output
                    and (name := _last_assigned_name(code))
                ):
                    result = await session.feed_run(name)
                still_running = bool(run.unstarted or run.tasks)
                run.ended = True
            # The result can contain the same list many times, and JSON writes
            # out each one. That could fill the memory of Home Assistant, so a
            # sandbox writes out the result first.
            async with (
                asyncio.timeout(TIMEOUT),
                pool.checkout(limits=RESULT_LIMITS) as session,
            ):
                await session.feed_run("len(repr(result))", inputs={"result": result})
        except (MontyError, TimeoutError) as err:
            message = str(err)[:MAX_ERROR_SIZE] or "Timeout"
            if match := re.search(r"NameError: name '(\w+)' is not", message):
                message += self._unknown_name_hint(match[1])
            return ToolResult(
                data={
                    "error": message,
                    "output": output.output,
                    **_calls_before_error(run.finished),
                },
                error=True,
            )
        finally:
            # The sandbox does not stop tool calls that run when the code ends.
            run.ended = True
            for task in run.tasks:
                task.cancel()
            await asyncio.gather(*run.tasks, return_exceptions=True)

        try:
            # The code can return values that are not JSON, such as a set.
            raw = json_bytes(result)
            json_result = json_loads(raw)
        except TypeError as err:
            return ToolResult(
                data={
                    "error": f"The result cannot be converted to JSON: {err}",
                    "output": output.output,
                    **_calls_before_error(run.finished),
                },
                error=True,
            )
        if still_running or UNAWAITED_CALL in raw:
            return ToolResult(
                data={
                    "error": "The code did not wait for a call. Use `await` for every "
                    "call. Check what the calls did before you run them again.",
                    "output": output.output,
                    **_calls_before_error(run.finished),
                },
                error=True,
            )

        data: JsonObjectType = {"result": json_result, "output": output.output}
        if json_result is None and not output.output:
            data["note"] = (
                "The code ran, but it returned and printed nothing. End the code with "
                "the value that you need, or print it."
            )
        digest = hash(raw)
        # The code made more calls, but returned only the result of the last one.
        if (
            len(run.finished) > 1
            and not output.output
            and run.finished[-1].digest == digest
        ):
            if results := _small_results(run.finished[:-1]):
                data["results_of_earlier_calls"] = results
                return ToolResult(data=data)
            data["note"] = (
                f"The code called {len(run.finished)} functions, but it returned only the "
                "result of the last one. Print the other results if you need them."
            )
        if shapes := _shapes([call for call in run.finished if call.digest != digest]):
            data["function_results"] = shapes
        return ToolResult(data=data)

    def _unknown_name_hint(self, name: str) -> str:
        """Return what to do when the code uses a name that does not exist."""
        if name == self.name:
            return (
                f"\nThis code already runs in `{self.name}`. Call the function itself."
            )
        hint = (
            f"\nOnly the functions that `{SEARCH_TOOL}` returns exist. Use "
            f"`{SEARCH_TOOL}` to find the function that you need."
        )
        words = set(_words(name))
        scored = [
            (score, function)
            for function in self._functions
            if (score := len(words & set(_words(function.name))))
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        if scored:
            hint += " The closest functions are:\n" + "\n".join(
                function.declaration for _, function in scored[:3]
            )
        return hint


def _small_results(calls: list[FinishedCall]) -> list[JsonValueType] | None:
    """Return the results of the calls, or None when they are too large."""
    if sum(call.size for call in calls) > MAX_EARLIER_RESULTS_SIZE:
        return None
    return [{"function": call.name, "result": call.result} for call in calls]


def _shapes(calls: list[FinishedCall]) -> JsonObjectType:
    """Return the keys and types of the results of the last calls."""
    return {call.name: call.shape for call in calls[-MAX_SHAPES:]}


def _calls_before_error(calls: list[FinishedCall]) -> JsonObjectType:
    """Return the calls that ran before the code failed."""
    if not calls:
        return {}
    if results := _small_results(calls):
        return {
            "calls_before_the_error": results,
            "note": "These calls ran and keep their effect. Use their results. Do "
            "not run them again.",
        }
    return {"function_results": _shapes(calls)}
