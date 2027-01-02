"""Module to coordinate llm tools."""

from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field as dc_field
from datetime import datetime
import re
from typing import TYPE_CHECKING, Any, override

import probatio
import slugify as unicode_slug

from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE, EVENT_SERVICE_REMOVED
from homeassistant.core import (
    Context,
    Event,
    EventServiceEventData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import JsonObjectType
from homeassistant.util.ulid import ulid_now

from . import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    floor_registry as fr,
    frame,
    intent,
    selector,
    service,
)
from .deprecation import deprecated_function
from .singleton import singleton

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

ACTION_PARAMETERS_CACHE: HassKey[
    dict[str, dict[str, tuple[str | None, probatio.Schema]]]
] = HassKey("llm_action_parameters_cache")

APIS_CACHE: HassKey[dict[str, API]] = HassKey("llm_apis")


LLM_API_ASSIST = "assist"
LLM_API_HOME_ASSISTANT = "homeassistant"

TOOL_INTEGRATION_BREAKS_IN_HA_VERSION = "2027.10"

DATE_TIME_PROMPT = (
    'Current time is {{ now().strftime("%H:%M:%S") }}. '
    'Today\'s date is {{ now().strftime("%Y-%m-%d") }}.\n'
)

# Has no date, so that LLM providers can cache the prompt.
GET_DATE_TIME_PROMPT = (
    "Before you use a date or time, call the `{tool_name}` tool to get the current one."
)

MERGED_API_PROMPT = 'Follow these instructions for tools from "{api}" ({tools}):\n'

DEFAULT_INSTRUCTIONS_PROMPT = """You are a voice assistant for Home Assistant.
Answer questions about the world truthfully.
Respond simply and to the point in plain text.
"""


@deprecated_function("an empty string", breaks_in_ha_version="2027.2")
@callback
def async_render_no_api_prompt(hass: HomeAssistant) -> str:
    """Return the prompt to be used when no API is configured.

    No longer used since Home Assistant 2024.7.
    """
    return ""


@singleton(APIS_CACHE)
@callback
def _async_get_apis(hass: HomeAssistant) -> dict[str, API]:
    """Return the registry of LLM APIs.

    APIs are registered by their owning integration; the Assist API is
    registered by the ``llm`` integration during setup.
    """
    return {}


@callback
def async_register_api(hass: HomeAssistant, api: API) -> Callable[[], None]:
    """Register an API to be exposed to LLMs."""
    apis = _async_get_apis(hass)

    if api.id in apis:
        raise HomeAssistantError(f"API {api.id} is already registered")

    apis[api.id] = api

    @callback
    def unregister() -> None:
        """Unregister the API."""
        apis.pop(api.id)

    return unregister


async def async_get_api(
    hass: HomeAssistant, api_id: str | Sequence[str | API], llm_context: LLMContext
) -> APIInstance:
    """Get an API.

    This returns a single APIInstance for one or more API ids, merging into
    a single instance of necessary. The list can also hold API objects that
    are not registered.
    """
    apis = _async_get_apis(hass)

    if isinstance(api_id, str):
        api_id = [api_id]

    llm_apis: list[API] = []
    for key in api_id:
        if isinstance(key, API):
            llm_apis.append(key)
        elif key in apis:
            llm_apis.append(apis[key])
        else:
            raise HomeAssistantError(f"API {key} not found")

    api: API
    if len(llm_apis) == 1:
        api = llm_apis[0]
    else:
        api = MergedAPI(llm_apis)

    return await async_get_authorized_api_instance(api, llm_context)


async def async_get_authorized_api_instance(
    api: API, llm_context: LLMContext
) -> APIInstance:
    """Get an API instance, requiring an admin user if the API requires it."""
    if not await async_is_api_authorized(api, llm_context):
        raise Unauthorized(context=llm_context.context)

    return await api.async_get_api_instance(llm_context)


async def async_is_api_authorized(api: API, llm_context: LLMContext) -> bool:
    """Return if the user of the context is allowed to use the API."""
    return not api.requires_admin or bool(
        llm_context.context
        and llm_context.context.user_id
        and (user := await api.hass.auth.async_get_user(llm_context.context.user_id))
        and user.is_admin
    )


