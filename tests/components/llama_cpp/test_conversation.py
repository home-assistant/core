"""Tests for the llama.cpp conversation platform."""

from collections.abc import AsyncGenerator, Generator
import datetime as dt
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun import freeze_time
import httpx2
import openai
from openai import Omit
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessage,
    ChatCompletionMessageToolCall,
)
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_chunk import (
    Choice as ChunkChoice,
    ChoiceDelta,
    ChoiceDeltaToolCall,
    ChoiceDeltaToolCallFunction,
)
from openai.types.chat.chat_completion_message_tool_call import Function
from openai.types.completion_usage import (
    CompletionTokensDetails,
    CompletionUsage,
    PromptTokensDetails,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.conversation import trace
from homeassistant.components.llama_cpp.const import CONF_STREAMING
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent
from homeassistant.setup import async_setup_component

from .conftest import ASSIST_OPTIONS, MockChatLog


@pytest.fixture(autouse=True)
def freeze_the_time() -> Generator[None]:
    """Freeze the time."""
    with freeze_time("2024-05-24 12:00:00", tz_offset=0):
        yield


@pytest.fixture(autouse=True)
def mock_ulid() -> Generator[AsyncMock]:
    """Mock the ulid library."""
    with patch("homeassistant.helpers.llm.ulid_now") as mock_ulid_now:
        mock_ulid_now.return_value = "mock-ulid"
        yield mock_ulid_now


@pytest.fixture(autouse=True)
async def mock_setup_integration_fixture(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Setup the integration."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_conversation_entity(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Verify the conversation entity is loaded."""
    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        return_value=ChatCompletion(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                Choice(
                    finish_reason="stop",
                    index=0,
                    message=ChatCompletionMessage(
                        content="Hello, how can I help you?",
                        role="assistant",
                        function_call=None,
                        tool_calls=None,
                    ),
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion",
            system_fingerprint=None,
            usage=CompletionUsage(
                completion_tokens=9, prompt_tokens=8, total_tokens=17
            ),
        ),
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert mock_chat_log.content[1:] == snapshot


@pytest.mark.parametrize(
    ("config_entry_data", "supports_streaming"),
    [({CONF_STREAMING: True}, True), ({CONF_STREAMING: False}, False)],
)
async def test_conversation_entity_streaming_support(
    hass: HomeAssistant, supports_streaming: bool
) -> None:
    """Verify the conversation entity advertises streaming support."""
    agent_info = conversation.async_get_agent_info(
        hass, "conversation.llama_cpp_conversation"
    )

    assert agent_info is not None
    assert agent_info.supports_streaming is supports_streaming


@pytest.mark.parametrize(("config_entry_options"), [ASSIST_OPTIONS])
async def test_function_call(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test function call from the assistant."""
    mock_chat_log.mock_tool_results(
        {
            "call_call_1": "value1",
        }
    )

    def completion_result(
        *args: Any, messages: list[dict[str, Any]] | list[Any], **kwargs: Any
    ) -> ChatCompletion:
        for message in messages:
            role = message["role"] if isinstance(message, dict) else message.role
            if role == "tool":
                return ChatCompletion(
                    id="chatcmpl-1234567890ZYXWVUTSRQPONMLKJIH",
                    choices=[
                        Choice(
                            finish_reason="stop",
                            index=0,
                            message=ChatCompletionMessage(
                                content="I have successfully called the function",
                                role="assistant",
                                function_call=None,
                                tool_calls=None,
                            ),
                        )
                    ],
                    created=1700000000,
                    model="gpt-4-1106-preview",
                    object="chat.completion",
                    system_fingerprint=None,
                    usage=CompletionUsage(
                        completion_tokens=9, prompt_tokens=8, total_tokens=17
                    ),
                )

        return ChatCompletion(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                Choice(
                    finish_reason="tool_calls",
                    index=0,
                    message=ChatCompletionMessage(
                        content=None,
                        role="assistant",
                        function_call=None,
                        tool_calls=[
                            ChatCompletionMessageToolCall(
                                id="call_call_1",
                                function=Function(
                                    arguments='{"param1":"call1"}',
                                    name="test_tool",
                                ),
                                type="function",
                            )
                        ],
                    ),
                )
            ],
            created=1700000000,
            model="gpt-4-1106-preview",
            object="chat.completion",
            system_fingerprint=None,
            usage=CompletionUsage(
                completion_tokens=9, prompt_tokens=8, total_tokens=17
            ),
        )

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        side_effect=completion_result,
    ) as mock_create:
        result = await conversation.async_converse(
            hass,
            "Please call the test function",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert mock_chat_log.content[1:] == snapshot
    # One call per tool round, never with a structured response format
    assert mock_create.call_count == 2
    for call in mock_create.call_args_list:
        assert call.kwargs["tools"]
        assert isinstance(call.kwargs["response_format"], Omit)


@pytest.mark.parametrize(("config_entry_options"), [ASSIST_OPTIONS])
async def test_function_call_with_datetime_tool_results(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test function call where tool result contains time/date/datetime objects."""
    mock_chat_log.mock_tool_results(
        {
            "call_call_1": {
                "speech_slots": {
                    "time": dt.time(12, 0),
                    "date": dt.date(2026, 8, 23),
                    "datetime": dt.datetime(2026, 8, 23, 12, 0),
                }
            },
        }
    )

    def completion_result(
        *args: Any, messages: list[dict[str, Any]] | list[Any], **kwargs: Any
    ) -> ChatCompletion:
        for message in messages:
            role = message["role"] if isinstance(message, dict) else message.role
            if role == "tool":
                return ChatCompletion(
                    id="chatcmpl-1234567890ZYXWVUTSRQPONMLKJIH",
                    choices=[
                        Choice(
                            finish_reason="stop",
                            index=0,
                            message=ChatCompletionMessage(
                                content="I have successfully called the function with time",
                                role="assistant",
                                function_call=None,
                                tool_calls=None,
                            ),
                        )
                    ],
                    created=1700000000,
                    model="gpt-4-1106-preview",
                    object="chat.completion",
                    system_fingerprint=None,
                    usage=CompletionUsage(
                        completion_tokens=9, prompt_tokens=8, total_tokens=17
                    ),
                )

        return ChatCompletion(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                Choice(
                    finish_reason="tool_calls",
                    index=0,
                    message=ChatCompletionMessage(
                        content=None,
                        role="assistant",
                        function_call=None,
                        tool_calls=[
                            ChatCompletionMessageToolCall(
                                id="call_call_1",
                                function=Function(
                                    arguments='{"param1":"call1"}',
                                    name="test_tool",
                                ),
                                type="function",
                            )
                        ],
                    ),
                )
            ],
            created=1700000000,
            model="gpt-4-1106-preview",
            object="chat.completion",
            system_fingerprint=None,
            usage=CompletionUsage(
                completion_tokens=9, prompt_tokens=8, total_tokens=17
            ),
        )

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        side_effect=completion_result,
    ):
        result = await conversation.async_converse(
            hass,
            "Please call the test function",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type is intent.IntentResponseType.ACTION_DONE


@pytest.mark.parametrize(("config_entry_options"), [ASSIST_OPTIONS])
@pytest.mark.parametrize(
    ("tool_arguments"),
    [
        (""),
        ('{"para'),
    ],
)
async def test_function_exception(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
    tool_arguments: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test function call with exception."""

    def completion_result(
        *args: Any, messages: list[dict[str, Any]] | list[Any], **kwargs: Any
    ) -> ChatCompletion:
        for message in messages:
            role = message["role"] if isinstance(message, dict) else message.role
            if role == "tool":
                return ChatCompletion(
                    id="chatcmpl-1234567890ZYXWVUTSRQPONMLKJIH",
                    choices=[
                        Choice(
                            finish_reason="stop",
                            index=0,
                            message=ChatCompletionMessage(
                                content="There was an error calling the function",
                                role="assistant",
                                function_call=None,
                                tool_calls=None,
                            ),
                        )
                    ],
                    created=1700000000,
                    model="gpt-4-1106-preview",
                    object="chat.completion",
                    system_fingerprint=None,
                    usage=CompletionUsage(
                        completion_tokens=9, prompt_tokens=8, total_tokens=17
                    ),
                )

        return ChatCompletion(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                Choice(
                    finish_reason="tool_calls",
                    index=0,
                    message=ChatCompletionMessage(
                        content=None,
                        role="assistant",
                        function_call=None,
                        tool_calls=[
                            ChatCompletionMessageToolCall(
                                id="call_AbCdEfGhIjKlMnOpQrStUvWx",
                                function=Function(
                                    arguments=tool_arguments,
                                    name="test_tool",
                                ),
                                type="function",
                            )
                        ],
                    ),
                )
            ],
            created=1700000000,
            model="gpt-4-1106-preview",
            object="chat.completion",
            system_fingerprint=None,
            usage=CompletionUsage(
                completion_tokens=9, prompt_tokens=8, total_tokens=17
            ),
        )

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        side_effect=completion_result,
    ):
        result = await conversation.async_converse(
            hass,
            "Please call the test function",
            "conversation-id",
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == snapshot


@pytest.mark.parametrize(("config_entry_options"), [ASSIST_OPTIONS])
async def test_assist_api_tools_conversion(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that we are able to convert actual tools from Assist API."""
    for component in (
        "intent",
        "todo",
        "light",
        "shopping_list",
        "humidifier",
        "climate",
        "media_player",
        "vacuum",
        "cover",
        "weather",
    ):
        assert await async_setup_component(hass, component, {})

    agent_id = mock_config_entry.entry_id
    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        return_value=ChatCompletion(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                Choice(
                    finish_reason="stop",
                    index=0,
                    message=ChatCompletionMessage(
                        content="Hello, how can I help you?",
                        role="assistant",
                        function_call=None,
                        tool_calls=None,
                    ),
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion",
            system_fingerprint=None,
            usage=CompletionUsage(
                completion_tokens=9, prompt_tokens=8, total_tokens=17
            ),
        ),
    ) as mock_create:
        await conversation.async_converse(
            hass, "hello", None, Context(), agent_id=agent_id
        )

    tools = mock_create.mock_calls[0][2]["tools"]
    assert tools


@pytest.mark.parametrize(("config_entry_options"), [{CONF_STREAMING: True}])
async def test_streaming_response(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test streaming response from the assistant."""

    async def mock_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield ChatCompletionChunk.model_construct(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice.model_construct(
                    index=0,
                    delta=ChoiceDelta(role="assistant", content="Hello"),
                    finish_reason=None,
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        yield ChatCompletionChunk.model_construct(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice.model_construct(
                    index=0,
                    delta=ChoiceDelta(content=" world"),
                    finish_reason=None,
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        yield ChatCompletionChunk(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice(
                    index=0,
                    delta=ChoiceDelta(),
                    finish_reason="stop",
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        return_value=mock_stream(),
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Hello world"

    content = mock_chat_log.content[1:]
    assert len(content) == 2
    assert content[0].role == "user"
    assert content[0].content == "hello"
    assert content[1].role == "assistant"
    assert content[1].content == "Hello world"


@pytest.mark.parametrize(("config_entry_options"), [{CONF_STREAMING: True}])
async def test_streaming_response_redundant_role(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test streaming response where every chunk redundantly includes the role."""

    async def mock_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield ChatCompletionChunk.model_construct(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice.model_construct(
                    index=0,
                    delta=ChoiceDelta(role="assistant", content="Hello"),
                    finish_reason=None,
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        yield ChatCompletionChunk.model_construct(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice.model_construct(
                    index=0,
                    delta=ChoiceDelta(role="assistant", content=" world"),
                    finish_reason=None,
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        yield ChatCompletionChunk(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice(
                    index=0,
                    delta=ChoiceDelta(role="assistant"),
                    finish_reason="stop",
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        return_value=mock_stream(),
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Hello world"

    content = mock_chat_log.content[1:]
    assert len(content) == 2
    assert content[0].role == "user"
    assert content[0].content == "hello"
    assert content[1].role == "assistant"
    assert content[1].content == "Hello world"


def _chunk(delta: ChoiceDelta, finish_reason: str | None = None) -> ChatCompletionChunk:
    """Return a streamed chunk with one choice."""
    return ChatCompletionChunk(
        id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
        choices=[ChunkChoice(index=0, delta=delta, finish_reason=finish_reason)],
        created=1700000000,
        model="gpt-3.5-turbo-0613",
        object="chat.completion.chunk",
    )


def _tool_call_delta(
    index: int, arguments: str, call_id: str | None = None, name: str | None = None
) -> ChoiceDelta:
    """Return a delta carrying one piece of a streamed tool call."""
    return ChoiceDelta(
        tool_calls=[
            ChoiceDeltaToolCall(
                index=index,
                id=call_id,
                type="function" if call_id else None,
                function=ChoiceDeltaToolCallFunction(name=name, arguments=arguments),
            )
        ]
    )


@pytest.mark.parametrize(("config_entry_options"), [{CONF_STREAMING: True}])
async def test_streaming_response_content_in_final_chunk(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test content that arrives in the same chunk as finish_reason."""

    async def mock_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield _chunk(ChoiceDelta(role="assistant", content="Hello"))
        yield _chunk(ChoiceDelta(content=" world"), finish_reason="stop")

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        return_value=mock_stream(),
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Hello world"


@pytest.mark.parametrize(
    ("config_entry_options"), [{CONF_STREAMING: True, **ASSIST_OPTIONS}]
)
async def test_streaming_tool_call_arguments_in_final_chunk(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test parallel tool calls whose last arguments arrive with finish_reason."""
    mock_chat_log.mock_tool_results({"call_1": "value1", "call_2": "value2"})

    async def tool_call_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield _chunk(ChoiceDelta(role="assistant"))
        yield _chunk(_tool_call_delta(0, "", call_id="call_1", name="test_tool"))
        yield _chunk(_tool_call_delta(0, '{"param1": '))
        yield _chunk(_tool_call_delta(0, '"call1"}'))
        yield _chunk(_tool_call_delta(1, "", call_id="call_2", name="test_tool"))
        yield _chunk(_tool_call_delta(1, '{"param1": '))
        yield _chunk(_tool_call_delta(1, '"call2"}'), finish_reason="tool_calls")

    async def answer_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield _chunk(ChoiceDelta(role="assistant", content="Done"))
        yield _chunk(ChoiceDelta(), finish_reason="stop")

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        side_effect=[tool_call_stream(), answer_stream()],
    ):
        result = await conversation.async_converse(
            hass,
            "Please call the test function twice",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Done"
    tool_calls = [
        tool_call
        for content in mock_chat_log.content
        if content.role == "assistant" and content.tool_calls
        for tool_call in content.tool_calls
    ]
    assert [(call.id, call.tool_args) for call in tool_calls] == [
        ("call_1", {"param1": "call1"}),
        ("call_2", {"param1": "call2"}),
    ]


@pytest.mark.parametrize(
    ("config_entry_options"), [{CONF_STREAMING: True, **ASSIST_OPTIONS}]
)
async def test_streaming_several_tool_call_deltas_in_one_chunk(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test chunks that carry more than one tool call delta."""
    mock_chat_log.mock_tool_results({"call_1": "value1", "call_2": "value2"})

    def deltas(*tool_call_deltas: ChoiceDelta) -> ChoiceDelta:
        return ChoiceDelta(
            tool_calls=[
                tool_call
                for delta in tool_call_deltas
                for tool_call in delta.tool_calls or []
            ]
        )

    async def tool_call_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield _chunk(ChoiceDelta(role="assistant"))
        yield _chunk(
            deltas(
                _tool_call_delta(0, "", call_id="call_1", name="test_tool"),
                _tool_call_delta(0, '{"param1": "call1"}'),
                _tool_call_delta(1, "", call_id="call_2", name="test_tool"),
            )
        )
        yield _chunk(_tool_call_delta(1, '{"param1": "call2'))
        yield _chunk(
            deltas(
                _tool_call_delta(1, '"'),
                ChoiceDelta(tool_calls=[ChoiceDeltaToolCall(index=1)]),
                _tool_call_delta(1, "}"),
            ),
            finish_reason="tool_calls",
        )

    async def answer_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield _chunk(ChoiceDelta(role="assistant", content="Done"))
        yield _chunk(ChoiceDelta(), finish_reason="stop")

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        side_effect=[tool_call_stream(), answer_stream()],
    ):
        result = await conversation.async_converse(
            hass,
            "Please call the test function twice",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "Done"
    tool_calls = [
        tool_call
        for content in mock_chat_log.content
        if content.role == "assistant" and content.tool_calls
        for tool_call in content.tool_calls
    ]
    assert [(call.id, call.tool_args) for call in tool_calls] == [
        ("call_1", {"param1": "call1"}),
        ("call_2", {"param1": "call2"}),
    ]


@pytest.mark.parametrize(("config_entry_options"), [{CONF_STREAMING: True}])
@pytest.mark.parametrize(
    ("error", "expected_speech"),
    [
        pytest.param(
            openai.APIConnectionError(
                request=httpx2.Request(method="POST", url="test")
            ),
            "Cannot connect to the server: Connection error.",
            id="connection_error",
        ),
        pytest.param(
            openai.APITimeoutError(request=httpx2.Request(method="POST", url="test")),
            "Connection timed out: Request timed out.",
            id="timeout",
        ),
        pytest.param(
            openai.APIError(
                message="An error occurred during streaming",
                request=httpx2.Request(method="POST", url="test"),
                body=None,
            ),
            "API error: An error occurred during streaming",
            id="api_error",
        ),
    ],
)
async def test_streaming_response_error(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_config_entry: MockConfigEntry,
    error: openai.OpenAIError,
    expected_speech: str,
) -> None:
    """Test an API error raised while consuming the stream."""

    async def mock_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield ChatCompletionChunk.model_construct(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice.model_construct(
                    index=0,
                    delta=ChoiceDelta(role="assistant", content="Hello"),
                    finish_reason=None,
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        raise error

    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        new_callable=AsyncMock,
        return_value=mock_stream(),
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == expected_speech


@pytest.mark.parametrize(
    ("config_entry_options"), [{CONF_LLM_HASS_API: ["non-existing"]}]
)
async def test_unknown_hass_api(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test when we reference an API that no longer exists."""
    result = await conversation.async_converse(
        hass, "hello", "conversation-id", Context(), agent_id=mock_config_entry.entry_id
    )

    assert result.as_dict() == snapshot


async def test_conversation_agent_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test handling of OpenAI API connection errors in conversation entity."""
    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        side_effect=openai.APIConnectionError(
            request=httpx2.Request(method="POST", url="test")
        ),
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            "conversation-id",
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "Cannot connect to the server: Connection error."
    )


async def test_conversation_agent_structured_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test handling of OpenAI API structured errors in conversation entity."""
    response = httpx2.Response(
        status_code=402,
        request=httpx2.Request(
            method="POST", url="https://api.openai.com/v1/chat/completions"
        ),
        json={
            "error": {
                "message": "Insufficient Balance",
                "type": "unknown_error",
                "param": None,
                "code": "invalid_request_error",
            }
        },
    )
    err = openai.APIStatusError(
        message="Error code: 402 - {'error': {'message': 'Insufficient Balance'}}",
        response=response,
        body=response.json(),
    )
    with patch(
        "openai.resources.chat.completions.AsyncCompletions.create",
        side_effect=err,
    ):
        result = await conversation.async_converse(
            hass,
            "hello",
            "conversation-id",
            Context(),
            agent_id="conversation.llama_cpp_conversation",
        )

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "Your account or API key has insufficient credits: Insufficient Balance"
    )


@pytest.mark.parametrize(
    ("usage", "expected_stats"),
    [
        pytest.param(
            CompletionUsage(
                prompt_tokens=1000,
                completion_tokens=120,
                total_tokens=1120,
                prompt_tokens_details=PromptTokensDetails(
                    cached_tokens=600,
                    cache_write_tokens=100,
                ),
                completion_tokens_details=CompletionTokensDetails(
                    reasoning_tokens=80,
                ),
            ),
            [
                {
                    "input_tokens": 1000,
                    "cached_input_tokens": 600,
                    "cache_creation_input_tokens": 100,
                    "output_tokens": 120,
                    "thought_tokens": 80,
                }
            ],
            id="with_details",
        ),
        pytest.param(
            CompletionUsage(
                prompt_tokens=200,
                completion_tokens=30,
                total_tokens=230,
            ),
            [
                {
                    "input_tokens": 200,
                    "cached_input_tokens": 0,
                    "output_tokens": 30,
                    "thought_tokens": 0,
                }
            ],
            id="without_details",
        ),
        pytest.param(
            None,
            [],
            id="no_usage",
        ),
    ],
)
async def test_token_stats_reported_non_streaming(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_completion: AsyncMock,
    usage: CompletionUsage | None,
    expected_stats: list[dict[str, int]],
) -> None:
    """Test normalized token stats are traced for non-streaming responses."""
    trace.async_clear_traces()
    mock_completion.return_value = ChatCompletion(
        id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
        choices=[
            Choice(
                finish_reason="stop",
                index=0,
                message=ChatCompletionMessage(
                    content="Hello!",
                    role="assistant",
                ),
            )
        ],
        created=1700000000,
        model="gpt-3.5-turbo-0613",
        object="chat.completion",
        usage=usage,
    )

    await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.llama_cpp_conversation",
    )

    assert isinstance(mock_completion.call_args.kwargs["stream_options"], Omit)
    trace_events = trace.async_get_traces()[-1].as_dict()["events"]
    stats_events = [
        event["data"]["stats"]
        for event in trace_events
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert stats_events == expected_stats


@pytest.mark.parametrize(("config_entry_options"), [{CONF_STREAMING: True}])
async def test_token_stats_reported_streaming(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,
    mock_completion: AsyncMock,
) -> None:
    """Test normalized token stats are traced from the trailing streaming usage chunk."""
    trace.async_clear_traces()

    async def mock_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield ChatCompletionChunk(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice(
                    index=0,
                    delta=ChoiceDelta(role="assistant", content="Hello"),
                    finish_reason=None,
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        yield ChatCompletionChunk(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[
                ChunkChoice(
                    index=0,
                    delta=ChoiceDelta(content="!"),
                    finish_reason="stop",
                )
            ],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
        )
        yield ChatCompletionChunk(
            id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
            choices=[],
            created=1700000000,
            model="gpt-3.5-turbo-0613",
            object="chat.completion.chunk",
            usage=CompletionUsage(
                prompt_tokens=800,
                completion_tokens=90,
                total_tokens=890,
                prompt_tokens_details=PromptTokensDetails(cached_tokens=500),
                completion_tokens_details=CompletionTokensDetails(reasoning_tokens=60),
            ),
        )

    mock_completion.return_value = mock_stream()

    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.llama_cpp_conversation",
    )

    assert result.response.speech["plain"]["speech"] == "Hello!"
    assert mock_completion.call_args.kwargs["stream_options"] == {"include_usage": True}
    trace_events = trace.async_get_traces()[-1].as_dict()["events"]
    stats_events = [
        event["data"]["stats"]
        for event in trace_events
        if event["event_type"] == "agent_detail" and "stats" in event["data"]
    ]
    assert stats_events == [
        {
            "input_tokens": 800,
            "cached_input_tokens": 500,
            "output_tokens": 90,
            "thought_tokens": 60,
        }
    ]
