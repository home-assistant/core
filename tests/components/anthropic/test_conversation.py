"""Tests for the Anthropic integration."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Generator
from copy import deepcopy
import datetime as dt
from pathlib import Path
from typing import Unpack
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from anthropic import (
    APIConnectionError,
    AsyncStream,
    InternalServerError,
    RateLimitError,
)
from anthropic.pagination import AsyncPage
from anthropic.types import (
    CacheCreation,
    CacheMissPreviousMessageNotFound,
    CacheMissSystemChanged,
    CacheMissUnavailable,
    CitationCharLocation,
    CitationsConfig,
    CitationsWebSearchResultLocation,
    Container,
    Diagnostics,
    DocumentBlock,
    EncryptedCodeExecutionResultBlock,
    Message,
    MessageDeltaUsage,
    OutputTokensDetails,
    PlainTextSource,
    RawMessageDeltaEvent,
    RawMessageStartEvent,
    RawMessageStopEvent,
    RawMessageStreamEvent,
    ServerToolCaller20260120,
    ServerToolUsage,
    StopReason,
    TextBlock,
    TextEditorCodeExecutionCreateResultBlock,
    TextEditorCodeExecutionStrReplaceResultBlock,
    TextEditorCodeExecutionToolResultError,
    TextEditorCodeExecutionViewResultBlock,
    ToolSearchToolResultError,
    ToolSearchToolSearchResultBlock,
    Usage,
    WebFetchBlock,
    WebFetchToolResultErrorBlock,
    WebSearchResultBlock,
    WebSearchToolResultError,
)
from anthropic.types.message_create_params import MessageCreateParamsStreaming
from anthropic.types.raw_message_delta_event import Delta
from anthropic.types.text_editor_code_execution_tool_result_block import (
    Content as TextEditorCodeExecutionToolResultBlockContent,
)
from freezegun import freeze_time
from httpx2 import URL, Request, Response
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.anthropic.const import (
    CONF_CHAT_MODEL,
    CONF_CODE_EXECUTION,
    CONF_EFFORT,
    CONF_FAST_MODE,
    CONF_PROMPT_CACHING,
    CONF_RECOMMENDED,
    CONF_THINKING_BUDGET,
    CONF_THINKING_TYPE,
    CONF_TOOL_SEARCH,
    CONF_WEB_FETCH,
    CONF_WEB_FETCH_MAX_USES,
    CONF_WEB_SEARCH,
    CONF_WEB_SEARCH_CITY,
    CONF_WEB_SEARCH_COUNTRY,
    CONF_WEB_SEARCH_MAX_USES,
    CONF_WEB_SEARCH_REGION,
    CONF_WEB_SEARCH_TIMEZONE,
    CONF_WEB_SEARCH_USER_LOCATION,
    DOMAIN,
    PromptCaching,
)
from homeassistant.components.anthropic.entity import (
    MAX_TOOL_ITERATIONS,
    AnthropicDeltaStream,
    CitationDetails,
    ContentDetails,
    _convert_content,
)
from homeassistant.components.conversation import trace
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.intent import async_register_timer_handler
from homeassistant.components.llm import LLMTools
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    chat_session,
    device_registry as dr,
    entity_registry as er,
    intent,
    llm,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util, ulid as ulid_util

from . import (
    create_bash_code_execution_result_block,
    create_code_execution_result_block,
    create_content_block,
    create_redacted_thinking_block,
    create_server_tool_use_block,
    create_text_editor_code_execution_result_block,
    create_thinking_block,
    create_tool_search_result_block,
    create_tool_use_block,
    create_web_fetch_result_block,
    create_web_search_result_block,
    model_list,
)

ENTITY_ID = "conversation.claude_conversation"


@pytest.fixture
def mock_config_entry_with_server_tools(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Configure server tools and adaptive thinking."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_CODE_EXECUTION: True,
            CONF_EFFORT: "medium",
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
        },
    )
    return mock_config_entry


@pytest.fixture
def captured_requests(
    mock_create_stream: AsyncMock,
) -> list[MessageCreateParamsStreaming]:
    """Capture request content before the conversation mutates it."""
    requests: list[MessageCreateParamsStreaming] = []
    create_stream = mock_create_stream.side_effect

    def capture_request(
        **kwargs: Unpack[MessageCreateParamsStreaming],
    ) -> AsyncIterator[RawMessageStreamEvent]:
        requests.append(deepcopy(kwargs))
        return create_stream(**kwargs)

    mock_create_stream.side_effect = capture_request
    return requests


@pytest.fixture
def mock_usage_stream(mock_create_stream: AsyncMock) -> AsyncMock:
    """Control individual stream events and interruptions."""
    next_event = AsyncMock()
    iterator = MagicMock()
    iterator.__anext__ = next_event
    stream = MagicMock(spec=AsyncStream)
    stream.__aenter__.return_value = stream
    stream.__aiter__.side_effect = lambda: iterator
    mock_create_stream.side_effect = None
    mock_create_stream.return_value = stream
    return next_event


@pytest.fixture
def token_usage_events() -> list[RawMessageStreamEvent]:
    """Return a started response with cumulative usage updates."""
    return [
        RawMessageStartEvent(
            type="message_start",
            message=Message(
                id="msg_interrupted",
                type="message",
                role="assistant",
                content=[],
                model="claude-haiku-5-5",
                usage=Usage(
                    input_tokens=100,
                    cache_creation_input_tokens=20,
                    cache_read_input_tokens=80,
                    output_tokens=0,
                ),
                diagnostics=Diagnostics(
                    cache_miss_reason=CacheMissSystemChanged(
                        type="system_changed", cache_missed_input_tokens=12
                    )
                ),
            ),
        ),
        *create_content_block(0, ["ok"]),
        RawMessageDeltaEvent(
            type="message_delta",
            delta=Delta(),
            usage=MessageDeltaUsage(output_tokens=5),
        ),
        RawMessageDeltaEvent(
            type="message_delta",
            delta=Delta(),
            usage=MessageDeltaUsage(output_tokens=10),
        ),
    ]


@pytest.fixture
def response_diagnostics() -> list[Diagnostics | None]:
    """Queue diagnostics returned by successive responses."""
    return []


@pytest.fixture
def diagnostic_requests(
    mock_create_stream: AsyncMock,
    response_diagnostics: list[Diagnostics | None],
) -> list[MessageCreateParamsStreaming]:
    """Capture requests and give each streamed response a distinct identifier."""
    requests: list[MessageCreateParamsStreaming] = []
    create_stream = mock_create_stream.side_effect

    def capture_request(
        **kwargs: Unpack[MessageCreateParamsStreaming],
    ) -> MagicMock:
        requests.append(deepcopy(kwargs))
        message_id = f"msg_cache_diagnostics_{len(requests)}"
        diagnostics = response_diagnostics.pop(0) if response_diagnostics else None
        stream = create_stream(**kwargs)
        iterate = stream.__aiter__.side_effect

        async def with_diagnostics() -> AsyncIterator[RawMessageStreamEvent]:
            async for event in iterate():
                if isinstance(event, RawMessageStartEvent):
                    event.message.id = message_id
                    event.message.diagnostics = diagnostics
                yield event

        stream.__aiter__.side_effect = with_diagnostics
        return stream

    mock_create_stream.side_effect = capture_request
    return requests


@pytest.fixture
def mock_code_execution(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Enable server tools before loading the integration."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={CONF_CHAT_MODEL: "claude-opus-4-7", CONF_CODE_EXECUTION: True},
    )


@pytest.fixture
def mock_caching_disabled(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Disable prompt caching before loading the integration."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={CONF_PROMPT_CACHING: PromptCaching.OFF},
    )


@pytest.fixture
def code_execution_container() -> Container:
    """Return an active code execution container."""
    return Container(
        id="container_paused",
        expires_at=dt_util.utcnow() + dt.timedelta(minutes=5),
    )


@pytest.fixture
def mock_llm_tool() -> Generator[AsyncMock]:
    """Provide a local tool whose execution can be checked."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({probatio.Optional("param1"): str})
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")
    with patch(
        "homeassistant.components.llm.async_get_tools",
        return_value=LLMTools(tools=[mock_tool]),
    ):
        yield mock_tool


@pytest.mark.usefixtures("mock_init_component")
async def test_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test entity properties."""
    state = hass.states.get("conversation.claude_conversation")
    assert state
    assert state.attributes["supported_features"] == 0

    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_LLM_HASS_API: "assist",
        },
    )
    with patch("anthropic.resources.models.AsyncModels.retrieve"):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)

    state = hass.states.get("conversation.claude_conversation")
    assert state
    assert (
        state.attributes["supported_features"]
        == conversation.ConversationEntityFeature.CONTROL
    )


@pytest.mark.usefixtures("mock_init_component")
async def test_device(
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test device parameters."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry.subentry_id), mock_config_entry.entry_id
    )

    assert device is not None
    assert device.name == "Claude conversation"
    assert device.manufacturer == "Anthropic"
    assert device.model == "Claude Haiku 5.5"
    assert device.model_id == "claude-haiku-5-5"
    assert device.entry_type == dr.DeviceEntryType.SERVICE


@pytest.mark.usefixtures("mock_init_component")
async def test_translation_key(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity translation key."""
    entry = entity_registry.async_get("conversation.claude_conversation")
    assert entry is not None
    assert entry.translation_key == "conversation"