@callback
def async_get_apis(hass: HomeAssistant) -> list[API]:
    """Get all registered LLM APIs.

    This is intended for discovery (e.g. config flows and UI listing).
    To obtain an API instance with permission checks applied, use `async_get_api`.
    """
    return list(_async_get_apis(hass).values())


@dataclass(slots=True)
class LLMContext:
    """Tool input to be processed."""

    platform: str
    """Integration that is handling the LLM request."""

    context: Context | None
    """Context of the LLM request."""

    language: str | None
    """Language of the LLM request."""

    assistant: str
    """Assistant domain that is handling the LLM request."""

    device_id: str | None
    """Device that is making the request."""

    agent_id: str | None = None
    """Conversation agent or AI task entity that is handling the LLM request."""


@dataclass(slots=True)
class ToolInput:
    """Tool input to be processed."""

    tool_name: str
    tool_args: dict[str, Any]
    # Using lambda for default to allow patching in tests
    id: str = dc_field(default_factory=lambda: ulid_now())  # pylint: disable=unnecessary-lambda
    external: bool = False


@dataclass(slots=True)
class ToolResult:
    """Result of a tool call."""

    data: JsonObjectType
    error: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolAnnotations:
    """Properties describing how a tool behaves.

    The defaults describe the least safe case, so a tool that declares nothing
    is taken to write, to be destructive, and to reach outside Home Assistant.
    """

    read_only: bool = False
    destructive: bool = True
    idempotent: bool = False
    open_world: bool = True


class Tool:
    """LLM Tool base class.

    Tools may implement equality to allow merged APIs to deduplicate
    interchangeable instances with the same name.
    """

    name: str
    title: str | None = None
    description: str | None = None
    parameters: probatio.Schema = probatio.Schema({})
    annotations: ToolAnnotations = ToolAnnotations()
    integration: str | None = None

    @abstractmethod
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult | JsonObjectType:
        """Call the tool."""
        raise NotImplementedError

    @override
    def __repr__(self) -> str:
        """Represent a string of a Tool."""
        return f"<{self.__class__.__name__} - {self.name}>"


@dataclass
class APIInstance:
    """Instance of an API to be used by an LLM."""

    api: API
    api_prompt: str
    llm_context: LLMContext
    tools: list[Tool]
    custom_serializer: Callable[[Any], Any] | None = None
    tool_names_by_api: dict[str, list[str]] = dc_field(default_factory=dict)
    """Names of the tools of each API that a merged API contains."""

    def __post_init__(self) -> None:
        """Report a tool that does not record the integration providing it."""
        for tool in self.tools:
            if tool.integration is not None:
                continue
            # A tool class outside an integration, such as a shared helper tool,
            # belongs to whichever integration provides the API.
            domain = _tool_integration_domain(tool) or _integration_domain(
                type(self.api).__module__
            )
            if domain is not None:
                report_untagged_tool(tool, domain)

    async def async_call_tool(self, tool_input: ToolInput) -> ToolResult:
        """Call a LLM tool, validate args and return the response."""
        from homeassistant.components.conversation import (  # noqa: PLC0415
            ConversationTraceEventType,
            async_conversation_trace_append,
        )

        async_conversation_trace_append(
            ConversationTraceEventType.TOOL_CALL,
            {"tool_name": tool_input.tool_name, "tool_args": tool_input.tool_args},
        )

        for tool in self.tools:
            if tool.name == tool_input.tool_name:
                break
        else:
            raise HomeAssistantError(f'Tool "{tool_input.tool_name}" not found')

        result = await tool.async_call(self.api.hass, tool_input, self.llm_context)
        if isinstance(result, ToolResult):
            return result
        frame.report_usage(
            "returns a JSON object from a tool, which is deprecated; return a "
            "ToolResult instead",
            breaks_in_ha_version="2027.11.0",
            core_behavior=frame.ReportBehavior.ERROR,
            core_integration_behavior=frame.ReportBehavior.ERROR,
            custom_integration_behavior=frame.ReportBehavior.LOG,
            # The tool call has returned, so its frame is gone from the stack.
            integration_domain=_tool_integration_domain(tool),
        )
        return ToolResult(data=result)


