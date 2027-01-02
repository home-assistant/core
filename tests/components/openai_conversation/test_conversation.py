"""Tests for the OpenAI integration."""

import datetime as dt
from typing import Literal
from unittest.mock import AsyncMock

from freezegun import freeze_time
import httpx2
from openai import AuthenticationError, RateLimitError
from openai.types.responses import (
    ResponseError,
    ResponseErrorEvent,
    ResponseStreamEvent,
    ResponseUsage,
)
from openai.types.responses.response import IncompleteDetails
from openai.types.responses.response_usage import (
    InputTokensDetails,
    OutputTokensDetails,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.conversation import trace
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.intent import async_register_timer_handler
from homeassistant.components.openai_conversation.const import (
    CONF_CHAT_MODEL,
    CONF_CODE_INTERPRETER,
    CONF_PRO_MODE,
    CONF_REASONING_EFFORT,
    CONF_REASONING_SUMMARY,
    CONF_SERVICE_TIER,
    CONF_STORE_RESPONSES,
    CONF_TEMPERATURE,
    CONF_TOP_P,
    CONF_VERBOSITY,
    CONF_WEB_SEARCH,
    CONF_WEB_SEARCH_CITY,
    CONF_WEB_SEARCH_CONTEXT_SIZE,
    CONF_WEB_SEARCH_COUNTRY,
    CONF_WEB_SEARCH_INLINE_CITATIONS,
    CONF_WEB_SEARCH_REGION,
    CONF_WEB_SEARCH_TIMEZONE,
    CONF_WEB_SEARCH_USER_LOCATION,
)
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.llm import ToolInput, ToolResult
from homeassistant.setup import async_setup_component

from . import (
    create_code_interpreter_item,
    create_function_tool_call_item,
    create_message_item,
    create_reasoning_item,
    create_web_search_item,
)

from tests.components.conversation import (
    MockChatLog,
    mock_chat_log,  # noqa: F401
)


async def test_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_init_component,
) -> None:
    """Test entity properties."""
    state = hass.states.get("conversation.openai_conversation")
    assert state
    assert state.attributes["supported_features"] == 0

    hass.config_entries.async_update_subentry(
        mock_config_entry,
        next(iter(mock_config_entry.subentries.values())),
        data={CONF_LLM_HASS_API: "assist"},
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    state = hass.states.get("conversation.openai_conversation")
    assert state
    assert (
        state.attributes["supported_features"]
        == conversation.ConversationEntityFeature.CONTROL
    )


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (
            RateLimitError(
                response=httpx2.Response(
                    429,
                    request=httpx2.Request(
                        "POST", "https://api.openai.com/v1/responses"
                    ),
                ),
                body=None,
                message="Rate limit exceeded",
            ),
            "Rate limited or insufficient funds",
        ),
        (
            AuthenticationError(
                response=httpx2.Response(
                    401,
                    request=httpx2.Request(
                        "POST", "https://api.openai.com/v1/responses"
                    ),
                ),
                body=None,
                message="Invalid API key",
            ),
            "Error talking to OpenAI",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_error_handling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    exception: RateLimitError | AuthenticationError,
    message: str,
) -> None:
    """Test that we handle errors when calling completion API."""
    mock_create_stream.return_value = [exception]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=mock_config_entry.entry_id
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR, result
    assert result.response.speech["plain"]["speech"] == message, result.response.speech


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        (
            "max_output_tokens",
            "max output tokens reached",
        ),
        (
            "content_filter",
            "content filter triggered",
        ),
        (
            None,
            "unknown reason",
        ),
    ],
)
async def test_incomplete_response(
    hass: HomeAssistant,
    mock_config_entry_with_assist: MockConfigEntry,
    mock_init_component,
    mock_create_stream: AsyncMock,
    reason: str,
    message: str,
) -> None:
    """Test handling early model stop."""
    # Incomplete details received after some content is generated
    mock_create_stream.return_value = [
        (
            # Start message
            *create_message_item(
                id="msg_A",
                text=["Once upon", " a time, ", "there was "],
                output_index=0,
            ),
            # Length limit or content filter
            IncompleteDetails(reason=reason),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Please tell me a big story",
        "mock-conversation-id",
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR, result
    assert (
        result.response.speech["plain"]["speech"]
        == f"OpenAI response incomplete: {message}"
    ), result.response.speech

    # Incomplete details received before any content is generated
    mock_create_stream.return_value = [
        (
            # Start generating response
            *create_reasoning_item(id="rs_A", output_index=0),
            # Length limit or content filter
            IncompleteDetails(reason=reason),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "please tell me a big story",
        "mock-conversation-id",
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR, result
    assert (
        result.response.speech["plain"]["speech"]
        == f"OpenAI response incomplete: {message}"
    ), result.response.speech


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            ResponseError(code="rate_limit_exceeded", message="Rate limit exceeded"),
            "OpenAI response failed: Rate limit exceeded",
        ),
        (
            ResponseErrorEvent(type="error", message="Some error", sequence_number=0),
            "OpenAI response error: Some error",
        ),
    ],
)
async def test_failed_response(
    hass: HomeAssistant,
    mock_config_entry_with_assist: MockConfigEntry,
    mock_init_component,
    mock_create_stream: AsyncMock,
    error: ResponseError | ResponseErrorEvent,
    message: str,
) -> None:
    """Test handling failed and error responses."""
    mock_create_stream.return_value = [(error,)]

    result = await conversation.async_converse(
        hass,
        "next natural number please",
        "mock-conversation-id",
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR, result
    assert result.response.speech["plain"]["speech"] == message, result.response.speech


async def test_conversation_agent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_init_component,
) -> None:
    """Test OpenAIAgent."""
    agent = conversation.get_agent_manager(hass).async_get_agent(
        mock_config_entry.entry_id
    )
    assert agent.supported_languages == "*"


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
async def test_function_call(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    snapshot: SnapshotAssertion,
) -> None:
    """Test function call from the assistant."""

    # Add some pre-existing content from conversation.default_agent
    mock_chat_log.async_add_user_content(
        conversation.UserContent(content="What time is it?")
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        conversation.AssistantContent(
            agent_id="conversation.openai_conversation",
            tool_calls=[
                ToolInput(
                    tool_name="HassGetCurrentTime",
                    tool_args={},
                    id="mock-tool-call-id",
                    external=True,
                )
            ],
        )
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        conversation.ToolResultContent(
            agent_id="conversation.openai_conversation",
            tool_call_id="mock-tool-call-id",
            tool_name="HassGetCurrentTime",
            result=ToolResult(
                data={
                    "speech": {"plain": {"speech": "12:00 PM", "extra_data": None}},
                    "response_type": "action_done",
                    "speech_slots": {"time": dt.time(12, 0, 0, 0)},
                    "data": {"success": [], "failed": []},
                }
            ),
        )
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        conversation.AssistantContent(
            agent_id="conversation.openai_conversation",
            content="12:00 PM",
        )
    )

    mock_create_stream.return_value = [
        # Initial conversation
        (
            # Wait for the model to think
            *create_reasoning_item(
                id="rs_A",
                output_index=0,
                reasoning_summary=[["Thinking"], ["Thinking ", "more"]],
            ),
            # First tool call
            *create_function_tool_call_item(
                id="fc_1",
                arguments=['{"para', 'm1":"call1"}'],
                call_id="call_call_1",
                name="test_tool",
                output_index=1,
            ),
            # Second tool call
            *create_function_tool_call_item(
                id="fc_2",
                arguments='{"param1":"call2"}',
                call_id="call_call_2",
                name="test_tool",
                output_index=2,
            ),
        ),
        # Response after tool responses
        create_message_item(id="msg_A", text="Cool", output_index=0),
    ]
    mock_chat_log.mock_tool_results(
        {
            "call_call_1": "value1",
            "call_call_2": "value2",
        }
    )

    result = await conversation.async_converse(
        hass,
        "Please call the test function",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    # Don't test the prompt, as it's not deterministic
    assert mock_chat_log.content[1:] == snapshot
    assert mock_create_stream.call_args.kwargs["input"][1:] == snapshot


@freeze_time("2025-10-31 18:00:00")
async def test_function_call_without_reasoning(
    hass: HomeAssistant,
    mock_config_entry_with_assist: MockConfigEntry,
    mock_init_component,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    snapshot: SnapshotAssertion,
) -> None:
    """Test function call from the assistant."""
    mock_create_stream.return_value = [
        # Initial conversation
        (
            *create_function_tool_call_item(
                id="fc_1",
                arguments=['{"para', 'm1":"call1"}'],
                call_id="call_call_1",
                name="test_tool",
                output_index=1,
            ),
        ),
        # Response after tool responses
        create_message_item(id="msg_A", text="Cool", output_index=0),
    ]
    mock_chat_log.mock_tool_results(
        {
            "call_call_1": "value1",
        }
    )

    result = await conversation.async_converse(
        hass,
        "Please call the test function",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    # Don't test the prompt, as it's not deterministic
    assert mock_chat_log.content[1:] == snapshot


@freeze_time("2025-10-31 18:00:00")
@pytest.mark.usefixtures("mock_config_entry_with_assist", "mock_init_component")
@pytest.mark.parametrize(
    "text",
    [pytest.param("", id="empty-delta"), pytest.param([], id="no-text-deltas")],
)
async def test_function_call_with_silent_response(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    snapshot: SnapshotAssertion,
    text: str | list[str],
) -> None:
    """Test a completed empty response acknowledges tool results without retries."""
    mock_create_stream.return_value = [
        create_function_tool_call_item(
            id="fc_1",
            arguments=['{"param1":"call1"}'],
            call_id="call_call_1",
            name="test_tool",
            output_index=0,
        ),
        create_message_item(id="msg_A", text=text, output_index=0),
    ]
    mock_chat_log.mock_tool_results({"call_call_1": "value1"})

    result = await conversation.async_converse(
        hass,
        "Please call the test function silently",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == ""
    assert not result.continue_conversation
    assert mock_create_stream.await_count == 2
    assert not mock_chat_log.unresponded_tool_results
    assert mock_chat_log.content[1:] == snapshot


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    ("events", "speech"),
    [
        pytest.param([], "Unable to get response", id="missing-message"),
        pytest.param(
            [
                *create_message_item(id="msg_A", text=[], output_index=0),
                IncompleteDetails(reason="max_output_tokens"),
            ],
            "OpenAI response incomplete: max output tokens reached",
            id="incomplete-empty-response",
        ),
    ],
)
async def test_missing_or_incomplete_empty_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    events: list[ResponseStreamEvent | IncompleteDetails],
    speech: str,
) -> None:
    """Test absent and incomplete responses are not treated as silent success."""
    mock_create_stream.return_value = [events]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=mock_config_entry.entry_id
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == speech
    assert mock_create_stream.await_count == 1


@freeze_time("2025-10-31 18:00:00")
@pytest.mark.usefixtures("mock_init_component")
async def test_reasoning_summary_off_omits_summary_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Test that reasoning summary 'off' omits the summary key from the API call."""
    conversation_subentry = next(
        subentry
        for subentry in mock_config_entry.subentries.values()
        if subentry.subentry_type == "conversation"
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        conversation_subentry,
        data={
            CONF_CHAT_MODEL: "gpt-6-luna",
            CONF_REASONING_SUMMARY: "off",
        },
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        create_message_item(id="msg_A", text="Hello", output_index=0),
    ]

    await conversation.async_converse(
        hass,
        "Hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    reasoning = mock_create_stream.call_args.kwargs["reasoning"]
    assert "summary" not in reasoning


@pytest.mark.parametrize(
    ("description", "messages"),
    [
        (
            "Test function call started with missing arguments",
            (
                *create_function_tool_call_item(
                    id="fc_1",
                    arguments=[],
                    call_id="call_call_1",
                    name="test_tool",
                    output_index=0,
                ),
                *create_message_item(id="msg_A", text="Cool", output_index=1),
            ),
        ),
        (
            "Test invalid JSON",
            (
                *create_function_tool_call_item(
                    id="fc_1",
                    arguments=['{"para'],
                    call_id="call_call_1",
                    name="test_tool",
                    output_index=0,
                ),
                *create_message_item(id="msg_A", text="Cool", output_index=1),
            ),
        ),
    ],
)
async def test_function_call_invalid(
    hass: HomeAssistant,
    mock_config_entry_with_assist: MockConfigEntry,
    mock_init_component,
    mock_create_stream: AsyncMock,
    description: str,
    messages: tuple[ResponseStreamEvent],
) -> None:
    """Test function call containing invalid data."""
    mock_create_stream.return_value = [messages]

    with pytest.raises(ValueError):
        await conversation.async_converse(
            hass,
            "Please call the test function",
            "mock-conversation-id",
            Context(),
            agent_id="conversation.openai_conversation",
        )


async def test_assist_api_tools_conversion(
    hass: HomeAssistant,
    mock_config_entry_with_assist: MockConfigEntry,
    mock_init_component,
    mock_create_stream,
) -> None:
    """Test that we are able to convert actual tools from Assist API."""
    for domain in (
        "calendar",
        "climate",
        "cover",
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

    mock_create_stream.return_value = [
        create_message_item(id="msg_A", text="Cool", output_index=0)
    ]

    await conversation.async_converse(
        hass,
        "hello",
        None,
        Context(),
        agent_id="conversation.openai_conversation",
        device_id="test_device",
    )

    tools = mock_create_stream.mock_calls[0][2]["tools"]
    assert tools

    for tool in tools:
        msg = (
            f"Invalid schema for function '{tool['name']}': schema must have type "
            "'object' and not have 'oneOf'/'anyOf'/'allOf'/"
            "'enum'/'not' at the top level."
        )
        assert tool["parameters"]["type"] == "object", msg
        for key in ("oneOf", "anyOf", "allOf", "enum", "not"):
            assert key not in tool["parameters"], msg


@pytest.mark.parametrize(
    "expected_store",
    [
        False,
        True,
    ],
)
async def test_store_responses_forwarded_for_conversation_agent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_init_component,
    mock_create_stream: AsyncMock,
    expected_store: bool,
) -> None:
    """Test store_responses is forwarded for the conversation agent."""
    subentry = next(
        entry
        for entry in mock_config_entry.subentries.values()
        if entry.subentry_type == "conversation"
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_STORE_RESPONSES: expected_store},
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    mock_create_stream.return_value = [
        create_message_item(id="msg_A", text="Hello!", output_index=0)
    ]

    result = await conversation.async_converse(
        hass, "hello", None, Context(), agent_id=mock_config_entry.entry_id
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert mock_create_stream.call_args is not None
    assert mock_create_stream.call_args.kwargs["store"] is expected_store


@pytest.mark.parametrize("inline_citations", [True, False])
async def test_web_search(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_init_component,
    mock_create_stream,
    mock_chat_log: MockChatLog,  # noqa: F811
    snapshot: SnapshotAssertion,
    inline_citations: bool,
) -> None:
    """Test web_search_tool."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_WEB_SEARCH: True,
            CONF_WEB_SEARCH_CONTEXT_SIZE: "low",
            CONF_WEB_SEARCH_USER_LOCATION: True,
            CONF_WEB_SEARCH_CITY: "San Francisco",
            CONF_WEB_SEARCH_COUNTRY: "US",
            CONF_WEB_SEARCH_REGION: "California",
            CONF_WEB_SEARCH_TIMEZONE: "America/Los_Angeles",
            CONF_WEB_SEARCH_INLINE_CITATIONS: inline_citations,
        },
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    message = [
        "Home Assistant now supports ",
        "ChatGPT Search in Assist",
        " ([release notes](https://www.home-assistant.io/blog/categories/release-notes/)",
        ").",
    ]
    mock_create_stream.return_value = [
        # Initial conversation
        (
            *create_web_search_item(id="ws_A", output_index=0),
            *create_message_item(id="msg_A", text=message, output_index=1),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "What's on the latest news?",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert mock_create_stream.mock_calls[0][2]["tools"] == [
        {
            "type": "web_search",
            "search_context_size": "low",
            "user_location": {
                "type": "approximate",
                "city": "San Francisco",
                "region": "California",
                "country": "US",
                "timezone": "America/Los_Angeles",
            },
        }
    ]
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE

    # Test follow-up message in multi-turn conversation
    mock_create_stream.return_value = [
        (*create_message_item(id="msg_B", text="You are welcome!", output_index=1),)
    ]

    result = await conversation.async_converse(
        hass,
        "Thank you!",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert (
        isinstance(mock_create_stream.mock_calls[0][2]["input"][0]["content"], list)
        and "do not include source citations"
        in mock_create_stream.mock_calls[0][2]["input"][0]["content"][1]["text"]
    ) is not inline_citations
    assert mock_create_stream.mock_calls[1][2]["input"][1:] == snapshot


@pytest.mark.usefixtures("mock_init_component")
async def test_web_search_remove_citations_gpt5(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Test that citations are stripped for GPT-5 models with inline_citations disabled."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_CHAT_MODEL: "gpt-5.4-mini",
            CONF_WEB_SEARCH: True,
            CONF_WEB_SEARCH_INLINE_CITATIONS: False,
        },
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    message = [
        "The match ended 0-2",
        " ([legaseriea.it](https://www.legaseriea.it/))",
        ".",
    ]
    mock_create_stream.return_value = [
        (
            *create_web_search_item(id="ws_A", output_index=0),
            *create_message_item(id="msg_A", text=message, output_index=1),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "What was the score?",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    # Citation should be stripped from the response
    assert result.response.speech["plain"]["speech"] == "The match ended 0-2."


@pytest.mark.usefixtures("mock_init_component")
@pytest.mark.parametrize(
    "status",
    [
        pytest.param("completed", id="completed"),
        pytest.param("incomplete", id="incomplete"),
        pytest.param("failed", id="failed"),
    ],
)
async def test_code_interpreter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    snapshot: SnapshotAssertion,
    status: Literal["completed", "incomplete", "failed"],
) -> None:
    """Test code_interpreter tool."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_CODE_INTERPRETER: True,
        },
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    message = (
        "I’ve calculated it with Python: the square root of"
        " 55555 is approximately 235.70108188126758."
    )
    mock_create_stream.return_value = [
        (
            *create_code_interpreter_item(
                id="ci_A",
                code=["import", " math", "\n", "math", ".sqrt", "(", "555", "55", ")"],
                logs="235.70108188126758\n",
                output_index=0,
                status=status,
            ),
            *create_message_item(id="msg_A", text=message, output_index=1),
        )
    ]

    result = await conversation.async_converse(
        hass,
        "Please use the python tool to calculate square root of 55555",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert mock_create_stream.mock_calls[0][2]["tools"] == [
        {"type": "code_interpreter", "container": {"type": "auto"}}
    ]
    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == message, result.response.speech

    assistant_content = mock_chat_log.content[2]
    assert isinstance(assistant_content, conversation.AssistantContent)
    assert assistant_content.tool_calls
    assert assistant_content.tool_calls[0].tool_args == {
        "code": "import math\nmath.sqrt(55555)"
    }
    tool_result = mock_chat_log.content[3]
    assert isinstance(tool_result, conversation.ToolResultContent)
    assert tool_result.result.data["container_id"] == "cntr_A"

    # Test follow-up message in multi-turn conversation
    mock_create_stream.return_value = [
        (*create_message_item(id="msg_B", text="You are welcome!", output_index=1),)
    ]

    result = await conversation.async_converse(
        hass,
        "Thank you!",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert mock_create_stream.mock_calls[1][2]["input"][1:] == snapshot
    assert mock_create_stream.mock_calls[1][2]["tools"] == [
        {"type": "code_interpreter", "container": {"type": "auto"}}
    ]
    assert mock_create_stream.mock_calls[1][2]["input"][2]["status"] == status


@pytest.mark.parametrize(
    ("mock_conversation_subentry_data", "message", "body", "fallback_tier"),
    [
        pytest.param(
            {CONF_SERVICE_TIER: "flex"},
            "Resource Unavailable",
            None,
            "default",
            id="flex",
        ),
        pytest.param(
            {CONF_CHAT_MODEL: "gpt-6-astra", CONF_SERVICE_TIER: "ultrafast"},
            "Rate limit reached for tokens per minute",
            {"type": "tokens", "code": "rate_limit_exceeded"},
            "priority",
            id="ultrafast",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_service_tier_retry(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    mock_conversation_subentry_data: dict[str, str],
    message: str,
    body: dict[str, str] | None,
    fallback_tier: str,
) -> None:
    """Test retrying on the fallback tier when the configured tier is rate limited."""
    mock_create_stream.return_value = [
        RateLimitError(
            response=httpx2.Response(
                status_code=429,
                request=httpx2.Request("POST", "https://api.openai.com/v1/responses"),
            ),
            body=body,
            message=message,
        ),
        create_message_item(id="msg_A", text="How can I assist?", output_index=0),
    ]

    result = await conversation.async_converse(
        hass,
        "Hi!",
        None,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "How can I assist?", (
        result.response.speech
    )
    assert [
        call.kwargs["service_tier"] for call in mock_create_stream.await_args_list
    ] == [
        mock_conversation_subentry_data[CONF_SERVICE_TIER],
        fallback_tier,
    ]


@pytest.mark.parametrize(
    "subentry_options",
    [
        {CONF_CHAT_MODEL: "gpt-4o-mini"},
        {CONF_CHAT_MODEL: "gpt-5.5"},
        {CONF_CHAT_MODEL: "gpt-5.6-sol", CONF_PRO_MODE: True},
        {
            CONF_CHAT_MODEL: "gpt-5.6-sol",
            CONF_REASONING_EFFORT: "none",
            CONF_TEMPERATURE: 0.5,
            CONF_TOP_P: 0.9,
        },
        {CONF_CHAT_MODEL: "gpt-6-astra"},
        {
            CONF_CHAT_MODEL: "gpt-6-astra",
            CONF_REASONING_EFFORT: "max",
            CONF_PRO_MODE: True,
            CONF_REASONING_SUMMARY: "detailed",
            CONF_VERBOSITY: "low",
            CONF_TEMPERATURE: 0.5,
            CONF_TOP_P: 0.9,
        },
        {
            CONF_CHAT_MODEL: "gpt-6-astra",
            CONF_REASONING_EFFORT: "high",
            CONF_REASONING_SUMMARY: "off",
            CONF_SERVICE_TIER: "ultrafast",
            CONF_VERBOSITY: "high",
        },
        {CONF_CHAT_MODEL: "gpt-6-luna"},
        {
            CONF_CHAT_MODEL: "gpt-6-luna",
            CONF_REASONING_EFFORT: "none",
            CONF_TEMPERATURE: 0.5,
            CONF_TOP_P: 0.9,
        },
        pytest.param(
            {
                CONF_CHAT_MODEL: "gpt-6.1-terra",
                CONF_REASONING_EFFORT: "none",
                CONF_TEMPERATURE: 0.5,
                CONF_TOP_P: 0.9,
            },
            id="terra_none",
        ),
        pytest.param(
            {
                CONF_CHAT_MODEL: "gpt-6.3-astra",
                CONF_REASONING_EFFORT: "max",
                CONF_SERVICE_TIER: "priority",
            },
            id="astra_6_3_fast",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_model_args(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_stream: AsyncMock,
    snapshot: SnapshotAssertion,
    subentry_options: dict[str, str | bool | float],
) -> None:
    """Test model arguments for various configuration."""

    subentry = next(
        entry
        for entry in mock_config_entry.subentries.values()
        if entry.subentry_type == "conversation"
    )
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data=subentry_options,
    )
    await hass.async_block_till_done()

    mock_create_stream.return_value = [
        create_message_item(id="msg_A", text="Hi!", output_index=0),
    ]

    result = await conversation.async_converse(
        hass,
        "Hello",
        None,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    model_args = mock_create_stream.call_args.kwargs.copy()
    model_args.pop("input")
    assert model_args.pop("safety_identifier") == result.conversation_id
    assert model_args.pop("prompt_cache_key") == subentry.subentry_id
    assert model_args == snapshot


@pytest.mark.parametrize(
    ("events", "expected_response_type", "expected_stats"),
    [
        pytest.param(
            [
                *create_message_item(id="msg_A", text="Hi!", output_index=0),
                ResponseUsage(
                    input_tokens=1000,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=600,
                        cache_write_tokens=100,
                    ),
                    output_tokens=120,
                    output_tokens_details=OutputTokensDetails(reasoning_tokens=80),
                    total_tokens=1120,
                ),
            ],
            intent.IntentResponseType.ACTION_DONE,
            {
                "input_tokens": 1000,
                "cached_input_tokens": 600,
                "cache_creation_input_tokens": 100,
                "output_tokens": 120,
                "thought_tokens": 80,
            },
            id="completed_with_reasoning_and_cache",
        ),
        pytest.param(
            [
                ResponseUsage(
                    input_tokens=500,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=0,
                        cache_write_tokens=0,
                    ),
                    output_tokens=50,
                    output_tokens_details=OutputTokensDetails(reasoning_tokens=50),
                    total_tokens=550,
                ),
                IncompleteDetails(reason="max_output_tokens"),
            ],
            intent.IntentResponseType.ERROR,
            {
                "input_tokens": 500,
                "cached_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "output_tokens": 50,
                "thought_tokens": 50,
            },
            id="incomplete_all_reasoning",
        ),
        pytest.param(
            [
                ResponseUsage(
                    input_tokens=200,
                    input_tokens_details=InputTokensDetails(
                        cached_tokens=50,
                        cache_write_tokens=0,
                    ),
                    output_tokens=10,
                    output_tokens_details=OutputTokensDetails(reasoning_tokens=0),
                    total_tokens=210,
                ),
                ResponseError(code="server_error", message="Boom"),
            ],
            intent.IntentResponseType.ERROR,
            {
                "input_tokens": 200,
                "cached_input_tokens": 50,
                "cache_creation_input_tokens": 0,
                "output_tokens": 10,
                "thought_tokens": 0,
            },
            id="failed_with_usage",
        ),
    ],
)
@pytest.mark.usefixtures("mock_init_component")
async def test_token_stats_reported(
    hass: HomeAssistant,
    mock_create_stream: AsyncMock,
    events: list[
        ResponseStreamEvent | ResponseUsage | IncompleteDetails | ResponseError
    ],
    expected_response_type: intent.IntentResponseType,
    expected_stats: dict[str, int],
) -> None:
    """Test normalized token stats are traced for completed, incomplete, and failed responses."""
    trace.async_clear_traces()
    mock_create_stream.return_value = [events]

    result = await conversation.async_converse(
        hass,
        "Hello",
        None,
        Context(),
        agent_id="conversation.openai_conversation",
    )

    assert result.response.response_type is expected_response_type
    trace_events = trace.async_get_traces()[-1].as_dict()["events"]
    stats_events = [
        event["data"]["stats"]
        for event in trace_events
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert stats_events == [expected_stats]