@pytest.mark.usefixtures("mock_init_component")
async def test_error_handling(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test error handling."""
    mock_create_stream.side_effect = RateLimitError(
        message=None,
        response=Response(status_code=429, request=Request(method="POST", url=URL())),
        body=None,
    )

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id="conversation.claude_conversation"
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown", result


async def test_template_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that template error handling works."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            "prompt": "talk like a {% if True %}smarthome{% else %}pirate please.",
        },
    )
    with patch("anthropic.resources.models.AsyncModels.list", new_callable=AsyncMock):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id="conversation.claude_conversation"
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown", result


async def test_template_variables(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
) -> None:
    """Test that template variables work."""
    context = Context(user_id="12345")
    mock_user = Mock()
    mock_user.id = "12345"
    mock_user.name = "Test User"

    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            "prompt_caching": "off",
            "prompt": (
                "The user name is {{ user_name }}. "
                "The user id is {{ llm_context.context.user_id }}."
            ),
        },
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        create_content_block(0, ["Okay, let", " me take care of that for you", "."])
    ]
    with (
        patch("anthropic.resources.models.AsyncModels.list", new_callable=AsyncMock),
        patch("homeassistant.auth.AuthManager.async_get_user", return_value=mock_user),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        result = await conversation.async_converse(
            hass, "hello", None, context, agent_id="conversation.claude_conversation"
        )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert (
        result.response.speech["plain"]["speech"]
        == "Okay, let me take care of that for you."
    )

    assert (
        "The user name is Test User." in mock_create_stream.call_args.kwargs["system"]
    )
    assert "The user id is 12345." in mock_create_stream.call_args.kwargs["system"]


@pytest.mark.usefixtures("mock_init_component")
async def test_conversation_agent(
    hass: HomeAssistant,
) -> None:
    """Test Anthropic Agent."""
    agent = conversation.agent_manager.async_get_agent(
        hass, "conversation.claude_conversation"
    )
    assert agent.supported_languages == "*"


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("position", "unknown_event"),
    [
        pytest.param(
            0,
            'event: future_event\ndata: {"type":"future_event"}\n\n',
            id="event",
        ),
        pytest.param(
            # After message_start and content_block_start
            2,
            "event: content_block_delta\ndata: "
            '{"type":"content_block_delta","index":0,'
            '"delta":{"type":"future_delta","text":"Ignored"}}\n\n',
            id="content_block_delta",
        ),
    ],
)
async def test_unknown_stream_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    position: int,
    unknown_event: str,
) -> None:
    """Ignore unknown SSE events decoded by the SDK and continue the response."""
    mock_create_stream.return_value = [create_content_block(0, ["Hello!"])]
    create_stream = mock_create_stream.side_effect

    async def sdk_stream(
        **kwargs: Unpack[MessageCreateParamsStreaming],
    ) -> AsyncStream[RawMessageStreamEvent]:
        stream = create_stream(**kwargs)
        events = [
            f"event: {event.type}\ndata: {event.to_json(indent=None)}\n\n"
            async for event in stream
        ]
        events.insert(position, unknown_event)
        return AsyncStream(
            cast_to=RawMessageStreamEvent,
            response=Response(200, content="".join(events)),
            client=mock_config_entry.runtime_data.client,
        )

    mock_create_stream.side_effect = sdk_stream

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Hello!"


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "response_usage",
    [
        pytest.param([MessageDeltaUsage(output_tokens=10)], id="initial_usage"),
        pytest.param(
            [
                MessageDeltaUsage.model_construct(
                    input_tokens=110,
                    cache_creation_input_tokens=30,
                    cache_read_input_tokens=90,
                    output_tokens=20,
                    server_tool_use=ServerToolUsage(
                        web_fetch_requests=3, web_search_requests=4
                    ),
                    output_tokens_details=OutputTokensDetails(thinking_tokens=8),
                    future_delta_usage=7,
                ),
                MessageDeltaUsage(
                    input_tokens=None,
                    cache_creation_input_tokens=None,
                    cache_read_input_tokens=None,
                    output_tokens=30,
                    server_tool_use=None,
                    output_tokens_details=None,
                ),
                MessageDeltaUsage(output_tokens=40),
            ],
            id="cumulative_sparse_and_null",
        ),
        pytest.param(
            [
                MessageDeltaUsage(
                    input_tokens=0,
                    cache_creation_input_tokens=0,
                    cache_read_input_tokens=0,
                    output_tokens=0,
                    server_tool_use=ServerToolUsage(
                        web_fetch_requests=0, web_search_requests=0
                    ),
                    output_tokens_details=OutputTokensDetails(thinking_tokens=0),
                )
            ],
            id="explicit_zero",
        ),
        pytest.param(
            [
                MessageDeltaUsage(
                    output_tokens=10,
                    server_tool_use=ServerToolUsage(
                        web_fetch_requests=4, web_search_requests=5
                    ),
                    output_tokens_details=OutputTokensDetails(thinking_tokens=9),
                )
            ],
            id="nested_replacement",
        ),
    ],
)
async def test_token_stats_reported(
    hass: HomeAssistant,
    response_usage: list[MessageDeltaUsage],
    snapshot: SnapshotAssertion,
) -> None:
    """Trace normalized token counts and accumulated provider usage."""
    trace.async_clear_traces()

    async def mock_stream(
        **kwargs: Unpack[MessageCreateParamsStreaming],
    ) -> AsyncIterator[RawMessageStreamEvent]:
        """Stream initial usage followed by cumulative usage updates."""
        yield RawMessageStartEvent(
            type="message_start",
            message=Message(
                type="message",
                id="msg_1234567890ABCDEFGHIJKLMN",
                content=[],
                role="assistant",
                model=kwargs["model"],
                usage=Usage.model_construct(
                    input_tokens=100,
                    output_tokens=6,
                    cache_creation_input_tokens=20,
                    cache_read_input_tokens=80,
                    cache_creation=CacheCreation(
                        ephemeral_1h_input_tokens=5,
                        ephemeral_5m_input_tokens=15,
                    ),
                    inference_geo="us",
                    service_tier="standard",
                    server_tool_use=ServerToolUsage.model_construct(
                        web_fetch_requests=2,
                        web_search_requests=1,
                        future_server_tool_requests=6,
                    ),
                    output_tokens_details=OutputTokensDetails.model_construct(
                        thinking_tokens=4, future_output_tokens=2
                    ),
                    future_initial_usage=5,
                ),
            ),
        )
        for event in create_content_block(0, ["ok"]):
            yield event
        for usage in response_usage:
            yield RawMessageDeltaEvent(
                type="message_delta",
                delta=Delta(stop_reason="end_turn", stop_sequence=""),
                usage=usage,
            )
        yield RawMessageStopEvent(type="message_stop")

    stream = MagicMock(spec=AsyncStream)
    stream.__aenter__.return_value = stream
    with patch(
        "anthropic.resources.messages.AsyncMessages.create",
        new_callable=AsyncMock,
        return_value=stream,
    ) as mock_create:
        stream.__aiter__.side_effect = lambda: mock_stream(
            **mock_create.call_args.kwargs
        )
        await conversation.async_converse(
            hass,
            "hello",
            None,
            Context(),
            agent_id="conversation.claude_conversation",
        )

    trace_obj = next(iter(trace.async_get_traces()))
    events = trace_obj.as_dict().get("events", [])
    usage_events = [
        event["data"]
        for event in events
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(usage_events) == 1
    assert usage_events[0]["stats"]["stop_reason"] == "end_turn"
    assert usage_events == snapshot


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    (
        "event_slice",
        "trailing_events",
        "interruption",
        "expected_response_type",
        "expected_stop_reason",
    ),
    [
        pytest.param(
            slice(1),
            [],
            APIConnectionError(request=Request("POST", "https://api.anthropic.com")),
            intent.IntentResponseType.ERROR,
            "interrupted",
            id="transport_error_after_start",
        ),
        pytest.param(
            slice(None),
            [],
            APIConnectionError(request=Request("POST", "https://api.anthropic.com")),
            intent.IntentResponseType.ERROR,
            "interrupted",
            id="transport_error_after_usage",
        ),
        pytest.param(
            slice(None),
            [],
            StopAsyncIteration(),
            intent.IntentResponseType.ACTION_DONE,
            "interrupted",
            id="premature_eof",
        ),
        pytest.param(
            slice(None),
            [
                RawMessageDeltaEvent(
                    type="message_delta",
                    delta=Delta(stop_reason="end_turn"),
                    usage=MessageDeltaUsage(output_tokens=12),
                ),
            ],
            APIConnectionError(request=Request("POST", "https://api.anthropic.com")),
            intent.IntentResponseType.ERROR,
            "end_turn",
            id="transport_error_after_stop_reason",
        ),
    ],
)
async def test_token_stats_interrupted(
    hass: HomeAssistant,
    mock_usage_stream: AsyncMock,
    token_usage_events: list[RawMessageStreamEvent],
    event_slice: slice,
    trailing_events: list[RawMessageStreamEvent],
    interruption: Exception,
    expected_response_type: intent.IntentResponseType,
    expected_stop_reason: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Trace the last known usage once when a response is interrupted."""
    trace.async_clear_traces()
    mock_usage_stream.side_effect = [
        *token_usage_events[event_slice],
        *trailing_events,
        interruption,
    ]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is expected_response_type
    usage_events = [
        event["data"]
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(usage_events) == 1
    assert usage_events[0]["stats"]["stop_reason"] == expected_stop_reason
    assert (
        usage_events[0]["diagnostics"]["cache_miss_reason"]["type"] == "system_changed"
    )
    assert usage_events == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_token_stats_cancelled(
    hass: HomeAssistant,
    mock_usage_stream: AsyncMock,
    token_usage_events: list[RawMessageStreamEvent],
    snapshot: SnapshotAssertion,
) -> None:
    """Cancellation preserves one summary and still propagates."""
    trace.async_clear_traces()
    mock_usage_stream.side_effect = [*token_usage_events, asyncio.CancelledError()]

    with pytest.raises(asyncio.CancelledError):
        await conversation.async_converse(
            hass, "hello", None, Context(), agent_id=ENTITY_ID
        )

    usage_events = [
        event["data"]
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(usage_events) == 1
    assert usage_events[0]["stats"]["stop_reason"] == "interrupted"
    assert (
        usage_events[0]["diagnostics"]["cache_miss_reason"]["type"] == "system_changed"
    )
    assert usage_events == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_token_stats_missing_message_start(
    hass: HomeAssistant,
    mock_usage_stream: AsyncMock,
) -> None:
    """Do not fabricate usage when a stream fails before message_start."""
    trace.async_clear_traces()
    mock_usage_stream.side_effect = APIConnectionError(
        request=Request("POST", "https://api.anthropic.com")
    )

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert not [
        event
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail"
        and {"stats", "usage", "diagnostics", "message_id"}.intersection(event["data"])
    ]


@pytest.mark.usefixtures("mock_init_component")
async def test_prompt_caching_system_prompt(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Ensure system prompt is sent as TextBlockParam with cache_control."""
    context = Context()

    mock_create_stream.return_value = [
        create_content_block(0, ["ok"]),
    ]

    await conversation.async_converse(
        hass,
        "hello",
        None,
        context,
        agent_id="conversation.claude_conversation",
    )

    system = mock_create_stream.call_args.kwargs["system"]
    assert isinstance(system, list)
    assert len(system) == 1
    block = system[0]
    assert block["type"] == "text"
    assert "Home Assistant" in block["text"]
    assert block["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in mock_create_stream.call_args.kwargs


@pytest.mark.usefixtures("mock_init_component")
async def test_prompt_caching_automatic(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
) -> None:
    """Ensure model args include cache_control."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_PROMPT_CACHING: "automatic",
        },
    )
    await hass.async_block_till_done()

    context = Context()

    mock_create_stream.return_value = [
        create_content_block(0, ["ok"]),
    ]

    await conversation.async_converse(
        hass,
        "hello",
        None,
        context,
        agent_id="conversation.claude_conversation",
    )

    assert mock_create_stream.call_args.kwargs["cache_control"] == {"type": "ephemeral"}
    assert mock_create_stream.call_args.kwargs["diagnostics"] == {
        "previous_message_id": None
    }
    system = mock_create_stream.call_args.kwargs["system"]
    assert isinstance(system, str)


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "diagnostics",
    [
        pytest.param(None, id="absent"),
        pytest.param(Diagnostics(cache_miss_reason=None), id="pending"),
        pytest.param(
            Diagnostics(
                cache_miss_reason=CacheMissSystemChanged(
                    type="system_changed", cache_missed_input_tokens=123
                )
            ),
            id="system_changed",
        ),
        pytest.param(
            Diagnostics(cache_miss_reason=CacheMissUnavailable(type="unavailable")),
            id="unavailable",
        ),
        pytest.param(
            Diagnostics(
                cache_miss_reason=CacheMissPreviousMessageNotFound(
                    type="previous_message_not_found"
                )
            ),
            id="previous_message_not_found",
        ),
    ],
)
async def test_cache_diagnostics_trace(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    diagnostic_requests: list[MessageCreateParamsStreaming],
    response_diagnostics: list[Diagnostics | None],
    diagnostics: Diagnostics | None,
    snapshot: SnapshotAssertion,
) -> None:
    """Trace cache diagnostics without losing pending or unavailable results."""
    trace.async_clear_traces()
    response_diagnostics.append(diagnostics)
    mock_create_stream.return_value = [create_content_block(0, ["Hello."])]

    await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert diagnostic_requests[0]["diagnostics"] == {"previous_message_id": None}
    diagnostic_events = [
        event["data"]
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(diagnostic_events) == 1
    assert diagnostic_events[0]["stats"]["stop_reason"] == "end_turn"
    assert "usage" in diagnostic_events[0]
    assert diagnostic_events == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_cache_diagnostics_conversation_isolation(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    diagnostic_requests: list[MessageCreateParamsStreaming],
) -> None:
    """Carry response identifiers across turns while keeping chats separate."""
    mock_create_stream.return_value = [
        create_content_block(0, ["Hello."]),
        create_content_block(0, ["Welcome back."]),
        create_content_block(0, ["Another conversation."]),
        create_content_block(0, ["Continuing the first conversation."]),
    ]

    first = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )
    await conversation.async_converse(
        hass, "hello again", first.conversation_id, Context(), agent_id=ENTITY_ID
    )
    await conversation.async_converse(
        hass, "a new conversation", None, Context(), agent_id=ENTITY_ID
    )
    await conversation.async_converse(
        hass, "continue", first.conversation_id, Context(), agent_id=ENTITY_ID
    )

    assert [request["diagnostics"] for request in diagnostic_requests] == [
        {"previous_message_id": None},
        {"previous_message_id": "msg_cache_diagnostics_1"},
        {"previous_message_id": None},
        {"previous_message_id": "msg_cache_diagnostics_2"},
    ]


@pytest.mark.usefixtures("mock_code_execution", "mock_init_component")
async def test_cache_diagnostics_pause_turn(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    diagnostic_requests: list[MessageCreateParamsStreaming],
) -> None:
    """Compare each resumed server tool request against its preceding response."""
    trace.async_clear_traces()
    mock_create_stream.return_value = [
        [
            *create_server_tool_use_block(
                0, "srvtoolu_cache", "bash_code_execution", ['{"command": "echo 42"}']
            ),
            RawMessageDeltaEvent(
                type="message_delta",
                delta=Delta(stop_reason="pause_turn"),
                usage=MessageDeltaUsage(output_tokens=10),
            ),
        ],
        [*create_bash_code_execution_result_block(0, "srvtoolu_cache", stdout="42\n")],
        create_content_block(0, ["You are welcome."]),
    ]

    result = await conversation.async_converse(
        hass, "calculate the answer", None, Context(), agent_id=ENTITY_ID
    )
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    await conversation.async_converse(
        hass, "thank you", result.conversation_id, Context(), agent_id=ENTITY_ID
    )

    assert [request["diagnostics"] for request in diagnostic_requests] == [
        {"previous_message_id": None},
        {"previous_message_id": "msg_cache_diagnostics_1"},
        {"previous_message_id": "msg_cache_diagnostics_2"},
    ]
    usage_events = [
        event["data"]
        for conversation_trace in trace.async_get_traces()
        for event in conversation_trace.as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert [event["stats"]["output_tokens"] for event in usage_events] == [10, 0, 0]
    assert [event["stats"]["stop_reason"] for event in usage_events] == [
        "pause_turn",
        "end_turn",
        "end_turn",
    ]


@pytest.mark.usefixtures("mock_caching_disabled", "mock_init_component")
async def test_cache_diagnostics_disabled(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    diagnostic_requests: list[MessageCreateParamsStreaming],
) -> None:
    """Keep response metadata when prompt caching is disabled."""
    trace.async_clear_traces()
    mock_create_stream.return_value = [create_content_block(0, ["Hello."])]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert "diagnostics" not in diagnostic_requests[0]
    usage_events = [
        event["data"]
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(usage_events) == 1
    assert "diagnostics" not in usage_events[0]
    assert usage_events[0]["stats"]["stop_reason"] == "end_turn"
    chat_log = hass.data[conversation.chat_log.DATA_CHAT_LOGS][result.conversation_id]
    last_content = chat_log.content[-1]
    assert isinstance(last_content, conversation.AssistantContent)
    assert isinstance(last_content.native, ContentDetails)
    assert last_content.native.message_id == "msg_cache_diagnostics_1"


@pytest.mark.parametrize(
    ("body_events", "expected_roles"),
    [
        pytest.param(create_content_block(0, []), [], id="empty-response"),
        pytest.param(
            [
                *create_server_tool_use_block(
                    0, "srvtoolu_test", "web_search", ['{"query":"Home Assistant"}']
                ),
                *create_web_search_result_block(1, "srvtoolu_test", []),
                *create_content_block(2, []),
            ],
            ["assistant", "tool_result"],
            id="server-tool-result",
        ),
    ],
)
@pytest.mark.parametrize(
    "end_events",
    [
        pytest.param(
            [
                RawMessageDeltaEvent(
                    type="message_delta",
                    delta=Delta(stop_reason="max_tokens"),
                    usage=MessageDeltaUsage(output_tokens=0),
                ),
                RawMessageStopEvent(type="message_stop"),
            ],
            id="token-limit",
        ),
        pytest.param(
            [
                RawMessageDeltaEvent(
                    type="message_delta",
                    delta=Delta(stop_reason="pause_turn"),
                    usage=MessageDeltaUsage(output_tokens=0),
                ),
                RawMessageStopEvent(type="message_stop"),
            ],
            id="paused-turn",
        ),
        pytest.param(
            [
                RawMessageDeltaEvent(
                    type="message_delta",
                    delta=Delta(stop_reason="tool_use"),
                    usage=MessageDeltaUsage(output_tokens=0),
                ),
                RawMessageStopEvent(type="message_stop"),
            ],
            id="tool-use",
        ),
        pytest.param(
            [RawMessageStopEvent(type="message_stop")], id="missing-stop-reason"
        ),
        pytest.param(
            [
                RawMessageDeltaEvent(
                    type="message_delta",
                    delta=Delta(stop_reason="end_turn"),
                    usage=MessageDeltaUsage(output_tokens=0),
                ),
            ],
            id="missing-message-stop",
        ),
    ],
)
async def test_empty_response_without_completed_turn(
    hass: HomeAssistant,
    body_events: list[RawMessageStreamEvent],
    expected_roles: list[str],
    end_events: list[RawMessageStreamEvent],
) -> None:
    """Test incomplete empty responses do not produce a silent acknowledgement."""
    chat_log = conversation.ChatLog(hass, "test-conversation")

    async def stream() -> AsyncGenerator[RawMessageStreamEvent]:
        yield RawMessageStartEvent(
            type="message_start",
            message=Message(
                id="msg_incomplete",
                type="message",
                role="assistant",
                content=[],
                model="claude-haiku-5-5",
                usage=Usage(input_tokens=0, output_tokens=0),
            ),
        )
        for event in (*body_events, *end_events):
            yield event

    results = [
        content
        async for content in chat_log.async_add_delta_content_stream(
            "conversation.claude_conversation", AnthropicDeltaStream(stream())
        )
    ]

    assert [content.role for content in results] == expected_roles


@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
@pytest.mark.parametrize(
    "events",
    [
        pytest.param([], id="no-content-blocks"),
        pytest.param(create_content_block(0, []), id="empty-text-block"),
        pytest.param(create_content_block(0, [""]), id="empty-text-delta"),
    ],
)
@patch("homeassistant.components.llm.async_get_tools", new_callable=AsyncMock)
async def test_function_call_with_silent_response(
    mock_get_tools: AsyncMock,
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    events: list[RawMessageStreamEvent],
) -> None:
    """Test an empty completed turn acknowledges tool results without retries."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")
    mock_get_tools.return_value = LLMTools(tools=[mock_tool])
    mock_create_stream.return_value = [
        create_tool_use_block(0, "toolu_test", "test_tool", ["{}"]),
        events,
    ]

    result = await conversation.async_converse(
        hass,
        "Please call the test function silently",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == ""
    assert not result.continue_conversation
    assert mock_create_stream.await_count == 2
    mock_tool.async_call.assert_awaited_once()


@patch("homeassistant.components.llm.async_get_tools", new_callable=AsyncMock)
@pytest.mark.parametrize(
    ("tool_call_json_parts", "expected_call_tool_args"),
    [
        pytest.param(
            ['{"param1": "test_value"}'], {"param1": "test_value"}, id="complete_json"
        ),
        pytest.param(
            ['{"para', 'm1": "test_valu', 'e"}'],
            {"param1": "test_value"},
            id="chunked_json",
        ),
        pytest.param([""], {}, id="empty_arguments"),
    ],
)
@freeze_time("2024-06-03 23:00:00")
@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_function_call(
    mock_get_tools: AsyncMock,
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    tool_call_json_parts: list[str],
    expected_call_tool_args: dict[str, str],
) -> None:
    """Test function call from the assistant."""
    trace.async_clear_traces()
    agent_id = "conversation.claude_conversation"
    context = Context()

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema(
        {probatio.Optional("param1", description="Test parameters"): str}
    )
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")

    mock_get_tools.return_value = LLMTools(tools=[mock_tool])

    mock_create_stream.return_value = [
        (
            *create_content_block(0, ["Certainly, calling it now!"]),
            *create_tool_use_block(
                1,
                "toolu_0123456789AbCdEfGhIjKlM",
                "test_tool",
                tool_call_json_parts,
            ),
        ),
        create_content_block(0, ["I have ", "successfully called ", "the function"]),
    ]

    result = await conversation.async_converse(
        hass,
        "Please call the test function",
        None,
        context,
        agent_id=agent_id,
    )

    system = mock_create_stream.mock_calls[1][2]["system"]
    assert isinstance(system, list)
    system_text = " ".join(block["text"] for block in system if "text" in block)
    assert "You are a voice assistant for Home Assistant." in system_text
    assert mock_create_stream.call_args_list[0].kwargs["diagnostics"] == {
        "previous_message_id": None
    }
    assert mock_create_stream.call_args_list[1].kwargs["diagnostics"] == {
        "previous_message_id": "msg_1234567890ABCDEFGHIJKLMN"
    }
    usage_events = [
        event["data"]
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(usage_events) == 2
    assert [event["stats"]["stop_reason"] for event in usage_events] == [
        "tool_use",
        "end_turn",
    ]

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert (
        result.response.speech["plain"]["speech"]
        == "I have successfully called the function"
    )
    assert mock_create_stream.mock_calls[1][2]["messages"][2] == {
        "role": "user",
        "content": [
            {
                "content": '"Test response"',
                "is_error": False,
                "tool_use_id": "toolu_0123456789AbCdEfGhIjKlM",
                "type": "tool_result",
            }
        ],
    }
    mock_tool.async_call.assert_awaited_once_with(
        hass,
        llm.ToolInput(
            id="toolu_0123456789AbCdEfGhIjKlM",
            tool_name="test_tool",
            tool_args=expected_call_tool_args,
        ),
        llm.LLMContext(
            platform="anthropic",
            context=context,
            language="en",
            assistant="conversation",
            device_id=None,
            agent_id=agent_id,
        ),
    )


@patch("homeassistant.components.llm.async_get_tools", new_callable=AsyncMock)
@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_function_exception(
    mock_get_tools: AsyncMock,
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test function call with exception."""
    agent_id = "conversation.claude_conversation"
    context = Context()

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema(
        {probatio.Optional("param1", description="Test parameters"): str}
    )
    mock_tool.async_call.side_effect = HomeAssistantError("Test tool exception")

    mock_get_tools.return_value = LLMTools(tools=[mock_tool])

    mock_create_stream.return_value = [
        (
            *create_content_block(0, ["Certainly, calling it now!"]),
            *create_tool_use_block(
                1,
                "toolu_0123456789AbCdEfGhIjKlM",
                "test_tool",
                ['{"param1": "test_value"}'],
            ),
        ),
        create_content_block(0, ["There was an error calling the function"]),
    ]

    result = await conversation.async_converse(
        hass,
        "Please call the test function",
        None,
        context,
        agent_id=agent_id,
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert (
        result.response.speech["plain"]["speech"]
        == "There was an error calling the function"
    )
    assert mock_create_stream.mock_calls[1][2]["messages"][2] == {
        "role": "user",
        "content": [
            {
                "content": (
                    '{"error":"HomeAssistantError","error_text":"Test tool exception"}'
                ),
                "is_error": True,
                "tool_use_id": "toolu_0123456789AbCdEfGhIjKlM",
                "type": "tool_result",
            }
        ],
    }
    mock_tool.async_call.assert_awaited_once_with(
        hass,
        llm.ToolInput(
            id="toolu_0123456789AbCdEfGhIjKlM",
            tool_name="test_tool",
            tool_args={"param1": "test_value"},
        ),
        llm.LLMContext(
            platform="anthropic",
            context=context,
            language="en",
            assistant="conversation",
            device_id=None,
            agent_id=agent_id,
        ),
    )


@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_assist_api_tools_conversion(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test that we are able to convert actual tools from Assist API."""
    for domain in (
        "calendar",
        "climate",
        "cover",
        "demo",
        "humidifier",
        "intent",
        "light",
        "media_player",
        "script",
        "shopping_list",
        "todo",
        "vacuum",
        "weather",
    ):
        assert await async_setup_component(hass, domain, {})
        hass.states.async_set(f"{domain}.test", "on")
        async_expose_entity(hass, "conversation", f"{domain}.test", True)

    async_register_timer_handler(hass, "test_device", lambda *args: None)

    agent_id = "conversation.claude_conversation"

    mock_create_stream.return_value = [
        create_content_block(0, ["Hello, how can I help you?"])
    ]

    await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=agent_id, device_id="test_device"
    )

    tools = mock_create_stream.mock_calls[0][2]["tools"]
    assert tools

    for tool in tools:
        for key in ("oneOf", "allOf", "anyOf"):
            assert key not in tool["input_schema"], (
                f"{tool['name']}.input_schema: input_schema does not support "
                "oneOf, allOf, or anyOf at the top level"
            )


@pytest.mark.usefixtures("mock_init_component")
async def test_unknown_hass_api(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test when we reference an API that no longer exists."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_LLM_HASS_API: "non-existing",
        },
    )
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass, "hello", "1234", Context(), agent_id="conversation.claude_conversation"
    )

    assert result == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_conversation_id(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test conversation ID is honored."""

    mock_create_stream.return_value = [
        create_content_block(0, ["Hello, how can I help you?"])
    ] * 5

    result = await conversation.async_converse(
        hass,
        "hello",
        "1234",
        Context(),
        agent_id="conversation.claude_conversation",
    )

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id="conversation.claude_conversation"
    )

    conversation_id = result.conversation_id

    result = await conversation.async_converse(
        hass,
        "hello",
        conversation_id,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    assert result.conversation_id == conversation_id

    unknown_id = ulid_util.ulid()

    result = await conversation.async_converse(
        hass,
        "hello",
        unknown_id,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    assert result.conversation_id != unknown_id

    result = await conversation.async_converse(
        hass, "hello", "koala", Context(), agent_id="conversation.claude_conversation"
    )

    assert result.conversation_id == "koala"


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("stop_reason", "error_message"),
    [
        pytest.param(
            "refusal",
            "Potential policy violation detected",
            id="refusal",
        ),
        pytest.param(
            "max_tokens",
            "Claude reached the output token limit before completing the response",
            id="output_token_limit",
        ),
        pytest.param(
            "model_context_window_exceeded",
            "Claude reached the context window limit before completing the response",
            id="context_window_limit",
        ),
        pytest.param(
            "stop_sequence",
            "Claude stopped after encountering a stop sequence",
            id="stop_sequence",
        ),
    ],
)
async def test_stop_reason_error(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    stop_reason: StopReason,
    error_message: str,
) -> None:
    """Test errors for refused, truncated, or stop-sequence responses."""
    trace.async_clear_traces()
    mock_create_stream.return_value = [
        [
            *create_content_block(0, ["An incomplete response"]),
            RawMessageDeltaEvent(
                type="message_delta",
                delta=Delta(stop_reason=stop_reason),
                usage=MessageDeltaUsage(output_tokens=10),
            ),
        ]
    ]

    result = await conversation.async_converse(
        hass,
        "ANTHROPIC_MAGIC_STRING_TRIGGER_REFUSAL_1FAEFB6177B4672DEE07F9D3AFC62588CCD2631"
        "EDCF22E8CCC1FB35B501C9C86",
        None,
        Context(),
        agent_id=ENTITY_ID,
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown"
    assert result.response.speech["plain"]["speech"] == error_message
    mock_create_stream.assert_awaited_once()
    usage_events = [
        event["data"]
        for event in trace.async_get_traces()[0].as_dict()["events"]
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert len(usage_events) == 1
    assert usage_events[0]["stats"]["stop_reason"] == stop_reason


@pytest.mark.usefixtures("mock_config_entry_with_server_tools", "mock_init_component")
@pytest.mark.parametrize(
    ("tool_blocks", "stop_reason", "error_message"),
    [
        pytest.param(
            create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
            "max_tokens",
            "Claude reached the output token limit before completing the response",
            id="local_output_token_limit",
        ),
        pytest.param(
            create_server_tool_use_block(
                0, "srvtoolu_invalid", "bash_code_execution", ['{"command":']
            ),
            "max_tokens",
            "Claude reached the output token limit before completing the response",
            id="server_output_token_limit",
        ),
        pytest.param(
            create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
            "model_context_window_exceeded",
            "Claude reached the context window limit before completing the response",
            id="context_window_limit",
        ),
        pytest.param(
            create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
            "refusal",
            "Potential policy violation detected",
            id="refusal",
        ),
        pytest.param(
            create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
            "stop_sequence",
            "Claude stopped after encountering a stop sequence",
            id="stop_sequence",
        ),
        pytest.param(
            create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
            "tool_use",
            "Claude returned invalid tool arguments",
            id="local_invalid_json",
        ),
        pytest.param(
            create_server_tool_use_block(
                0, "srvtoolu_invalid", "bash_code_execution", ['{"command":']
            ),
            "end_turn",
            "Claude returned invalid tool arguments",
            id="server_invalid_json",
        ),
        pytest.param(
            create_server_tool_use_block(
                0, "srvtoolu_invalid", "bash_code_execution", ['{"command":']
            ),
            "pause_turn",
            "Claude returned invalid tool arguments",
            id="invalid_json_prevents_continuation",
        ),
        pytest.param(
            [
                *create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
                *create_tool_use_block(1, "toolu_valid", "test_tool", ["{}"]),
            ],
            "tool_use",
            "Claude returned invalid tool arguments",
            id="valid_tool_after_invalid_tool",
        ),
        pytest.param(
            [
                *create_tool_use_block(0, "toolu_invalid", "test_tool", ['{"param1":']),
                *create_tool_use_block(1, "toolu_invalid_2", "test_tool", ["{"]),
                *create_tool_use_block(2, "toolu_valid", "test_tool", ["{}"]),
            ],
            "tool_use",
            "Claude returned invalid tool arguments",
            id="valid_tool_after_multiple_invalid_tools",
        ),
    ],
)
async def test_invalid_tool_arguments(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    mock_llm_tool: AsyncMock,
    tool_blocks: list[RawMessageStreamEvent],
    stop_reason: StopReason,
    error_message: str,
) -> None:
    """Read the stop reason before reporting malformed tool arguments."""
    mock_create_stream.return_value = [
        [
            *tool_blocks,
            RawMessageDeltaEvent(
                type="message_delta",
                delta=Delta(stop_reason=stop_reason),
                usage=MessageDeltaUsage(output_tokens=10),
            ),
        ]
    ]

    result = await conversation.async_converse(
        hass, "Please call the test function", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown"
    assert result.response.speech["plain"]["speech"] == error_message
    mock_llm_tool.async_call.assert_not_called()
    mock_create_stream.assert_awaited_once()


@pytest.mark.usefixtures("mock_init_component")
async def test_stream_wrong_type(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test error if the response is not a stream."""
    mock_create_stream.return_value = Message(
        type="message",
        id="message_id",
        model="claude-fable-5",
        role="assistant",
        content=[TextBlock(type="text", text="This is not a stream")],
        usage=Usage(input_tokens=42, output_tokens=42),
    )

    result = await conversation.async_converse(
        hass,
        "Hi",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown"
    assert result.response.speech["plain"]["speech"] == "Expected a stream of messages"


@pytest.mark.usefixtures(
    "mock_config_entry_with_assist", "mock_init_component", "mock_create_stream"
)
async def test_double_system_messages(
    hass: HomeAssistant,
) -> None:
    """Test error for two or more system prompts."""
    conversation_id = "conversation_id"
    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        chat_log.content = [
            conversation.chat_log.SystemContent("You are a helpful assistant."),
            conversation.chat_log.SystemContent("And I am the user."),
        ]

        result = await conversation.async_converse(
            hass,
            "What time is it?",
            conversation_id,
            Context(),
            agent_id="conversation.claude_conversation",
        )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown"
    assert (
        result.response.speech["plain"]["speech"]
        == "Unexpected content type in chat log: SystemContent"
    )


@pytest.mark.parametrize(
    "subentry_data",
    [
        pytest.param({}, id="defaults"),
        pytest.param({CONF_RECOMMENDED: True}, id="recommended"),
    ],
)
@pytest.mark.usefixtures("mock_model_list")
async def test_default_options_not_persisted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    subentry_data: dict[str, bool],
) -> None:
    """Resolve request defaults without turning them into saved overrides."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=subentry_data
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.subentries[subentry.subentry_id].data == subentry_data
    mock_create_stream.return_value = [create_content_block(0, ["Hello"])]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    request = mock_create_stream.call_args.kwargs
    assert request["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert request["output_config"] == {"effort": "low"}
    assert mock_config_entry.subentries[subentry.subentry_id].data == subentry_data


async def test_missing_capabilities_preserve_saved_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_list: AsyncMock,
    mock_create_stream: AsyncMock,
) -> None:
    """Omit unavailable capabilities from requests without erasing saved settings."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    subentry_data = {
        CONF_CHAT_MODEL: "claude-opus-5-5",
        CONF_EFFORT: "medium",
        CONF_THINKING_TYPE: "enabled",
        CONF_THINKING_BUDGET: 1500,
        CONF_FAST_MODE: True,
    }
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=subentry_data
    )
    mock_model_list.side_effect = None
    mock_model_list.return_value = AsyncPage(data=[], has_more=False)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.subentries[subentry.subentry_id].data == subentry_data
    mock_create_stream.return_value = [create_content_block(0, ["Hello"])]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    request = mock_create_stream.call_args.kwargs
    assert "thinking" not in request
    assert "output_config" not in request
    assert request["speed"] == "fast"
    assert mock_config_entry.subentries[subentry.subentry_id].data == subentry_data


@pytest.mark.parametrize(
    ("subentry_data", "expected_speed"),
    [
        pytest.param(
            {CONF_CHAT_MODEL: "claude-opus-5-5", CONF_FAST_MODE: True},
            "fast",
            id="enabled",
        ),
        pytest.param(
            {CONF_CHAT_MODEL: "claude-opus-5-5", CONF_FAST_MODE: False},
            None,
            id="disabled",
        ),
        pytest.param({CONF_CHAT_MODEL: "claude-opus-5-5"}, None, id="unset"),
        pytest.param(
            {CONF_CHAT_MODEL: "claude-sonnet-5-5", CONF_FAST_MODE: True},
            None,
            id="unsupported_model",
        ),
        pytest.param(
            {CONF_CHAT_MODEL: "claude-opus-5", CONF_FAST_MODE: True},
            None,
            id="research_preview_model",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_fast_mode_request(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    subentry_data: dict[str, str | bool],
    expected_speed: str | None,
) -> None:
    """Send the fast speed only when enabled on a supported model."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=subentry_data
    )
    await hass.async_block_till_done()
    mock_create_stream.return_value = [create_content_block(0, ["Hello"])]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert mock_create_stream.call_args.kwargs.get("speed") == expected_speed
    assert mock_config_entry.subentries[subentry.subentry_id].data == subentry_data


@pytest.mark.parametrize(
    ("errors", "expected_response_type", "expected_speeds"),
    [
        pytest.param(
            [(RateLimitError, 429)],
            intent.IntentResponseType.ACTION_DONE,
            ["fast", None],
            id="fast_rate_limited",
        ),
        pytest.param(
            [(RateLimitError, 429), (RateLimitError, 429)],
            intent.IntentResponseType.ERROR,
            ["fast", None],
            id="standard_rate_limited",
        ),
        pytest.param(
            [(InternalServerError, 500)],
            intent.IntentResponseType.ERROR,
            ["fast"],
            id="other_error",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_fast_mode_rate_limit_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    errors: list[tuple[type[RateLimitError | InternalServerError], int]],
    expected_response_type: intent.IntentResponseType,
    expected_speeds: list[str | None],
) -> None:
    """Retry at standard speed only when fast mode is rate limited."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={CONF_CHAT_MODEL: "claude-opus-5-5", CONF_FAST_MODE: True},
    )
    await hass.async_block_till_done()
    pending_errors = [
        error(
            message=None,
            response=Response(
                status_code=status_code, request=Request(method="POST", url=URL())
            ),
            body=None,
        )
        for error, status_code in errors
    ]
    create_stream = mock_create_stream.side_effect

    def create(**kwargs: Unpack[MessageCreateParamsStreaming]) -> MagicMock:
        if pending_errors:
            raise pending_errors.pop(0)
        return create_stream(**kwargs)

    mock_create_stream.side_effect = create
    mock_create_stream.return_value = [create_content_block(0, ["Hello"])]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is expected_response_type
    assert [
        call.kwargs.get("speed") for call in mock_create_stream.call_args_list
    ] == expected_speeds


async def test_unsupported_server_tools_preserve_saved_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_model_list: AsyncMock,
    mock_create_stream: AsyncMock,
) -> None:
    """Omit tools no longer advertised without changing their saved settings."""
    model = model_list[0].model_copy(deep=True)
    assert model.capabilities is not None
    model.capabilities.server_tools.code_execution.supported = False
    model.capabilities.server_tools.web_search.supported = False
    mock_model_list.side_effect = None
    mock_model_list.return_value = AsyncPage(data=[model], has_more=False)
    subentry = next(iter(mock_config_entry.subentries.values()))
    subentry_data = {
        CONF_CODE_EXECUTION: True,
        CONF_WEB_SEARCH: True,
        CONF_WEB_FETCH: True,
    }
    hass.config_entries.async_update_subentry(
        mock_config_entry, subentry, data=subentry_data
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_create_stream.return_value = [create_content_block(0, ["Hello"])]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert mock_create_stream.call_args.kwargs["tools"] == [
        {"name": "web_fetch", "type": "web_fetch_20250910", "max_uses": 5}
    ]
    assert mock_config_entry.subentries[subentry.subentry_id].data == subentry_data


@pytest.mark.parametrize(
    "model",
    [
        pytest.param("claude-opus-4-5", id="claude-opus-4-5"),
        pytest.param("claude-sonnet-4-6", id="claude-sonnet-4-6"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_extended_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
    model: str,
) -> None:
    """Test manual thinking and effort on models with and without adaptive thinking."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: model,
            CONF_THINKING_BUDGET: 1500,
            CONF_THINKING_TYPE: "enabled",
            CONF_EFFORT: "medium",
        },
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                [
                    "The user has just",
                    ' greeted me with "Hi".',
                    " This is a simple greeting an",
                    "d doesn't require any Home Assistant function",
                    " calls. I should respond with",
                    " a friendly greeting and let them know I'm available",
                    " to help with their smart home.",
                ],
            ),
            *create_content_block(1, ["Hello, how can I help you today?"]),
        )
    ]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id="conversation.claude_conversation"
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    assert len(chat_log.content) == 3
    assert chat_log.content[1].content == "hello"
    assert chat_log.content[2].content == "Hello, how can I help you today?"
    call_args = mock_create_stream.call_args.kwargs.copy()
    call_args.pop("tools", None)
    assert call_args == snapshot


@pytest.mark.parametrize(
    "subentry_data",
    [
        pytest.param(
            {
                CONF_LLM_HASS_API: "assist",
                CONF_CHAT_MODEL: "claude-haiku-4-5",
                CONF_THINKING_TYPE: "disabled",
            },
            id="without_effort",
        ),
        pytest.param(
            {
                CONF_LLM_HASS_API: "assist",
                CONF_CHAT_MODEL: "claude-opus-4-7",
                CONF_THINKING_TYPE: "disabled",
                CONF_EFFORT: "low",
            },
            id="low_effort",
        ),
        pytest.param(
            {
                CONF_LLM_HASS_API: "assist",
                CONF_CHAT_MODEL: "claude-haiku-5-5",
                CONF_THINKING_TYPE: "disabled",
                CONF_EFFORT: "high",
            },
            id="high_effort",
        ),
        pytest.param(
            {
                CONF_LLM_HASS_API: "assist",
                CONF_CHAT_MODEL: "claude-sonnet-5-5",
                CONF_THINKING_TYPE: "between_tools",
                CONF_EFFORT: "low",
            },
            id="between_tools_low_effort",
        ),
        pytest.param(
            {
                CONF_LLM_HASS_API: "assist",
                CONF_CHAT_MODEL: "claude-sonnet-5-5",
                CONF_THINKING_TYPE: "between_tools",
                CONF_EFFORT: "medium",
            },
            id="between_tools_medium_effort",
        ),
        pytest.param(
            {
                CONF_LLM_HASS_API: "assist",
                CONF_CHAT_MODEL: "claude-sonnet-5-5",
                CONF_THINKING_TYPE: "between_tools",
                CONF_THINKING_BUDGET: 1500,
                CONF_EFFORT: "high",
            },
            id="between_tools_high_effort",
        ),
    ],
)
@freeze_time("2024-05-24 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_disabled_thinking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
    subentry_data: dict[str, str | int],
) -> None:
    """Test that effort remains independent of the thinking mode."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data=subentry_data,
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        create_content_block(1, ["Hello, how can I help you today?"])
    ]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id="conversation.claude_conversation"
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    assert len(chat_log.content) == 3
    assert chat_log.content == snapshot
    call_args = mock_create_stream.call_args.kwargs.copy()
    call_args.pop("tools", None)
    assert call_args == snapshot


@freeze_time("2024-05-24 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_redacted_thinking(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test extended thinking with redacted thinking blocks."""
    mock_create_stream.return_value = [
        (
            *create_redacted_thinking_block(0),
            *create_redacted_thinking_block(1),
            *create_redacted_thinking_block(2),
            *create_content_block(3, ["How can I help you today?"]),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "ANTHROPIC_MAGIC_STRING_TRIGGER_REDACTED_THINKING_46C9A13E193C177646C7398A98432"
        "ECCCE4C1253D5E2D82641AC0E52CC2876CB",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot


@patch("homeassistant.components.llm.async_get_tools", new_callable=AsyncMock)
@pytest.mark.usefixtures("mock_init_component")
async def test_extended_thinking_tool_call(
    mock_get_tools: AsyncMock,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that thinking blocks and their order are preserved in with tool calls."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_EFFORT: "medium",
        },
    )
    await hass.async_block_till_done()

    agent_id = "conversation.claude_conversation"
    context = Context()

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema(
        {probatio.Optional("param1", description="Test parameters"): str}
    )
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")

    mock_get_tools.return_value = LLMTools(tools=[mock_tool])

    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                [
                    "The user asked me to",
                    " call a test function.",
                    " Is it a test? What",
                    " would the function",
                    " do? Would it violate",
                    " any privacy or security",
                    " policies?",
                ],
            ),
            *create_redacted_thinking_block(1),
            *create_thinking_block(
                2, ["Okay, let's give it a shot.", " Will I pass the test?"]
            ),
            *create_content_block(3, ["Certainly, calling it now!"]),
            *create_tool_use_block(
                1,
                "toolu_0123456789AbCdEfGhIjKlM",
                "test_tool",
                ['{"para', 'm1": "test_valu', 'e"}'],
            ),
        ),
        create_content_block(0, ["I have ", "successfully called ", "the function"]),
    ]

    with freeze_time("2024-06-03 23:00:00"):
        result = await conversation.async_converse(
            hass,
            "Please call the test function",
            None,
            context,
            agent_id=agent_id,
        )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )

    assert chat_log.content == snapshot
    assert mock_create_stream.mock_calls[1][2]["messages"] == snapshot


@pytest.mark.parametrize(
    ("code_execution", "expected_callers"),
    [
        pytest.param(True, ["direct", "code_execution_20260120"], id="dynamic"),
        pytest.param(False, None, id="basic"),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_web_tool_callers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    code_execution: bool,
    expected_callers: list[str] | None,
) -> None:
    """Allow direct calls to web tools alongside dynamic filtering."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_CHAT_MODEL: "claude-haiku-5-5",
            CONF_CODE_EXECUTION: code_execution,
            CONF_WEB_SEARCH: True,
            CONF_WEB_FETCH: True,
        },
    )
    await hass.async_block_till_done()
    mock_create_stream.return_value = [create_content_block(0, ["Hello"])]

    await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=ENTITY_ID
    )

    tools = mock_create_stream.call_args.kwargs["tools"]
    assert {tool["name"]: tool.get("allowed_callers") for tool in tools} == {
        "web_search": expected_callers,
        "web_fetch": expected_callers,
    }


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_web_search(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test web search."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-sonnet-4-5",
            CONF_WEB_SEARCH: True,
            CONF_WEB_SEARCH_MAX_USES: 5,
            CONF_WEB_SEARCH_USER_LOCATION: True,
            CONF_WEB_SEARCH_CITY: "San Francisco",
            CONF_WEB_SEARCH_REGION: "California",
            CONF_WEB_SEARCH_COUNTRY: "US",
            CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
        },
    )
    await hass.async_block_till_done()

    web_search_results = [
        WebSearchResultBlock(
            type="web_search_result",
            title="Today's News - Example.com",
            url="https://www.example.com/todays-news",
            page_age="2 days ago",
            encrypted_content="ABCDEFG",
        ),
        WebSearchResultBlock(
            type="web_search_result",
            title="Breaking News - NewsSite.com",
            url="https://www.newssite.com/breaking-news",
            page_age=None,
            encrypted_content="ABCDEFG",
        ),
    ]
    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                [
                    "The user is",
                    " asking about today's news, which",
                    " requires current, real-time information",
                    ". This is clearly something that requires recent",
                    " information beyond my knowledge cutoff.",
                    " I should use the web",
                    "_search tool to fin",
                    "d today's news.",
                ],
            ),
            *create_content_block(
                1, ["To get today's news, I'll perform a web search"]
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_12345ABC",
                "web_search",
                ["", '{"que', 'ry"', ": \"today's", ' news"}'],
            ),
            *create_web_search_result_block(3, "srvtoolu_12345ABC", web_search_results),
            # Test interleaved thinking (a thinking content after a tool call):
            *create_thinking_block(
                4,
                ["Great! All clear, let's reply to the user!"],
            ),
            *create_content_block(
                5,
                ["Here's what I found on the web about today's news:\n"],
            ),
            *create_content_block(
                6,
                ["1. "],
            ),
            *create_content_block(
                7,
                ["New Home Assistant release"],
                citations=[
                    CitationsWebSearchResultLocation(
                        type="web_search_result_location",
                        cited_text=(
                            "This release iterates on some of"
                            " the features we introduced in"
                            " the last couple of releases,"
                            " but also..."
                        ),
                        encrypted_index="AAA==",
                        title="Home Assistant Release",
                        url="https://www.example.com/todays-news",
                    )
                ],
            ),
            *create_content_block(8, ["\n2. "]),
            *create_content_block(
                9,
                ["Something incredible happened"],
                citations=[
                    CitationsWebSearchResultLocation(
                        type="web_search_result_location",
                        cited_text=(
                            "Breaking news from around the"
                            " world today includes major"
                            " events in technology, politics,"
                            " and culture..."
                        ),
                        encrypted_index="AQE=",
                        title="Breaking News",
                        url="https://www.newssite.com/breaking-news",
                    ),
                    CitationsWebSearchResultLocation(
                        type="web_search_result_location",
                        cited_text="Well, this happened...",
                        encrypted_index="AgI=",
                        title="Breaking News",
                        url="https://www.newssite.com/breaking-news",
                    ),
                ],
            ),
            *create_content_block(
                10, ["\nThose are the main headlines making news today."]
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "What's on the news today?",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "preamble",
    [
        pytest.param([], id="no-preamble"),
        pytest.param(create_content_block(0, ["Searching"]), id="with-preamble"),
    ],
)
@pytest.mark.parametrize(
    ("final_events", "expected_speech"),
    [
        pytest.param([], "", id="no-final-text"),
        pytest.param(create_content_block(3, [""]), "", id="empty-final-text"),
        pytest.param(
            create_content_block(3, ["Found it"]), "Found it", id="nonempty-final-text"
        ),
    ],
)
async def test_web_search_final_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    preamble: list[RawMessageStreamEvent],
    final_events: list[RawMessageStreamEvent],
    expected_speech: str,
) -> None:
    """Test completed server tool results can be followed by a silent response."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={CONF_WEB_SEARCH: True},
    )
    await hass.async_block_till_done()
    mock_create_stream.return_value = [
        (
            *preamble,
            *create_server_tool_use_block(
                1, "srvtoolu_test", "web_search", ['{"query":"Home Assistant"}']
            ),
            *create_web_search_result_block(
                2,
                "srvtoolu_test",
                [
                    WebSearchResultBlock(
                        type="web_search_result",
                        title="Home Assistant",
                        url="https://www.home-assistant.io/",
                        encrypted_content="test",
                    )
                ],
            ),
            *final_events,
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Search for Home Assistant",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == expected_speech
    assert not result.continue_conversation
    mock_create_stream.assert_awaited_once()
    chat_log = hass.data[conversation.chat_log.DATA_CHAT_LOGS][result.conversation_id]
    assert not chat_log.unresponded_tool_results
    assert isinstance(chat_log.content[-1], conversation.AssistantContent)
    assert chat_log.content[-1].content == expected_speech


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_web_search_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test web search error."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-sonnet-4-5",
            CONF_WEB_SEARCH: True,
            CONF_WEB_SEARCH_MAX_USES: 5,
            CONF_WEB_SEARCH_USER_LOCATION: True,
            CONF_WEB_SEARCH_CITY: "San Francisco",
            CONF_WEB_SEARCH_REGION: "California",
            CONF_WEB_SEARCH_COUNTRY: "US",
            CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
        },
    )
    await hass.async_block_till_done()

    web_search_results = WebSearchToolResultError(
        type="web_search_tool_result_error",
        error_code="too_many_requests",
    )
    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                [
                    "The user is",
                    " asking about today's news, which",
                    " requires current, real-time information",
                    ". This is clearly something that requires recent",
                    " information beyond my knowledge cutoff.",
                    " I should use the web",
                    "_search tool to fin",
                    "d today's news.",
                ],
            ),
            *create_content_block(
                1, ["To get today's news, I'll perform a web search"]
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_12345ABC",
                "web_search",
                ["", '{"que', 'ry"', ": \"today's", ' news"}'],
            ),
            *create_web_search_result_block(3, "srvtoolu_12345ABC", web_search_results),
            *create_content_block(
                4,
                ["I am unable to perform the web search at this time."],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "What's on the news today?",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_web_search_dynamic_filtering(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test web search with dynamic filtering of the results."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_CODE_EXECUTION: True,
            CONF_WEB_SEARCH: True,
            CONF_WEB_SEARCH_MAX_USES: 5,
            CONF_WEB_SEARCH_USER_LOCATION: True,
            CONF_WEB_SEARCH_CITY: "San Francisco",
            CONF_WEB_SEARCH_REGION: "California",
            CONF_WEB_SEARCH_COUNTRY: "US",
            CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
        },
    )
    await hass.async_block_till_done()

    web_search_results = [
        WebSearchResultBlock(
            type="web_search_result",
            title="Press release: Nobel Prize in Chemistry 2025 - Example.com",
            url="https://www.example.com/prizes/chemistry/2025/press-release/",
            page_age=None,
            encrypted_content="ABCDEFG",
        ),
        WebSearchResultBlock(
            type="web_search_result",
            title="Nobel Prize in Chemistry 2025 - NewsSite.com",
            url="https://www.newssite.com/prizes/chemistry/2025/summary/",
            page_age=None,
            encrypted_content="ABCDEFG",
        ),
    ]

    content = EncryptedCodeExecutionResultBlock(
        type="encrypted_code_execution_result",
        content=[],
        encrypted_stdout="EuQJCioIDRgCIiRj",
        return_code=0,
        stderr="",
    )

    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0, ["Let", " me search", " for this", " information.", ""]
            ),
            *create_server_tool_use_block(
                1,
                "srvtoolu_01Qh4oTgPkNfRxjJA3N6jgzT",
                "code_execution",
                [
                    "",
                    '{"code": "\\nimport',
                    " json",
                    "\\nresult",
                    " = await",
                    " web",
                    '_search({\\"',
                    'query\\": \\"Nobel Prize chemistry',
                    " 2025 ",
                    'winner\\"})\\nparsed',
                    " = json.loads(result)",
                    "\\nfor",
                    " r",
                    " in parsed[:",
                    "3",
                    "]:\\n    print(r.",
                    'get(\\"title',
                    '\\", \\"\\"))',
                    '\\n    print(r.get(\\"',
                    "content",
                    '\\", \\"\\")',
                    "[:300",
                    '])\\n    print(\\"---\\")',
                    "\\n",
                    '"}',
                ],
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_016vjte6G4Lj6yzLc2ak1vY4",
                "web_search",
                {"query": "Nobel Prize chemistry 2025 winner"},
                caller=ServerToolCaller20260120(
                    type="code_execution_20260120",
                    tool_id="srvtoolu_01Qh4oTgPkNfRxjJA3N6jgzT",
                ),
            ),
            *create_web_search_result_block(
                3,
                "srvtoolu_016vjte6G4Lj6yzLc2ak1vY4",
                web_search_results,
                caller=ServerToolCaller20260120(
                    type="code_execution_20260120",
                    tool_id="srvtoolu_01Qh4oTgPkNfRxjJA3N6jgzT",
                ),
            ),
            *create_code_execution_result_block(
                4, "srvtoolu_01Qh4oTgPkNfRxjJA3N6jgzT", content
            ),
            *create_content_block(
                5,
                [
                    "The ",
                    "2025 Nobel Prize in Chemistry was",
                    " awarded jointly to **",
                    "Susumu Kitagawa**,",
                    " **",
                    "Richard Robson**, and **Omar",
                    ' M. Yaghi** "',
                    "for the development of metal–organic frameworks",
                    '."',
                ],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Who won the Nobel for Chemistry in 2025?",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_web_search_multiple_text_blocks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
) -> None:
    """Test server-side text blocks are combined into a single assistant response."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_CODE_EXECUTION: True,
            CONF_WEB_SEARCH: True,
        },
    )
    await hass.async_block_till_done()

    expected_speech = (
        "The Pitt season 3 premieres January 7, 2027,"
        " on HBO Max, with new episodes weekly."
    )
    mock_create_stream.return_value = [
        (
            *create_server_tool_use_block(
                0,
                "srvtoolu_test",
                "web_search",
                ['{"query": "The Pitt season 3 premiere"}'],
            ),
            *create_web_search_result_block(
                1,
                "srvtoolu_test",
                [
                    WebSearchResultBlock(
                        type="web_search_result",
                        title="The Pitt",
                        url="https://www.example.com/the-pitt",
                        encrypted_content="test",
                    )
                ],
            ),
            *create_content_block(2, ["The Pitt season ", "3 "]),
            *create_content_block(3, ["premieres January ", "7, 2027"]),
            *create_content_block(
                4,
                [", on HBO Max,"],
                citations=[
                    CitationsWebSearchResultLocation(
                        type="web_search_result_location",
                        cited_text="The Pitt returns on HBO Max",
                        encrypted_index="AAA==",
                        title="The Pitt",
                        url="https://www.example.com/the-pitt",
                    )
                ],
            ),
            *create_content_block(5, [" with new episodes weekly", "."]),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "When does The Pitt season 3 premiere?",
        None,
        Context(),
        agent_id=ENTITY_ID,
    )

    tools = mock_create_stream.call_args.kwargs["tools"]
    assert [tool["type"] for tool in tools] == ["web_search_20260209"]
    assert result.response.speech["plain"]["speech"] == expected_speech
    chat_log = hass.data[conversation.chat_log.DATA_CHAT_LOGS][result.conversation_id]
    assert len(chat_log.content) == 5
    last_content = chat_log.content[-1]
    assert isinstance(last_content, conversation.AssistantContent)
    assert last_content.content == expected_speech
    assert isinstance(last_content.native, ContentDetails)
    citation_details = last_content.native.citation_details
    assert len(citation_details) == 1
    assert citation_details[0].index == 43
    assert citation_details[0].length == 13
    assert len(citation_details[0].citations) == 1


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_bash_code_execution(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test bash code execution."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_CODE_EXECUTION: True,
        },
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        (
            *create_content_block(
                0,
                [
                    "I'll create",
                    " a file with a random number and save",
                    " it to '/",
                    "tmp/number.txt'.",
                ],
            ),
            *create_server_tool_use_block(
                1,
                "srvtoolu_12345ABC",
                "bash_code_execution",
                [
                    "",
                    '{"c',
                    'ommand": "ec',
                    "ho $RA",
                    "NDOM > /",
                    "tmp/",
                    "number.txt &",
                    "& ",
                    "cat /t",
                    "mp/number.",
                    'txt"}',
                ],
            ),
            *create_bash_code_execution_result_block(
                2, "srvtoolu_12345ABC", stdout="3268\n"
            ),
            *create_content_block(
                3,
                [
                    "Done",
                    "! I've created the",
                    " file '/",
                    "tmp/number.txt' with the",
                    " random number 3268.",
                ],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Write a file with a random number and save it to '/tmp/number.txt'",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_bash_code_execution_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test bash code execution with error."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_CODE_EXECUTION: True,
        },
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        (
            *create_content_block(
                0,
                [
                    "I'll create",
                    " a file with a random number and save",
                    " it to '/",
                    "tmp/number.txt'.",
                ],
            ),
            *create_server_tool_use_block(
                1,
                "srvtoolu_12345ABC",
                "bash_code_execution",
                [
                    "",
                    '{"c',
                    'ommand": "ec',
                    "ho $RA",
                    "NDOM > /",
                    "tmp/",
                    "number.txt &",
                    "& ",
                    "cat /t",
                    "mp/number.",
                    'txt"}',
                ],
            ),
            *create_bash_code_execution_result_block(
                2, "srvtoolu_12345ABC", error_code="unavailable"
            ),
            *create_content_block(
                3,
                ["The container", " is currently unavailable."],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Write a file with a random number and save it to '/tmp/number.txt'",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@pytest.mark.parametrize(
    ("args_parts", "content"),
    [
        pytest.param(
            [
                "",
                '{"',
                'command":',
                ' "create"',
                ', "path',
                '": "/tmp/num',
                "ber",
                '.txt"',
                ', "file_text',
                '": "3268"}',
            ],
            TextEditorCodeExecutionCreateResultBlock(
                type="text_editor_code_execution_create_result", is_file_update=False
            ),
            id="create_file",
        ),
        pytest.param(
            [
                "",
                '{"comman',
                'd": "str',
                "_replace",
                '"',
                ', "path":',
                ' "/',
                "tmp/",
                "num",
                "be",
                'r.txt"',
                ', "old_str"',
                ': "3268',
                '"',
                ', "new_str":',
                ' "8623"}',
            ],
            TextEditorCodeExecutionStrReplaceResultBlock(
                type="text_editor_code_execution_str_replace_result",
                lines=[
                    "-3268",
                    "\\ No newline at end of file",
                    "+8623",
                    "\\ No newline at end of file",
                ],
                new_lines=1,
                new_start=1,
                old_lines=1,
                old_start=1,
            ),
            id="replace_text",
        ),
        pytest.param(
            [
                "",
                '{"command',
                '": "view',
                '"',
                ', "path"',
                ': "/tmp/nu',
                'mber.txt"}',
            ],
            TextEditorCodeExecutionViewResultBlock(
                type="text_editor_code_execution_view_result",
                content="8623",
                file_type="text",
                num_lines=1,
                start_line=1,
                total_lines=1,
            ),
            id="view_file",
        ),
        pytest.param(
            [
                "",
                '{"com',
                'mand"',
                ': "view',
                '"',
                ', "',
                'path"',
                ': "/tmp/nu',
                'mber2.txt"}',
            ],
            TextEditorCodeExecutionToolResultError(
                type="text_editor_code_execution_tool_result_error",
                error_code="unavailable",
                error_message=(
                    "Tool response parsing error for view:"
                    " Failed to parse tool response as JSON:"
                    " unexpected character:"
                    " line 1 column 1 (char 0)"
                ),
            ),
            id="tool_error",
        ),
    ],
)
@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_text_editor_code_execution(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
    args_parts: list[str],
    content: TextEditorCodeExecutionToolResultBlockContent,
) -> None:
    """Test text editor code execution."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-opus-4-7",
            CONF_CODE_EXECUTION: True,
        },
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        (
            *create_content_block(0, ["I'll do it", "."]),
            *create_server_tool_use_block(
                1, "srvtoolu_12345ABC", "text_editor_code_execution", args_parts
            ),
            *create_text_editor_code_execution_result_block(
                2, "srvtoolu_12345ABC", content=content
            ),
            *create_content_block(3, ["Done"]),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Do the needful",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_tool_search(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test tool search."""
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, "demo", {})
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
            CONF_TOOL_SEARCH: True,
        },
    )
    await hass.async_block_till_done()

    tool_search_result = ToolSearchToolSearchResultBlock(
        type="tool_search_tool_search_result",
        tool_references=[
            {
                "type": "tool_reference",
                "tool_name": "HassHumidifierSetpoint",
            },
            {
                "type": "tool_reference",
                "tool_name": "HassHumidifierMode",
            },
            {
                "type": "tool_reference",
                "tool_name": "HassClimateSetTemperature",
            },
            {
                "type": "tool_reference",
                "tool_name": "HassFanSetSpeed",
            },
            {
                "type": "tool_reference",
                "tool_name": "HassSetVolume",
            },
        ],
    )

    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                ["I will fetch the available", " tools"],
            ),
            *create_content_block(
                1,
                ["Sure, let me check that for you!"],
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_12345ABC",
                "tool_search_tool_bm25",
                [
                    '{"query": "s',
                    "et humidi",
                    "fier hum",
                    'idity"',
                    ', "limit"',
                    ": 5}",
                ],
            ),
            *create_tool_search_result_block(
                3, "srvtoolu_12345ABC", tool_search_result
            ),
            *create_thinking_block(
                4,
                ["Great! All clear, let's reply to the user!"],
            ),
            *create_content_block(
                5,
                ["Yes, I can!"],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Can you set humidifier setpoint?",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot

    tools = mock_create_stream.call_args.kwargs["tools"]
    assert {
        "type": "tool_search_tool_bm25_20251119",
        "name": "tool_search_tool_bm25",
    } in tools
    for tool in tools:
        if tool["name"] in (
            "intent__HassTurnOn",
            "intent__HassTurnOff",
            "homeassistant__GetLiveContext",
            "tool_search_tool_bm25",
        ):
            assert "defer_loading" not in tool
        else:
            assert tool["defer_loading"] is True


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_tool_search_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test tool_search error."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
            CONF_TOOL_SEARCH: True,
        },
    )
    await hass.async_block_till_done()

    tool_search_result = ToolSearchToolResultError(
        type="tool_search_tool_result_error",
        error_code="too_many_requests",
    )
    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                ["I will fetch the available", " tools"],
            ),
            *create_content_block(
                1,
                ["Sure, let me check that for you!"],
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_12345ABC",
                "tool_search_tool_bm25",
                [
                    '{"query": "s',
                    "et humidi",
                    "fier hum",
                    'idity"',
                    ', "limit"',
                    ": 5}",
                ],
            ),
            *create_tool_search_result_block(
                3, "srvtoolu_12345ABC", tool_search_result
            ),
            *create_content_block(
                4,
                ["I am unable to perform the tool search at this time."],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Do you have a tool to launch a rocket to the moon?",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_web_fetch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test web fetch with interleaved thinking and citation parsing."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CHAT_MODEL: "claude-sonnet-4-6",
            CONF_WEB_FETCH: True,
            CONF_WEB_FETCH_MAX_USES: 5,
        },
    )
    await hass.async_block_till_done()

    web_fetch_result = WebFetchBlock(
        type="web_fetch_result",
        url="https://www.home-assistant.io/latest-release-notes/",
        content=DocumentBlock(
            type="document",
            citations=CitationsConfig(enabled=True),
            source=PlainTextSource(
                type="text",
                data="Home Assistant new version is out!\nMany new features.\n"
                "Anthropic integration now supports web fetch tool.\nEnjoy the release!",
                media_type="text/plain",
            ),
            title="Latest Home Assistant Release Notes",
        ),
        retrieved_at="2025-10-31T12:00:00.637242Z",
    )

    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                ["I will fetch the latest", " release notes"],
            ),
            *create_content_block(
                1,
                ["Sure, let me check that for you!"],
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_12345ABC",
                "web_fetch",
                [
                    '{"url": "https',
                    "://www.home-",
                    "assistant.io/latest",
                    '-release-notes/"}',
                ],
            ),
            *create_web_fetch_result_block(3, "srvtoolu_12345ABC", web_fetch_result),
            *create_thinking_block(
                4,
                ["Great! All clear, let's reply to the user!"],
            ),
            *create_content_block(
                5,
                ["Here's what's great about the new release:\n"],
            ),
            *create_content_block(
                6,
                ["1. Many new features\n2. "],
            ),
            *create_content_block(
                7,
                ["New web fetch tool for Anthropic integration"],
                citations=[
                    CitationCharLocation(
                        type="char_location",
                        document_index=0,
                        document_title="Latest Home Assistant Release Notes",
                        start_char_index=54,
                        end_char_index=104,
                        cited_text="Anthropic integration now supports web fetch tool.",
                    ),
                ],
            ),
            *create_content_block(8, ["\nWhat a release!"]),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "What's new in Home Assistant? Please check on "
        "https://www.home-assistant.io/latest-release-notes/",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    request = mock_create_stream.call_args.kwargs
    assert request["model"] == "claude-sonnet-4-6"
    assert request["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert {
        "name": "web_fetch",
        "type": "web_fetch_20250910",
        "max_uses": 5,
    } in request["tools"]

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_web_fetch_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test web fetch error."""
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={
            CONF_LLM_HASS_API: llm.LLM_API_ASSIST,
            CONF_CODE_EXECUTION: True,
            CONF_CHAT_MODEL: "claude-fable-5",
            CONF_WEB_FETCH: True,
            CONF_WEB_FETCH_MAX_USES: 5,
        },
    )
    await hass.async_block_till_done()

    web_fetch_result = WebFetchToolResultErrorBlock(
        type="web_fetch_tool_result_error",
        error_code="url_not_allowed",
    )
    mock_create_stream.return_value = [
        (
            *create_thinking_block(
                0,
                ["I will fetch the latest", " release notes"],
            ),
            *create_content_block(
                1,
                ["Sure, let me check that for you!"],
            ),
            *create_server_tool_use_block(
                2,
                "srvtoolu_12345ABC",
                "web_fetch",
                [
                    '{"url": "https',
                    "://www.home-",
                    "assistant.io/latest",
                    '-release-notes/"}',
                ],
            ),
            *create_web_fetch_result_block(3, "srvtoolu_12345ABC", web_fetch_result),
            *create_content_block(
                4,
                ["I am unable to perform the web fetch at this time."],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "What's new in Home Assistant?",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )
    # Don't test the prompt because it's not deterministic
    assert chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["messages"] == snapshot


@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_container_reused(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test that container is reused."""
    mock_create_stream.return_value = [
        (
            *create_server_tool_use_block(
                0,
                "srvtoolu_12345ABC",
                "bash_code_execution",
                ['{"command": "echo $RANDOM"}'],
            ),
            *create_bash_code_execution_result_block(
                1, "srvtoolu_12345ABC", stdout="3268\n"
            ),
            *create_content_block(
                2,
                ["3268."],
            ),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Tell me a random number",
        None,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    chat_log = hass.data.get(conversation.chat_log.DATA_CHAT_LOGS).get(
        result.conversation_id
    )

    container_id = chat_log.content[-1].native.container.id
    assert container_id

    mock_create_stream.return_value = [create_content_block(0, ["You are welcome!"])]

    await conversation.async_converse(
        hass,
        "Thank you",
        result.conversation_id,
        Context(),
        agent_id="conversation.claude_conversation",
    )

    assert mock_create_stream.call_args.kwargs["container"] == container_id


def _create_paused_response(
    tool_number: int, container: Container, index: int = 0
) -> list[RawMessageStreamEvent]:
    """Create a response ending with a pending server tool call."""
    return [
        *create_thinking_block(index, ["I will calculate the answer."]),
        *create_server_tool_use_block(
            index + 1,
            f"srvtoolu_{tool_number}",
            "bash_code_execution",
            ['{"command": "echo 42"}'],
        ),
        RawMessageDeltaEvent(
            type="message_delta",
            delta=Delta(stop_reason="pause_turn", container=container),
            usage=MessageDeltaUsage(output_tokens=10),
        ),
        # Usage updates must not erase the preceding stop reason or container.
        RawMessageDeltaEvent(
            type="message_delta",
            delta=Delta(),
            usage=MessageDeltaUsage(output_tokens=11),
        ),
    ]


def _create_paused_responses(
    pause_count: int, container: Container
) -> list[list[RawMessageStreamEvent]]:
    """Complete each preceding server tool before pausing on another one."""
    return [
        _create_paused_response(0, container),
        *[
            [
                *create_bash_code_execution_result_block(
                    0, f"srvtoolu_{tool_number - 1}", stdout="42\n"
                ),
                *_create_paused_response(tool_number, container, index=1),
            ]
            for tool_number in range(1, pause_count)
        ],
    ]


@pytest.mark.usefixtures("mock_config_entry_with_server_tools", "mock_init_component")
@pytest.mark.parametrize(
    "pause_count",
    [
        pytest.param(1, id="one_pause"),
        pytest.param(3, id="multiple_pauses"),
        pytest.param(MAX_TOOL_ITERATIONS - 1, id="complete_on_last_request"),
    ],
)
async def test_resume_pause_turn(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    captured_requests: list[MessageCreateParamsStreaming],
    code_execution_container: Container,
    snapshot: SnapshotAssertion,
    pause_count: int,
) -> None:
    """Resume pending server tools with the existing response and configuration."""
    mock_create_stream.return_value = [
        *_create_paused_responses(pause_count, code_execution_container),
        [
            *create_bash_code_execution_result_block(
                0, f"srvtoolu_{pause_count - 1}", stdout="42\n"
            ),
            *create_content_block(1, ["The answer is 42."]),
        ],
    ]

    result = await conversation.async_converse(
        hass, "Calculate the answer", None, Context(), agent_id=ENTITY_ID
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "The answer is 42."
    assert mock_create_stream.await_count == pause_count + 1
    assert captured_requests[-1]["messages"] == snapshot
    for request in captured_requests[1:]:
        assert request["container"] == code_execution_container.id
        assert request["tools"] == captured_requests[0]["tools"]
        assert request["thinking"] == captured_requests[0]["thinking"]
        assert request["output_config"] == captured_requests[0]["output_config"]


@pytest.mark.usefixtures("mock_config_entry_with_server_tools", "mock_init_component")
@pytest.mark.parametrize(
    "final_tool_arguments",
    [
        pytest.param(['{"command": "echo 42"}'], id="valid_tool_arguments"),
        pytest.param(['{"command":'], id="invalid_tool_arguments"),
    ],
)
async def test_pause_turn_iteration_limit(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    code_execution_container: Container,
    final_tool_arguments: list[str],
) -> None:
    """Report an incomplete response if every allowed request pauses."""
    mock_create_stream.return_value = [
        *_create_paused_responses(MAX_TOOL_ITERATIONS - 1, code_execution_container),
        [
            *create_bash_code_execution_result_block(
                0, f"srvtoolu_{MAX_TOOL_ITERATIONS - 2}", stdout="42\n"
            ),
            *create_server_tool_use_block(
                1, "srvtoolu_final", "bash_code_execution", final_tool_arguments
            ),
            RawMessageDeltaEvent(
                type="message_delta",
                delta=Delta(
                    stop_reason="pause_turn", container=code_execution_container
                ),
                usage=MessageDeltaUsage(output_tokens=10),
            ),
        ],
    ]

    result = await conversation.async_converse(
        hass, "Calculate the answer", None, Context(), agent_id=ENTITY_ID
    )

    assert mock_create_stream.await_count == MAX_TOOL_ITERATIONS
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.error_code == "unknown"
    assert result.response.speech["plain"]["speech"] == (
        "Claude could not complete the response within the allowed number of requests"
    )


@pytest.mark.usefixtures("mock_config_entry_with_server_tools", "mock_init_component")
async def test_pause_turn_followed_by_local_tool(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    captured_requests: list[MessageCreateParamsStreaming],
    code_execution_container: Container,
) -> None:
    """Continue processing local tools after resuming a paused server tool."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")
    mock_create_stream.return_value = [
        _create_paused_response(0, code_execution_container),
        [
            *create_bash_code_execution_result_block(0, "srvtoolu_0", stdout="42\n"),
            *create_tool_use_block(1, "toolu_local", "test_tool", ["{}"]),
        ],
        create_content_block(0, ["The answer is 42."]),
    ]

    with patch(
        "homeassistant.components.llm.async_get_tools",
        return_value=LLMTools(tools=[mock_tool]),
    ):
        result = await conversation.async_converse(
            hass, "Calculate the answer", None, Context(), agent_id=ENTITY_ID
        )

    assert result.response.speech["plain"]["speech"] == "The answer is 42."
    assert mock_create_stream.await_count == 3
    mock_tool.async_call.assert_awaited_once()
    assert list(captured_requests[2]["messages"])[-1] == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_local",
                "content": '"Test response"',
                "is_error": False,
            }
        ],
    }


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
            ],
            id="system_only",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent("What shape is a donut?"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="A donut is a torus.",
                ),
            ],
            id="single_exchange",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent("What shape is a donut?"),
                conversation.chat_log.UserContent("Can you tell me?"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="A donut is a torus.",
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Hope this helps.",
                ),
            ],
            id="two_consecutive_messages",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent("What shape is a donut?"),
                conversation.chat_log.UserContent("Can you tell me?"),
                conversation.chat_log.UserContent("Please?"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="A donut is a torus.",
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Hope this helps.",
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="You are welcome.",
                ),
            ],
            id="three_consecutive_messages",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent(
                    "Turn off the lights and make me coffee"
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Sure.",
                    tool_calls=[
                        llm.ToolInput(
                            id="mock-tool-call-id",
                            tool_name="HassTurnOff",
                            tool_args={"domain": "light"},
                        ),
                        llm.ToolInput(
                            id="mock-tool-call-id-2",
                            tool_name="MakeCoffee",
                            tool_args={},
                        ),
                    ],
                ),
                conversation.chat_log.UserContent("Thank you"),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="mock-tool-call-id",
                    tool_name="HassTurnOff",
                    result=llm.ToolResult(
                        data={"success": True, "response": "Lights are off."}
                    ),
                ),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="mock-tool-call-id-2",
                    tool_name="MakeCoffee",
                    result=llm.ToolResult(
                        data={"success": False, "response": "Not enough milk."}
                    ),
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Should I add milk to the shopping list?",
                ),
            ],
            id="tool_results",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent("What's on the news today?"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="To get today's news, I'll perform a web search",
                    thinking_content=(
                        "The user is asking about today's news,"
                        " which requires current, real-time"
                        " information. This is clearly something"
                        " that requires recent information beyond"
                        " my knowledge cutoff. I should use the"
                        " web_search tool to find today's news."
                    ),
                    native=ContentDetails(thinking_signature="ErU/V+ayA=="),
                    tool_calls=[
                        llm.ToolInput(
                            id="srvtoolu_12345ABC",
                            tool_name="web_search",
                            tool_args={"query": "today's news"},
                            external=True,
                        ),
                    ],
                ),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="srvtoolu_12345ABC",
                    tool_name="web_search",
                    result=llm.ToolResult(
                        data={
                            "content": [
                                {
                                    "type": "web_search_result",
                                    "title": "Today's News - Example.com",
                                    "url": "https://www.example.com/todays-news",
                                    "page_age": "2 days ago",
                                    "encrypted_content": "ABCDEFG",
                                },
                                {
                                    "type": "web_search_result",
                                    "title": "Breaking News - NewsSite.com",
                                    "url": "https://www.newssite.com/breaking-news",
                                    "page_age": None,
                                    "encrypted_content": "ABCDEFG",
                                },
                            ]
                        }
                    ),
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Here's what I found on the web about today's news:\n"
                    "1. New Home Assistant release\n"
                    "2. Something incredible happened\n"
                    "Those are the main headlines making news today.",
                    native=ContentDetails(
                        citation_details=[
                            CitationDetails(
                                index=54,
                                length=26,
                                citations=[
                                    {
                                        "type": "web_search_result_location",
                                        "cited_text": (
                                            "This release iterates on some of"
                                            " the features we introduced in"
                                            " the last couple of releases,"
                                            " but also..."
                                        ),
                                        "encrypted_index": "AAA==",
                                        "title": "Home Assistant Release",
                                        "url": "https://www.example.com/todays-news",
                                    },
                                ],
                            ),
                            CitationDetails(
                                index=84,
                                length=29,
                                citations=[
                                    {
                                        "type": "web_search_result_location",
                                        "cited_text": (
                                            "Breaking news from around the"
                                            " world today includes major"
                                            " events in technology, politics,"
                                            " and culture..."
                                        ),
                                        "encrypted_index": "AQE=",
                                        "title": "Breaking News",
                                        "url": "https://www.newssite.com/breaking-news",
                                    },
                                    {
                                        "type": "web_search_result_location",
                                        "cited_text": "Well, this happened...",
                                        "encrypted_index": "AgI=",
                                        "title": "Breaking News",
                                        "url": "https://www.newssite.com/breaking-news",
                                    },
                                ],
                            ),
                        ],
                    ),
                ),
            ],
            id="web_search_citations",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent("What's new in Home Assistant?"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Sure, let me check that for you!",
                    thinking_content="I need to use the web_fetch tool to fetch the latest release notes from the Home Assistant website.",
                    native=ContentDetails(thinking_signature="ErU/V+ayA=="),
                    tool_calls=[
                        llm.ToolInput(
                            id="srvtoolu_12345ABC",
                            tool_name="web_fetch",
                            tool_args={
                                "url": "https://www.home-assistant.io/latest-release-notes/"
                            },
                            external=True,
                        ),
                    ],
                ),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="srvtoolu_12345ABC",
                    tool_name="web_fetch",
                    result=llm.ToolResult(
                        data={
                            "type": "web_fetch_result",
                            "url": "https://www.home-assistant.io/latest-release-notes/",
                            "content": {
                                "type": "document",
                                "source": {
                                    "type": "text",
                                    "media_type": "text/plain",
                                    "data": "Home Assistant new version is out!\nMany new features.\nAnthropic integration now supports web fetch tool.\nEnjoy the release!",
                                },
                                "title": "Latest Home Assistant Release Notes",
                                "citations": {"enabled": True},
                            },
                            "retrieved_at": "2026-04-04T10:30:00Z",
                        }
                    ),
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Here's what's great about the new release:\n"
                    "1. Lots of new features\n"
                    "2. New web fetch tool for Anthropic integration\n"
                    "Enjoy!",
                    native=ContentDetails(
                        citation_details=[
                            CitationDetails(
                                index=70,
                                length=44,
                                citations=[
                                    {
                                        "type": "char_location",
                                        "cited_text": "Anthropic integration now supports web fetch tool.",
                                        "document_index": 0,
                                        "document_title": "Latest Home Assistant Release Notes",
                                        "start_char_index": 56,
                                        "end_char_index": 105,
                                    },
                                ],
                            ),
                        ],
                    ),
                ),
            ],
            id="web_fetch_citations",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent("You are a helpful assistant."),
                conversation.chat_log.UserContent("What time is it?"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="Let me check the time for you.",
                    tool_calls=[
                        llm.ToolInput(
                            id="mock-tool-call-id",
                            tool_name="GetCurrentTime",
                            tool_args={},
                        ),
                    ],
                ),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="mock-tool-call-id",
                    tool_name="GetCurrentTime",
                    result=llm.ToolResult(
                        data={
                            "speech_slots": {"time": dt.time(14, 30, 0)},
                            "message": "Current time retrieved",
                        }
                    ),
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="It is currently 2:30 PM.",
                ),
            ],
            id="time_in_tool_result",
        ),
        pytest.param(
            [
                conversation.chat_log.SystemContent(
                    "You are a voice assistant for Home Assistant."
                ),
                conversation.chat_log.UserContent("Set humidity to 50%"),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    thinking_content="Let me search for a tool to set humidity.",
                    tool_calls=[
                        llm.ToolInput(
                            tool_name="tool_search_tool_bm25",
                            tool_args={"query": "set humidity humidifier"},
                            id="srvtoolu_015vXmtZNASLa7n9RsoDfcBC",
                            external=True,
                        )
                    ],
                    native=ContentDetails(thinking_signature="EuQBClkIDBE="),
                ),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="srvtoolu_015vXmtZNASLa7n9RsoDfcBC",
                    tool_name="tool_search",
                    result=llm.ToolResult(
                        data={
                            "tool_references": [
                                {
                                    "tool_name": "HassHumidifierSetpoint",
                                    "type": "tool_reference",
                                },
                                {
                                    "tool_name": "HassHumidifierMode",
                                    "type": "tool_reference",
                                },
                                {
                                    "tool_name": "HassClimateSetTemperature",
                                    "type": "tool_reference",
                                },
                                {
                                    "tool_name": "HassFanSetSpeed",
                                    "type": "tool_reference",
                                },
                                {
                                    "tool_name": "HassSetVolume",
                                    "type": "tool_reference",
                                },
                            ],
                            "type": "tool_search_tool_search_result",
                        }
                    ),
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    tool_calls=[
                        llm.ToolInput(
                            tool_name="HassHumidifierSetpoint",
                            tool_args={"name": "Hygrostat", "humidity": 50},
                            id="toolu_01KNRWb3ZFufCa7WXtzCakhc",
                            external=False,
                        )
                    ],
                ),
                conversation.chat_log.ToolResultContent(
                    agent_id="conversation.claude_conversation",
                    tool_call_id="toolu_01KNRWb3ZFufCa7WXtzCakhc",
                    tool_name="HassHumidifierSetpoint",
                    result=llm.ToolResult(
                        data={
                            "speech": {
                                "plain": {
                                    "speech": "The Hygrostat is set to 50%",
                                    "extra_data": None,
                                }
                            },
                            "response_type": "action_done",
                            "data": {"success": [], "failed": []},
                        }
                    ),
                ),
                conversation.chat_log.AssistantContent(
                    agent_id="conversation.claude_conversation",
                    content="The Hygrostat humidity has been set to **50%**. ✅",
                ),
            ],
            id="tool_search_results",
        ),
    ],
)
@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_history_conversion(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
    content: list[conversation.chat_log.Content],
) -> None:
    """Test conversion of chat_log entries into API parameters."""
    conversation_id = "conversation_id"
    mock_create_stream.return_value = [create_content_block(0, ["Yes, I am sure!"])]
    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        chat_log.content = content

        await conversation.async_converse(
            hass,
            "Are you sure?",
            conversation_id,
            Context(),
            agent_id="conversation.claude_conversation",
        )

        assert mock_create_stream.mock_calls[0][2]["messages"] == snapshot


@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_history_conversion_skips_whitespace_content(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
) -> None:
    """Test that whitespace-only chat log content is not sent to the API.

    The API rejects text content blocks that contain only whitespace, and a
    single such entry in a reused chat session would fail every following turn.
    """
    conversation_id = "conversation_id"
    mock_create_stream.return_value = [create_content_block(0, ["Yes, I am sure!"])]
    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        conversation.async_get_chat_log(hass, session) as chat_log,
    ):
        chat_log.content = [
            conversation.chat_log.SystemContent("You are a helpful assistant."),
            conversation.chat_log.UserContent("What shape is a donut?"),
            conversation.chat_log.AssistantContent(
                agent_id="conversation.claude_conversation", content="\n"
            ),
            conversation.chat_log.UserContent(" "),
            conversation.chat_log.AssistantContent(
                agent_id="conversation.claude_conversation", content="Round."
            ),
        ]

        await conversation.async_converse(
            hass,
            "Are you sure?",
            conversation_id,
            Context(),
            agent_id="conversation.claude_conversation",
        )

    assert mock_create_stream.mock_calls[0][2]["messages"] == [
        {"role": "user", "content": "What shape is a donut?"},
        {"role": "assistant", "content": "Round."},
        {"role": "user", "content": "Are you sure?"},
        {"role": "assistant", "content": "Yes, I am sure!"},
    ]


def test_convert_content_whitespace_with_attachments() -> None:
    """Test conversion of whitespace-only user content carrying attachments.

    Attachments are only appended to the last message afterwards, so an empty
    user message is only created when the content is the last entry; earlier
    whitespace-only entries are dropped even if they carry attachments.
    """
    attachment = conversation.chat_log.Attachment(
        media_content_id="media-source://media/doorbell_snapshot.jpg",
        mime_type="image/jpg",
        path=Path("doorbell_snapshot.jpg"),
    )

    # Not the last entry: dropped, surrounding user messages are combined
    messages, _ = _convert_content(
        [
            conversation.chat_log.UserContent("Take a look"),
            conversation.chat_log.UserContent(" ", attachments=[attachment]),
            conversation.chat_log.UserContent("What do you see?"),
        ]
    )
    assert messages == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Take a look"},
                {"type": "text", "text": "What do you see?"},
            ],
        },
    ]

    # Last entry preceded by a user message: no text block is added, the
    # attachments are appended to the preceding message afterwards
    messages, _ = _convert_content(
        [
            conversation.chat_log.UserContent("Take a look"),
            conversation.chat_log.UserContent(" ", attachments=[attachment]),
        ]
    )
    assert messages == [
        {"role": "user", "content": "Take a look"},
    ]

    # Last entry with no preceding user message: an empty message is created
    # for the attachments to be appended to afterwards
    messages, _ = _convert_content(
        [
            conversation.chat_log.UserContent(" ", attachments=[attachment]),
        ]
    )
    assert messages == [
        {"role": "user", "content": []},
    ]