@callback
def report_untagged_tool(tool: Tool, domain: str) -> None:
    """Report a tool that does not record the integration providing it."""
    wrapped = [tool]
    while isinstance(wrapped[-1], NamespacedTool):
        wrapped.append(wrapped[-1].tool)
    frame.report_usage(
        f"provides the LLM tool {wrapped[-1].name} without an integration",
        breaks_in_ha_version=TOOL_INTEGRATION_BREAKS_IN_HA_VERSION,
        core_behavior=frame.ReportBehavior.ERROR,
        core_integration_behavior=frame.ReportBehavior.ERROR,
        custom_integration_behavior=frame.ReportBehavior.LOG,
        integration_domain=domain,
    )
    # Record the domain on the tool and every wrapper around it, so it carries
    # the integration until the requirement is enforced.
    for entry in wrapped:
        entry.integration = domain


def _tool_integration_domain(tool: Tool) -> str | None:
    """Return the domain of the integration that provides the tool."""
    while isinstance(tool, NamespacedTool):
        tool = tool.tool
    return _integration_domain(type(tool).__module__)


def _integration_domain(module: str) -> str | None:
    """Return the domain of the integration that defines the module."""
    for prefix in ("custom_components.", "homeassistant.components."):
        if module.startswith(prefix):
            return module.removeprefix(prefix).partition(".")[0]
    return None


@dataclass(slots=True, kw_only=True)
class API(ABC):
    """An API to expose to LLMs."""

    hass: HomeAssistant
    id: str
    name: str
    requires_admin: bool = False

    @abstractmethod
    async def async_get_api_instance(self, llm_context: LLMContext) -> APIInstance:
        """Return the instance of the API.

        This is used internally by `async_get_api`. Callers should use `async_get_api`
        rather than calling this directly to ensure permission checks are enforced.
        """
        raise NotImplementedError


@dataclass(slots=True, kw_only=True)
class StaticAPI(API):
    """An API with a prompt and tools that do not depend on the LLM context.

    Tool names have to start with the domain of the integration providing the
    tool, as in "<domain>__<tool_name>".
    """

    api_prompt: str
    tools: list[Tool]

    def __post_init__(self) -> None:
        """Reject tools that are not named after their integration."""
        for tool in self.tools:
            domain = tool.integration or _tool_integration_domain(tool)
            if domain is not None and not tool.name.startswith(f"{domain}__"):
                raise ValueError(
                    f"The name of the LLM tool {tool.name} has to start with "
                    f"'{domain}__'"
                )

    @override
    async def async_get_api_instance(self, llm_context: LLMContext) -> APIInstance:
        """Return the instance of the API."""
        return APIInstance(
            api=self,
            api_prompt=self.api_prompt,
            llm_context=llm_context,
            tools=self.tools,
        )


@callback
def async_get_match_preferences(
    hass: HomeAssistant, llm_context: LLMContext
) -> intent.MatchTargetsPreferences:
    """Return target match preferences for the area of the requesting device."""
    area: ar.AreaEntry | None = None
    floor: fr.FloorEntry | None = None
    if (
        llm_context.device_id
        and (device := dr.async_get(hass).async_get(llm_context.device_id))
        and (device_area_id := dr.async_get_effective_area_id(hass, device))
        and (area := ar.async_get(hass).async_get_area(device_area_id))
        and area.floor_id
    ):
        floor = fr.async_get(hass).async_get_floor(area.floor_id)
    return intent.MatchTargetsPreferences(
        area_id=area.id if area else None,
        floor_id=floor.floor_id if floor else None,
    )


def rank_name_match(
    query: str, names: Iterable[str], aliases: Iterable[str], other: Iterable[str]
) -> int | None:
    """Return the rank of an item for a casefolded query, or None if no match.

    Rank 0 is an exact name match, rank 1 an exact alias match, rank 2 a
    partial name match and rank 3 a partial alias match or a match on another
    field. Each field is only read when it can still improve the rank.
    """
    rank = None
    for name in names:
        folded = name.casefold()
        if folded == query:
            return 0
        if query in folded:
            rank = 2
    for alias in aliases:
        folded = alias.casefold()
        if folded == query:
            return 1
        if rank is None and query in folded:
            rank = 3
    if rank is None and any(query in value.casefold() for value in other):
        rank = 3
    return rank


SHORT_ID_MIN_LENGTH = 4


def format_short_ids(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Return a mapping of full ID to short '<prefix>:<suffix>' ID.

    Short IDs reduce token usage and LLM transcription errors across tool calls.
    The trailing suffix starts at 4 characters and expands if another item with
    the same prefix shares that suffix.
    """
    # A dict, so a full ID listed twice does not keep the suffix growing forever
    groups: defaultdict[tuple[str, str], dict[str, None]] = defaultdict(dict)
    for prefix, full_id in pairs:
        groups[(prefix, full_id[-SHORT_ID_MIN_LENGTH:])][full_id] = None

    result: dict[str, str] = {}
    for (prefix, _), group in groups.items():
        length = SHORT_ID_MIN_LENGTH
        while len(group) > 1 and len({fid[-length:] for fid in group}) < len(group):
            length += 1
        for fid in group:
            result[fid] = f"{prefix}:{fid[-length:]}"
    return result


def format_short_config_entry_ids(entries: Iterable[ConfigEntry]) -> dict[str, str]:
    """Return a mapping of full entry_id to short '<domain>:<suffix>' ID."""
    return format_short_ids((entry.domain, entry.entry_id) for entry in entries)


@callback
def async_resolve_short_config_entry_id(
    hass: HomeAssistant, entry_id: str
) -> ConfigEntry:
    """Resolve a ConfigEntry from a '<domain>:<suffix>' short ID."""
    domain, sep, suffix = entry_id.partition(":")
    if not sep or not domain or len(suffix) < SHORT_ID_MIN_LENGTH:
        raise HomeAssistantError(f"Config entry '{entry_id}' not found.")

    matches = [
        candidate
        for candidate in hass.config_entries.async_entries(domain)
        if candidate.entry_id.endswith(suffix)
    ]
    if len(matches) != 1:
        raise HomeAssistantError(f"Config entry '{entry_id}' not found.")

    return matches[0]


class IntentTool(Tool):
    """LLM Tool representing an Intent."""

    def __init__(
        self,
        name: str,
        intent_handler: intent.IntentHandler,
        *,
        title: str | None = None,
        integration: str | None = None,
        annotations: ToolAnnotations = ToolAnnotations(),
        allow_unknown_arguments: bool = False,
    ) -> None:
        """Init the class."""
        self.name = name
        self.title = title
        self.integration = integration
        self.annotations = annotations
        self.intent_type = intent_handler.intent_type
        self.description = (
            intent_handler.description
            or f"Execute Home Assistant {self.intent_type} intent"
        )
        self.extra_slots = None
        self.allow_unknown_arguments = True
        if not (slot_schema := intent_handler.slot_schema):
            return

        slot_schema = {**slot_schema}
        extra_slots = set()

        for field in ("preferred_area_id", "preferred_floor_id"):
            if field in slot_schema:
                extra_slots.add(field)
                del slot_schema[field]

        self.parameters = probatio.Schema(slot_schema)
        self.allow_unknown_arguments = allow_unknown_arguments
        if extra_slots:
            self.extra_slots = extra_slots

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Handle the intent."""
        slots = {
            key: {"value": val}
            for key, val in tool_input.tool_args.items()
            if not intent.is_blank_slot_value(val)
        }

        # The intent handler ignores a slot it does not know. The caller would
        # then get a result for a call it did not mean.
        if not self.allow_unknown_arguments:
            # Read the names now: a platform can replace the parameters of
            # the tool after it made the tool.
            argument_names: set[str] = set()
            for key in self.parameters.schema:
                if isinstance(key, probatio.Marker):
                    key = key.schema
                if isinstance(key, probatio.Any):
                    argument_names.update(key.validators)
                else:
                    argument_names.add(str(key))
            if unknown := slots.keys() - argument_names:
                raise probatio.Invalid(
                    f"Unknown arguments: {', '.join(sorted(unknown))}."
                    f" Valid arguments: {', '.join(sorted(argument_names))}"
                )

        if self.extra_slots:
            preferences = async_get_match_preferences(hass, llm_context)
            for slot_name, slot_value in (
                ("preferred_area_id", preferences.area_id),
                ("preferred_floor_id", preferences.floor_id),
            ):
                if slot_value and slot_name in self.extra_slots:
                    slots[slot_name] = {"value": slot_value}

        intent_response = await intent.async_handle(
            hass=hass,
            platform=llm_context.platform,
            intent_type=self.intent_type,
            slots=slots,
            text_input=None,
            context=llm_context.context,
            language=llm_context.language,
            assistant=llm_context.assistant,
            device_id=llm_context.device_id,
            conversation_agent_id=llm_context.agent_id,
        )
        return ToolResult(data=IntentResponseDict(intent_response))


class IntentResponseDict(dict):
    """Dictionary to represent an intent response resulting from a tool call."""

    def __init__(self, intent_response: Any) -> None:
        """Initialize the dictionary."""
        if not isinstance(intent_response, intent.IntentResponse):
            super().__init__(intent_response)
            return

        result = intent_response.as_dict()
        del result["language"]
        del result["card"]
        super().__init__(result)
        self.original = intent_response


class NamespacedTool(Tool):
    """A tool that wraps another tool, prepending a namespace.

    This is used to support tools from multiple API. This tool dispatches
    the original tool with the original non-namespaced name.
    """

    def __init__(self, namespace: str, tool: Tool) -> None:
        """Init the class."""
        self.namespace = namespace
        self.name = f"{namespace}__{tool.name}"
        self.title = tool.title
        self.description = tool.description
        self.parameters = tool.parameters
        self.annotations = tool.annotations
        self.integration = tool.integration
        self.tool = tool

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult | JsonObjectType:
        """Handle the intent."""
        return await self.tool.async_call(
            hass,
            ToolInput(
                tool_name=self.tool.name,
                tool_args=tool_input.tool_args,
                id=tool_input.id,
            ),
            llm_context,
        )


class MergedAPI(API):
    """An API that represents a merged view of multiple APIs."""

    def __init__(self, llm_apis: list[API]) -> None:
        """Init the class."""
        if not llm_apis:
            raise ValueError("No APIs provided")
        hass = llm_apis[0].hass
        api_ids = [unicode_slug.slugify(api.id) for api in llm_apis]
        if len(set(api_ids)) != len(api_ids):
            raise ValueError("API IDs must be unique")
        super().__init__(
            hass=hass,
            id="|".join(unicode_slug.slugify(api.id) for api in llm_apis),
            name="Merged LLM API",
            requires_admin=any(api.requires_admin for api in llm_apis),
        )
        self.llm_apis = llm_apis

    @override
    async def async_get_api_instance(self, llm_context: LLMContext) -> APIInstance:
        """Return the instance of the API."""
        # These usually don't do I/O and execute right away
        llm_apis = [
            await llm_api.async_get_api_instance(llm_context)
            for llm_api in self.llm_apis
        ]
        tools_by_name: dict[str, list[tuple[str, Tool]]] = {}
        for api_instance in llm_apis:
            namespace = unicode_slug.slugify(api_instance.api.id)
            for tool in api_instance.tools:
                entries = tools_by_name.setdefault(tool.name, [])
                if all(candidate != tool for _, candidate in entries):
                    entries.append((namespace, tool))

        tools = [
            tool if len(entries) == 1 else NamespacedTool(namespace, tool)
            for entries in tools_by_name.values()
            for namespace, tool in entries
        ]

        if len({tool.name for tool in tools}) != len(tools):
            raise ValueError("Merged tool names must be unique")

        prompt_parts = []
        tool_names_by_api = {}
        for api_instance in llm_apis:
            namespace = unicode_slug.slugify(api_instance.api.id)
            tool_names = []
            for tool in api_instance.tools:
                entries = tools_by_name[tool.name]
                if len(entries) == 1:
                    tool_names.append(tool.name)
                else:
                    tool_namespace = next(
                        ns for ns, candidate in entries if candidate == tool
                    )
                    tool_names.append(f"{tool_namespace}__{tool.name}")
            tool_names_by_api[api_instance.api.id] = tool_names
            prompt_parts.append(
                MERGED_API_PROMPT.format(api=namespace, tools=", ".join(tool_names))
            )
            prompt_parts.append(api_instance.api_prompt)
            prompt_parts.append("\n\n")

        return APIInstance(
            api=self,
            api_prompt="".join(prompt_parts),
            llm_context=llm_context,
            tools=tools,
            custom_serializer=self._custom_serializer(llm_apis),
            tool_names_by_api=tool_names_by_api,
        )

    def _custom_serializer(
        self, llm_apis: list[APIInstance]
    ) -> Callable[[Any], Any] | None:
        serializers = [
            api_instance.custom_serializer
            for api_instance in llm_apis
            if api_instance.custom_serializer is not None
        ]
        if not serializers:
            return None

        def merged(x: Any) -> Any:
            for serializer in serializers:
                if (result := serializer(x)) is not None:
                    return result
            return x

        return merged


# Best effort, as text can hold credentials that an LLM does not need. The
# patterns only start at a word boundary, so they take linear time.
_TEXT_AUTHORIZATION = re.compile(r"(\b(?:bearer|basic)\s+)[\w.~+/-]+=*", re.IGNORECASE)
# A key is a whole word before : or =, possessive so it is never rescanned
_TEXT_KEY = re.compile(r"(?<![\w.-])([\w.-]++)[\"']?\s*+[:=]\s*+")
_TEXT_QUOTED = r"\"(?:[^\"\\]|\\.)*+\"|'(?:[^'\\]|\\.)*+'"
_TEXT_QUOTED_CUT_OFF = r"\"(?:[^\"\\]|\\[\s\S]?+)*+|'(?:[^'\\]|\\[\s\S]?+)*+"
_TEXT_LIST_ITEM = rf"(?:{_TEXT_QUOTED}|[^\s\"',;&?=:\[\]{{}}]++)"
_TEXT_VALUE = re.compile(
    rf"{_TEXT_QUOTED}"
    # A flat list, that can be cut off at the end of the text
    rf"|\[\s*+(?:{_TEXT_LIST_ITEM}(?:\s*+,\s*+{_TEXT_LIST_ITEM})*+\s*+,?+\s*+)?+"
    rf"(?:\][^\s\"',;&}}?=]*+|(?:{_TEXT_QUOTED_CUT_OFF})?+\Z)"
    r"|[\"']?[^\s\"',;&}?=]++"
)
_TEXT_SECRET_KEY = re.compile(
    r"token|passphrase|password|passwd|pwd|psk|secret|pin[_-]?code"
    r"|(?:api|network|private)[_-]?key",
    re.IGNORECASE,
)


def parse_datetime_as_utc(value: str) -> datetime | None:
    """Parse an ISO 8601 datetime from a tool argument and return it in UTC.

    Local time is used when the value has no UTC offset. Returns None when the
    value is not a valid datetime.
    """
    try:
        parsed = dt_util.parse_datetime(value, raise_on_error=True)
    except ValueError:
        return None
    return dt_util.as_utc(parsed)


def mask_secrets_in_text(text: str) -> str:
    """Mask the values of authorization schemes and keys that name a secret."""
    text = _TEXT_AUTHORIZATION.sub(r"\1***", text)
    parts: list[str] = []
    position = 0
    for key in _TEXT_KEY.finditer(text):
        # A key inside a masked value can have a value that comes after it
        if key.end() < position or not _TEXT_SECRET_KEY.search(key[1]):
            continue
        if not (value := _TEXT_VALUE.match(text, key.end())):
            continue
        quote = value[0][0] if value[0][0] in "\"'" else ""
        end_quote = quote if len(value[0]) > 1 and value[0].endswith(quote) else ""
        parts.append(f"{text[position : value.start()]}{quote}***{end_quote}")
        position = value.end()
    parts.append(text[position:])
    return "".join(parts)


def selector_serializer(schema: Any) -> Any:  # noqa: C901
    """Convert selectors into OpenAPI schema."""
    if schema is cv.string or schema is intent.non_empty_string:
        return {"type": "string"}
    if (
        schema is cv.entity_id
        or schema is cv.entity_id_or_uuid
        or schema is cv.strict_entity_id
        or schema is cv.service
    ):
        return {"type": "string"}
    if schema is cv.boolean:
        return {"type": "boolean"}

    if not isinstance(schema, selector.Selector):
        return probatio.UNSUPPORTED

    if isinstance(schema, selector.BackupLocationSelector):
        return {"type": "string", "pattern": "^(?:\\/backup|\\w+)$"}

    if isinstance(schema, selector.BooleanSelector):
        return {"type": "boolean"}

    if isinstance(schema, selector.ColorRGBSelector):
        return {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
            "format": "RGB",
        }

    if isinstance(schema, selector.ConditionSelector):
        return probatio.to_openapi(probatio.Schema([cv.CONDITION_SCHEMA]))

    if isinstance(schema, selector.ConstantSelector):
        return probatio.to_openapi(probatio.Schema(schema.config["value"]))

    result: dict[str, Any]
    if isinstance(schema, selector.ColorTempSelector):
        result = {"type": "number"}
        if "min" in schema.config:
            result["minimum"] = schema.config["min"]
        elif "min_mireds" in schema.config:
            result["minimum"] = schema.config["min_mireds"]
        if "max" in schema.config:
            result["maximum"] = schema.config["max"]
        elif "max_mireds" in schema.config:
            result["maximum"] = schema.config["max_mireds"]
        return result

    if isinstance(schema, selector.CountrySelector):
        if schema.config.get("countries"):
            return {"type": "string", "enum": schema.config["countries"]}
        return {"type": "string", "format": "ISO 3166-1 alpha-2"}

    if isinstance(schema, selector.DateSelector):
        return {"type": "string", "format": "date"}

    if isinstance(schema, selector.DateTimeSelector):
        return {"type": "string", "format": "date-time"}

    if isinstance(schema, selector.DurationSelector):
        return probatio.to_openapi(cv.time_period_dict)

    if isinstance(schema, selector.EntitySelector):
        if schema.config.get("multiple"):
            return {"type": "array", "items": {"type": "string", "format": "entity_id"}}

        return {"type": "string", "format": "entity_id"}

    if isinstance(schema, selector.LanguageSelector):
        if schema.config.get("languages"):
            return {"type": "string", "enum": schema.config["languages"]}
        return {"type": "string", "format": "RFC 5646"}

    if isinstance(schema, selector.LocationSelector):
        return probatio.to_openapi(schema.DATA_SCHEMA)

    if isinstance(schema, selector.MediaSelector):
        item_schema = probatio.to_openapi(
            schema.DATA_SCHEMA, custom_serializer=selector_serializer
        )
        # Media selector allows multiple when configured
        if schema.config.get("multiple"):
            return {
                "type": "array",
                "items": item_schema,
            }
        return item_schema

    if isinstance(schema, selector.NumberSelector):
        result = {"type": "number"}
        if "min" in schema.config:
            result["minimum"] = schema.config["min"]
        if "max" in schema.config:
            result["maximum"] = schema.config["max"]
        return result

    if isinstance(schema, selector.ObjectSelector):
        result = {"type": "object"}
        if fields := schema.config.get("fields"):
            properties = {}
            required = []
            for field, field_schema in fields.items():
                properties[field] = probatio.to_openapi(
                    selector.selector(field_schema["selector"]),
                    custom_serializer=selector_serializer,
                )
                if field_schema.get("required"):
                    required.append(field)
            result["properties"] = properties

            if required:
                result["required"] = required
        else:
            result["additionalProperties"] = True
        if schema.config.get("multiple"):
            result = {
                "type": "array",
                "items": result,
            }
        return result

    if isinstance(schema, selector.SelectSelector):
        options = [
            x["value"] if isinstance(x, dict) else x for x in schema.config["options"]
        ]
        if schema.config.get("multiple"):
            return {
                "type": "array",
                "items": {"type": "string", "enum": options},
                "uniqueItems": True,
            }
        return {"type": "string", "enum": options}

    if isinstance(schema, selector.TargetSelector):
        return probatio.to_openapi(
            cv.TARGET_ID_FIELDS, custom_serializer=selector_serializer
        )

    if isinstance(schema, selector.TemplateSelector):
        return {"type": "string", "format": "jinja2"}

    if isinstance(schema, selector.TimeSelector):
        return {"type": "string", "format": "time"}

    if isinstance(schema, selector.TriggerSelector):
        return {"type": "array", "items": {"type": "string"}}

    if schema.config.get("multiple"):
        return {"type": "array", "items": {"type": "string"}}

    return {"type": "string"}


def _get_cached_action_parameters(
    hass: HomeAssistant, domain: str, action: str
) -> tuple[str | None, probatio.Schema]:
    """Get action description and schema."""
    description = None
    parameters = probatio.Schema({})

    parameters_cache = hass.data.get(ACTION_PARAMETERS_CACHE)

    if parameters_cache is None:
        parameters_cache = hass.data[ACTION_PARAMETERS_CACHE] = {}

        @callback
        def clear_cache(event: Event[EventServiceEventData]) -> None:
            """Clear action parameter cache on action removal."""
            if actions := parameters_cache.get(event.data["domain"]):
                actions.pop(event.data["service"], None)

        cancel = hass.bus.async_listen(EVENT_SERVICE_REMOVED, clear_cache)

        @callback
        def on_homeassistant_close(event: Event) -> None:
            """Cleanup."""
            cancel()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, on_homeassistant_close)

    if domain in parameters_cache and action in parameters_cache[domain]:
        return parameters_cache[domain][action]

    if action_desc := service.async_get_cached_service_description(
        hass, domain, action
    ):
        description = action_desc.get("description")
        schema: dict[probatio.Marker, Any] = {}
        fields = action_desc.get("fields", {})

        for field, config in fields.items():
            field_description = config.get("description")
            if not field_description:
                field_description = config.get("name")
            key: probatio.Marker
            if config.get("required"):
                key = probatio.Required(field, description=field_description)
            else:
                key = probatio.Optional(field, description=field_description)
            if "selector" in config:
                schema[key] = selector.selector(config["selector"])
            else:
                schema[key] = cv.string

        parameters = probatio.Schema(schema)

        parameters_cache.setdefault(domain, {})[action] = (description, parameters)

    return description, parameters


class ActionTool(Tool):
    """LLM Tool representing an action."""

    def __init__(
        self,
        hass: HomeAssistant,
        domain: str,
        action: str,
    ) -> None:
        """Init the class."""
        self._domain = domain
        self._action = action
        self.name = f"{domain}__{action}"
        self.integration = domain
        # Note: _get_cached_action_parameters only works for services which
        # add their description directly to the service description cache.
        # This is not the case for most services, but it is for scripts.
        # If we want to use `ActionTool` for services other than scripts, we
        # need to add a coroutine function to fetch the non-cached description
        # and schema.
        self.description, self.parameters = _get_cached_action_parameters(
            hass, domain, action
        )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Call the action."""

        for field, validator in self.parameters.schema.items():
            if field not in tool_input.tool_args:
                continue
            if isinstance(validator, selector.AreaSelector):
                area_reg = ar.async_get(hass)
                if validator.config.get("multiple"):
                    areas: list[ar.AreaEntry] = []
                    for area in tool_input.tool_args[field]:
                        areas.extend(intent.find_areas(area, area_reg))
                    tool_input.tool_args[field] = list({area.id for area in areas})
                else:
                    area = tool_input.tool_args[field]
                    area = list(intent.find_areas(area, area_reg))[0].id
                    tool_input.tool_args[field] = area

            elif isinstance(validator, selector.FloorSelector):
                floor_reg = fr.async_get(hass)
                if validator.config.get("multiple"):
                    floors: list[fr.FloorEntry] = []
                    for floor in tool_input.tool_args[field]:
                        floors.extend(intent.find_floors(floor, floor_reg))
                    tool_input.tool_args[field] = list(
                        {floor.floor_id for floor in floors}
                    )
                else:
                    floor = tool_input.tool_args[field]
                    floor = list(intent.find_floors(floor, floor_reg))[0].floor_id
                    tool_input.tool_args[field] = floor

        result = await hass.services.async_call(
            self._domain,
            self._action,
            tool_input.tool_args,
            context=llm_context.context,
            blocking=True,
            return_response=True,
        )

        return ToolResult(data={"result": result})


_PLACEHOLDER_RE = re.compile(r"{([^{}]+)}")


def substitute_translation_placeholders(
    text: str | None, placeholders: Mapping[str, Any] | None
) -> str | None:
    """Replace {key} placeholders in a translated string using a single pass.

    Leaves unknown placeholders intact and avoids re-expanding placeholder
    syntax contained inside replacement values.
    """
    if not text or not placeholders:
        return text
    return _PLACEHOLDER_RE.sub(
        lambda match: (
            str(val) if (val := placeholders.get(match[1])) is not None else match[0]
        ),
        text,
    )
