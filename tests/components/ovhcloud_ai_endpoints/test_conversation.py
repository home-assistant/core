"""Tests for the OVHcloud AI Endpoints conversation entity."""

import asyncio
from collections.abc import AsyncGenerator
import copy
import datetime as dt
from typing import Any
from unittest.mock import AsyncMock

from freezegun import freeze_time
import httpx2
from openai import APIConnectionError, APIError, APITimeoutError, OpenAIError
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import (
    ChoiceDeltaToolCall,
    ChoiceDeltaToolCallFunction,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import conversation
from homeassistant.components.ovhcloud_ai_endpoints.entity import (
    _convert_content_to_chat_message,
    _decode_tool_arguments,
    _transform_stream,
)
from homeassistant.const import CONF_LLM_HASS_API, MATCH_ALL
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, intent, llm
from homeassistant.helpers.llm import ToolInput

from . import answer_chunks, chunk, setup_integration, stream_chunks

from tests.components.conversation import MockChatLog, mock_chat_log  # noqa: F401

API_REQUEST = httpx2.Request(method="POST", url="https://example.com")


@pytest.fixture(autouse=True)
def freeze_the_time():
    """Freeze the time."""
    with freeze_time("2024-05-24 12:00:00", tz_offset=0):
        yield


def _tool_call(
    index: int,
    arguments: str | None = None,
    *,
    call_id: str | None = None,
    name: str | None = None,
) -> ChoiceDeltaToolCall:
    """Build a fragment of a streamed tool call."""
    return ChoiceDeltaToolCall(
        index=index,
        id=call_id,
        type="function" if call_id else None,
        function=ChoiceDeltaToolCallFunction(name=name, arguments=arguments),
    )


def _usage_chunk() -> ChatCompletionChunk:
    """Build the chunk without choices that carries the token usage."""
    return ChatCompletionChunk(
        id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
        choices=[],
        created=1700000000,
        model="Meta-Llama-3_3-70B-Instruct",
        object="chat.completion.chunk",
        usage=CompletionUsage(completion_tokens=9, prompt_tokens=8, total_tokens=17),
    )


class _RecordingResults(dict[str, Any]):
    """Tool results that record the tool calls that ran."""

    def __init__(self, results: dict[str, Any]) -> None:
        """Initialize the results."""
        super().__init__(results)
        self.ran: list[str] = []

    def __getitem__(self, key: str) -> Any:
        """Return the result of a tool call, and record that it ran."""
        self.ran.append(key)
        return super().__getitem__(key)


def _capture_requests(
    mock_openai_client: AsyncMock, *streams: AsyncGenerator[ChatCompletionChunk]
) -> list[list[dict[str, Any]]]:
    """Answer each request with the next stream, and return the messages sent.

    The entity extends its list of messages after each request, so the
    messages are copied when the request is made.
    """
    sent: list[list[dict[str, Any]]] = []
    answers = iter(streams)

    def _create(*args: Any, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        sent.append(copy.deepcopy(messages))
        return next(answers)

    mock_openai_client.chat.completions.create.side_effect = _create
    return sent


@pytest.mark.parametrize("enable_assist", [True, False], ids=["assist", "no_assist"])
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_openai_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity registry snapshots for configured model entities."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    for entity_id in (
        "ai_task.mistral_nemo_instruct_2407",
        "conversation.meta_llama_3_3_70b_instruct",
    ):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry == snapshot(name=f"{entity_entry.entity_id}-entry")

        state = hass.states.get(entity_entry.entity_id)
        assert state is not None
        assert state == snapshot(name=f"{entity_entry.entity_id}-state")


async def test_default_prompt(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Test that the default prompt works."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert mock_chat_log.content[1:] == snapshot
    call = mock_openai_client.chat.completions.create.call_args_list[0][1]
    assert call["model"] == "Meta-Llama-3_3-70B-Instruct"
    assert call["stream"] is True
    assert "extra_headers" not in call
    assert "extra_body" not in call
    assert "user" not in call


async def test_answer_is_streamed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Each chunk of the answer reaches the chat log as soon as it arrives."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    agent_info = conversation.async_get_agent_info(
        hass, "conversation.meta_llama_3_3_70b_instruct"
    )
    assert agent_info is not None
    assert agent_info.supports_streaming

    chunks = [
        chunk("", role="assistant"),
        chunk("Hello"),
        chunk(", how can I"),
        chunk(" help you?", finish_reason="stop"),
        _usage_chunk(),
    ]
    deltas: list[dict[str, Any]] = []
    seen: list[int] = []

    async def _stream() -> AsyncGenerator[ChatCompletionChunk]:
        for item in chunks:
            yield item
            # A network stream waits here for the next chunk, which leaves the
            # chat log several loop passes to hand the delta to its listener
            for _ in range(5):
                await asyncio.sleep(0)
            seen.append(len(deltas))

    def _listener(chat_log: conversation.ChatLog, delta: dict[str, Any]) -> None:
        # The chat log also passes the user's message to its listener
        if delta.get("role") != "user":
            deltas.append(delta)

    mock_openai_client.chat.completions.create = AsyncMock(return_value=_stream())
    mock_chat_log.delta_listener = _listener

    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.speech["plain"]["speech"] == "Hello, how can I help you?"
    assert deltas == [
        {"role": "assistant"},
        {"content": "Hello"},
        {"content": ", how can I"},
        {"content": " help you?"},
    ]
    # Each delta reached the chat log before the next chunk arrived
    assert seen == [1, 2, 3, 4, 4]


async def test_empty_answer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """An empty answer is a silent response."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks(answer_chunks())
    )

    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == ""
    assistant = mock_chat_log.content[-1]
    assert isinstance(assistant, conversation.AssistantContent)
    assert assistant.content == ""


async def test_thinking_tags_extracted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """``<think>…</think>`` markup must be extracted into thinking_content."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks(
            answer_chunks(
                "<think>Let me", " think.</thin", "k>\n\nThe answer", " is 42."
            )
        )
    )
    deltas: list[dict[str, Any]] = []

    def _listener(chat_log: conversation.ChatLog, delta: dict[str, Any]) -> None:
        # The chat log also passes the user's message to its listener
        if delta.get("role") != "user":
            deltas.append(delta)

    mock_chat_log.delta_listener = _listener

    result = await conversation.async_converse(
        hass,
        "What is the answer?",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assistant = mock_chat_log.content[-1]
    assert isinstance(assistant, conversation.AssistantContent)
    assert assistant.content == "The answer is 42."
    assert assistant.thinking_content == "Let me think."
    assert deltas == [
        {"role": "assistant"},
        {"content": "The answer", "thinking_content": "Let me think."},
        {"content": " is 42."},
    ]


async def test_thinking_only_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """A response containing only ``<think>…</think>`` should leave content as None."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks(answer_chunks("<think>Reasoning…</think>"))
    )

    await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assistant = mock_chat_log.content[-1]
    assert isinstance(assistant, conversation.AssistantContent)
    assert assistant.content is None
    assert assistant.thinking_content == "Reasoning…"


async def _split_stream(*parts: str) -> tuple[str, str]:
    """Return the content and the thinking text of an answer streamed in parts."""
    deltas = [
        delta async for delta in _transform_stream(stream_chunks(answer_chunks(*parts)))
    ]
    return (
        "".join(delta.get("content") or "" for delta in deltas),
        "".join(delta.get("thinking_content") or "" for delta in deltas),
    )


@pytest.mark.parametrize(
    ("text", "content", "thinking"),
    [
        pytest.param(
            "<think>Let me think.</think>\n\nThe answer is 42.",
            "The answer is 42.",
            "Let me think.",
            id="block_then_answer",
        ),
        pytest.param(
            "\n<think>\nStep 1\n</think>\n\nSo a < b, <b>c</b>.",
            "So a < b, <b>c</b>.",
            "Step 1",
            id="whitespace_around_the_block",
        ),
        pytest.param(
            "<think>Reasoning.</think>\n\nThe light is on.\n",
            "The light is on.\n",
            "Reasoning.",
            id="whitespace_after_the_answer_kept",
        ),
        pytest.param(
            "Use <think> and </think> tags.",
            "Use <think> and </think> tags.",
            "",
            id="tags_in_the_answer",
        ),
        pytest.param("<think>Cut short", "", "Cut short", id="block_never_closed"),
        pytest.param("<thin", "<thin", "", id="start_of_a_tag_only"),
    ],
)
async def test_think_block_cut_anywhere(text: str, content: str, thinking: str) -> None:
    """The ``<think>`` block that opens the answer is split out wherever it is cut."""
    for parts in (
        [text],
        list(text),
        *([text[:cut], text[cut:]] for cut in range(len(text) + 1)),
    ):
        assert await _split_stream(*parts) == (content, thinking), parts


def _answer_with_extras(
    content: str, **extras: str
) -> AsyncGenerator[ChatCompletionChunk]:
    """Stream an answer whose reasoning comes in extra (vLLM) delta fields."""
    return stream_chunks(
        [
            chunk("", role="assistant"),
            chunk(**extras),
            chunk(content),
            chunk("", finish_reason="stop"),
        ]
    )


async def test_reasoning_field_extracted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Reasoning text in ``delta.reasoning`` must populate thinking_content."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_answer_with_extras(
            "The answer is 42.", reasoning="Hidden chain of thought"
        )
    )

    await conversation.async_converse(
        hass,
        "What is the answer?",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assistant = mock_chat_log.content[-1]
    assert isinstance(assistant, conversation.AssistantContent)
    assert assistant.content == "The answer is 42."
    assert assistant.thinking_content == "Hidden chain of thought"


async def test_reasoning_content_field_extracted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Reasoning text in ``delta.reasoning_content`` must populate thinking_content."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_answer_with_extras(
            "Final answer.", reasoning_content="DeepSeek-style reasoning"
        )
    )

    await conversation.async_converse(
        hass,
        "Question",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assistant = mock_chat_log.content[-1]
    assert isinstance(assistant, conversation.AssistantContent)
    assert assistant.content == "Final answer."
    assert assistant.thinking_content == "DeepSeek-style reasoning"


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param(
            [chunk(reasoning="from field"), chunk("<think>from tag</think>actual")],
            id="reasoning_first",
        ),
        pytest.param(
            [
                chunk("<thin"),
                chunk(reasoning="from field"),
                chunk("k>from tag</think>actual"),
            ],
            id="reasoning_after_the_start_of_a_tag",
        ),
        pytest.param(
            [
                chunk("<think>from tag"),
                chunk(reasoning="from field"),
                chunk("</think>actual"),
            ],
            id="reasoning_inside_a_tag",
        ),
    ],
)
async def test_reasoning_priority_over_think_tags(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    chunks: list[ChatCompletionChunk],
) -> None:
    """``delta.reasoning`` wins over inline ``<think>`` markup in content."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks(
            [chunk("", role="assistant"), *chunks, chunk("", finish_reason="stop")]
        )
    )

    await conversation.async_converse(
        hass,
        "Question",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assistant = mock_chat_log.content[-1]
    assert isinstance(assistant, conversation.AssistantContent)
    assert assistant.thinking_content == "from field"
    # When the reasoning field is present, content is kept as-is — we trust
    # the server to have placed the user-facing answer in `content` already.
    assert assistant.content == "<think>from tag</think>actual"


@pytest.mark.parametrize("enable_assist", [True])
async def test_reasoning_and_text_before_tool_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Reasoning and text streamed before a tool call stay in its message."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    mock_chat_log.mock_tool_results({"call_1": "on"})

    reasoning = ["The", " user", " wants", " light.", "\n\n", "Call it."]
    sent = _capture_requests(
        mock_openai_client,
        stream_chunks(
            [
                chunk("", role="assistant"),
                *(chunk(reasoning=part) for part in reasoning),
                chunk("I will turn"),
                chunk(" it on."),
                chunk(
                    tool_calls=[_tool_call(0, "", call_id="call_1", name="HassTurnOn")]
                ),
                chunk(tool_calls=[_tool_call(0, '{"name": "Kitchen"}')]),
                chunk("", finish_reason="tool_calls"),
            ]
        ),
        stream_chunks(answer_chunks("Done.")),
    )

    result = await conversation.async_converse(
        hass,
        "Turn on the kitchen",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.speech["plain"]["speech"] == "Done."
    tool_message = next(
        content
        for content in mock_chat_log.content
        if isinstance(content, conversation.AssistantContent) and content.tool_calls
    )
    assert tool_message.content == "I will turn it on."
    assert tool_message.thinking_content == "The user wants light.\n\nCall it."
    assert [
        (
            message.get("content"),
            [call["function"]["name"] for call in message.get("tool_calls", [])],
        )
        for message in sent[1]
        if message["role"] == "assistant"
    ] == [("I will turn it on.", ["HassTurnOn"])]


async def test_empty_api_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """A stream without choices should yield an error conversation result."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks([_usage_chunk()])
    )

    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == "API returned empty response"


@pytest.mark.parametrize("enable_assist", [True])
async def test_function_call(
    hass: HomeAssistant,
    mock_chat_log: MockChatLog,  # noqa: F811
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    mock_openai_client: AsyncMock,
) -> None:
    """Test tool calling end-to-end with the conversation entity."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_chat_log.async_add_user_content(
        conversation.UserContent(content="What time is it?")
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        conversation.AssistantContent(
            agent_id="conversation.meta_llama_3_3_70b_instruct",
            tool_calls=[
                ToolInput(
                    tool_name="HassGetCurrentTime",
                    tool_args={},
                    id="mock_tool_call_id",
                    external=True,
                )
            ],
        )
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        conversation.ToolResultContent(
            agent_id="conversation.meta_llama_3_3_70b_instruct",
            tool_call_id="mock_tool_call_id",
            tool_name="HassGetCurrentTime",
            result=llm.ToolResult(
                data={
                    "speech": {"plain": {"speech": "12:00 PM", "extra_data": None}},
                    "response_type": "action_done",
                    "speech_slots": {"time": dt.time(12, 0)},
                    "data": {"success": [], "failed": []},
                }
            ),
        )
    )
    mock_chat_log.async_add_assistant_content_without_tools(
        conversation.AssistantContent(
            agent_id="conversation.meta_llama_3_3_70b_instruct",
            content="12:00 PM",
        )
    )

    mock_chat_log.mock_tool_results(
        {
            "call_call_1": "value1",
        }
    )

    mock_openai_client.chat.completions.create.side_effect = (
        stream_chunks(
            [
                chunk("", role="assistant"),
                chunk(
                    tool_calls=[_tool_call(0, call_id="call_call_1", name="test_tool")]
                ),
                chunk(tool_calls=[_tool_call(0, '{"param1":"call1"}')]),
                chunk("", finish_reason="tool_calls"),
            ]
        ),
        stream_chunks(answer_chunks("I have successfully called the function")),
    )

    result = await conversation.async_converse(
        hass,
        "Please call the test function",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert mock_chat_log.content[1:] == snapshot
    assert mock_openai_client.chat.completions.create.call_count == 2


@pytest.mark.parametrize("finish_reason", ["tool_calls", "stop"])
@pytest.mark.parametrize(
    ("fragments", "tool_args"),
    [
        pytest.param(
            [
                _tool_call(0, call_id="call_1", name="HassTurnOn"),
                _tool_call(0, '{"area": "Kitchen", "name": "Light"}'),
            ],
            {"area": "Kitchen", "name": "Light"},
            id="name_then_arguments",
        ),
        pytest.param(
            [
                _tool_call(0, '{"', call_id="call_1", name="HassTurnOn"),
                _tool_call(0, 'area": "Kitchen", '),
                _tool_call(0, '"name": "Light"'),
                _tool_call(0, "}"),
            ],
            {"area": "Kitchen", "name": "Light"},
            id="arguments_from_the_first_fragment",
        ),
        pytest.param(
            [
                _tool_call(0, "", call_id="call_1", name="HassTurnOn"),
                _tool_call(0, '{"area": "Kitchen",'),
                _tool_call(0, ' "name": "Light"}'),
            ],
            {"area": "Kitchen", "name": "Light"},
            id="empty_arguments_first",
        ),
        pytest.param(
            [_tool_call(0, "", call_id="call_1", name="HassTurnOn")],
            {},
            id="no_arguments",
        ),
    ],
)
@pytest.mark.parametrize("enable_assist", [True])
async def test_streamed_tool_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    fragments: list[ChoiceDeltaToolCall],
    tool_args: dict[str, str],
    finish_reason: str,
) -> None:
    """A tool call is put together from its fragments, as each model streams it."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    tool_results = _RecordingResults({"call_1": "on"})
    mock_chat_log.mock_tool_results(tool_results)

    mock_openai_client.chat.completions.create.side_effect = (
        stream_chunks(
            [
                chunk("", role="assistant"),
                *(chunk(tool_calls=[fragment]) for fragment in fragments),
                chunk("", finish_reason=finish_reason),
                _usage_chunk(),
            ]
        ),
        stream_chunks(answer_chunks("The light is on.")),
    )

    result = await conversation.async_converse(
        hass,
        "Turn on the kitchen light",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.speech["plain"]["speech"] == "The light is on."
    assert [
        (tool_call.id, tool_call.tool_name, tool_call.tool_args)
        for content in mock_chat_log.content
        if isinstance(content, conversation.AssistantContent) and content.tool_calls
        for tool_call in content.tool_calls
    ] == [("call_1", "HassTurnOn", tool_args)]
    assert tool_results.ran == ["call_1"]


@pytest.mark.parametrize(
    "first_fragments",
    [
        pytest.param(
            [
                _tool_call(0, call_id="call_1", name="HassTurnOn"),
                _tool_call(1, call_id="call_2", name="HassTurnOff"),
            ],
            id="in_order",
        ),
        pytest.param(
            [
                _tool_call(1, call_id="call_2", name="HassTurnOff"),
                _tool_call(0, call_id="call_1", name="HassTurnOn"),
            ],
            id="second_call_first",
        ),
    ],
)
@pytest.mark.parametrize("enable_assist", [True])
async def test_several_streamed_tool_calls(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    first_fragments: list[ChoiceDeltaToolCall],
) -> None:
    """Tool calls streamed side by side are all made, in the order of their index."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    mock_chat_log.mock_tool_results({"call_1": "on", "call_2": "off"})

    sent = _capture_requests(
        mock_openai_client,
        stream_chunks(
            [
                chunk("", role="assistant"),
                chunk(tool_calls=first_fragments),
                chunk(tool_calls=[_tool_call(0, '{"name": "Kitchen"}')]),
                # The last fragment comes with the finish reason
                chunk(
                    tool_calls=[_tool_call(1, '{"name": "Hall"}')],
                    finish_reason="tool_calls",
                ),
            ]
        ),
        stream_chunks(answer_chunks("Done.")),
    )

    await conversation.async_converse(
        hass,
        "Turn on the kitchen and turn off the hall",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert [
        (tool_call.id, tool_call.tool_name, tool_call.tool_args)
        for content in mock_chat_log.content
        if isinstance(content, conversation.AssistantContent) and content.tool_calls
        for tool_call in content.tool_calls
    ] == [
        ("call_1", "HassTurnOn", {"name": "Kitchen"}),
        ("call_2", "HassTurnOff", {"name": "Hall"}),
    ]
    assert [
        (message["tool_call_id"], message["content"])
        for message in sent[1]
        if message["role"] == "tool"
    ] == [
        ("call_1", '{"data":"on","error":false}'),
        ("call_2", '{"data":"off","error":false}'),
    ]


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([chunk("", role="assistant")], id="after_the_role"),
        pytest.param(
            [chunk("", role="assistant"), chunk("The kitchen light is")],
            id="in_the_answer",
        ),
        pytest.param(
            [chunk("", role="assistant"), chunk(reasoning="The user wants")],
            id="in_the_reasoning",
        ),
        pytest.param(
            [
                chunk("", role="assistant"),
                chunk(
                    tool_calls=[
                        _tool_call(
                            0,
                            '{"name": "Kitchen"}',
                            call_id="call_1",
                            name="HassTurnOn",
                        )
                    ]
                ),
            ],
            id="in_a_tool_call",
        ),
        pytest.param(
            [
                chunk("", role="assistant"),
                chunk(tool_calls=[_tool_call(0, call_id="call_1", name="HassTurnOn")]),
                chunk("", finish_reason="length"),
            ],
            id="at_the_token_limit_in_a_tool_call",
        ),
        pytest.param(
            [
                chunk("", role="assistant"),
                chunk(
                    tool_calls=[
                        _tool_call(
                            0,
                            '{"name": "Kitchen"}',
                            call_id="call_1",
                            name="HassTurnOn",
                        )
                    ]
                ),
                chunk("", finish_reason="length"),
            ],
            id="at_the_token_limit_after_a_tool_call",
        ),
        pytest.param(
            [
                chunk("", role="assistant"),
                chunk(
                    tool_calls=[
                        _tool_call(
                            0,
                            '{"name": "Kitchen"}',
                            call_id="call_1",
                            name="HassTurnOn",
                        )
                    ]
                ),
                chunk("", finish_reason="content_filter"),
            ],
            id="filtered_after_a_tool_call",
        ),
    ],
)
@pytest.mark.parametrize("enable_assist", [True])
async def test_stream_ending_early(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    chunks: list[ChatCompletionChunk],
) -> None:
    """A cut stream fails the turn and runs no tool.

    A stream is cut when it ends without a finish reason, or when it has tool
    calls and ends for another reason than "stop" or "tool_calls", such as the
    token limit or a content filter: a call may lack its arguments, or the next
    call may be missing.
    """
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    tool_results = _RecordingResults({"call_1": "on"})
    mock_chat_log.mock_tool_results(tool_results)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks(chunks)
    )

    result = await conversation.async_converse(
        hass,
        "Turn on the kitchen",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )
    await hass.async_block_till_done()

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert (
        result.response.speech["plain"]["speech"]
        == "API returned an incomplete response"
    )
    assert tool_results.ran == []


async def test_answer_cut_at_the_token_limit(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """An answer without tool calls that stops at the token limit is still given."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=stream_chunks(
            [
                chunk("", role="assistant"),
                chunk("The kitchen light"),
                chunk(" is", finish_reason="length"),
            ]
        )
    )

    result = await conversation.async_converse(
        hass,
        "Turn on the kitchen",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ACTION_DONE
    assert result.response.speech["plain"]["speech"] == "The kitchen light is"


@pytest.mark.parametrize("enable_assist", [True])
async def test_error_after_the_finish_reason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """Tool calls do not run when the stream fails after its finish reason."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)
    tool_results = _RecordingResults({"call_1": "on"})
    mock_chat_log.mock_tool_results(tool_results)

    async def _interrupted_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield chunk("", role="assistant")
        yield chunk(
            tool_calls=[
                _tool_call(
                    0, '{"name": "Kitchen"}', call_id="call_1", name="HassTurnOn"
                )
            ]
        )
        yield chunk("", finish_reason="tool_calls")
        raise APIConnectionError(request=API_REQUEST)

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_interrupted_stream()
    )

    result = await conversation.async_converse(
        hass,
        "Turn on the kitchen",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )
    await hass.async_block_till_done()

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == "Error talking to API"
    assert tool_results.ran == []


async def test_openai_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """An OpenAIError from the SDK should surface an error conversation result."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    mock_openai_client.chat.completions.create.side_effect = OpenAIError("boom")

    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ERROR


@pytest.mark.parametrize(
    "error",
    [
        APITimeoutError(request=API_REQUEST),
        APIConnectionError(request=API_REQUEST),
        APIError("Stream interrupted", request=API_REQUEST, body=None),
    ],
    ids=["timeout", "connection", "api_error"],
)
async def test_error_while_streaming(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    error: OpenAIError,
) -> None:
    """An API error raised while the answer streams fails the request cleanly."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    async def _interrupted_stream() -> AsyncGenerator[ChatCompletionChunk]:
        yield chunk("", role="assistant")
        yield chunk("Hello")
        raise error

    mock_openai_client.chat.completions.create = AsyncMock(
        return_value=_interrupted_stream()
    )

    result = await conversation.async_converse(
        hass,
        "hello",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type == intent.IntentResponseType.ERROR
    assert result.response.speech["plain"]["speech"] == "Error talking to API"


async def test_stream_closed_when_the_turn_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
) -> None:
    """The stream is closed when the turn fails before reading it to the end."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    class _Stream:
        """A stream that only counts as closed when aclose() is called."""

        def __init__(self) -> None:
            self.items = answer_chunks("Hello", " there")
            self.read_to_the_end = False
            self.closed = False

        def __aiter__(self) -> _Stream:
            return self

        async def __anext__(self) -> ChatCompletionChunk:
            # A network stream waits for each chunk, which leaves the chat log
            # several loop passes to hand the delta to its listener
            for _ in range(5):
                await asyncio.sleep(0)
            if not self.items:
                self.read_to_the_end = True
                raise StopAsyncIteration
            return self.items.pop(0)

        async def aclose(self) -> None:
            self.closed = True

    stream = _Stream()

    def _failing_listener(
        chat_log: conversation.ChatLog, delta: dict[str, Any]
    ) -> None:
        if "content" in delta and delta.get("role") != "user":
            raise RuntimeError("Listener failed")

    mock_openai_client.chat.completions.create = AsyncMock(return_value=stream)
    mock_chat_log.delta_listener = _failing_listener

    with pytest.raises(RuntimeError, match="Listener failed"):
        await conversation.async_converse(
            hass,
            "hello",
            mock_chat_log.conversation_id,
            Context(),
            agent_id="conversation.meta_llama_3_3_70b_instruct",
        )

    assert not stream.read_to_the_end
    assert stream.closed


async def test_supported_languages(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """The conversation entity must advertise universal language support."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    agent = conversation.async_get_agent(
        hass, "conversation.meta_llama_3_3_70b_instruct"
    )
    assert agent is not None
    assert agent.supported_languages == MATCH_ALL


async def test_converse_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """A ConverseError from chat_log.async_provide_llm_data surfaces as ERROR."""
    await setup_integration(hass, mock_config_entry, mock_openai_client)

    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_LLM_HASS_API: "invalid_llm_api"},
    )
    await hass.async_block_till_done()

    result = await conversation.async_converse(
        hass,
        "hello",
        None,
        Context(),
        agent_id="conversation.meta_llama_3_3_70b_instruct",
    )

    assert result.response.response_type is intent.IntentResponseType.ERROR


def test_decode_tool_arguments_invalid_json() -> None:
    """Malformed tool-call JSON arguments raise HomeAssistantError."""
    with pytest.raises(HomeAssistantError, match="Unexpected tool argument response"):
        _decode_tool_arguments("{not-json")


def test_convert_content_unmapped() -> None:
    """Content that cannot be mapped to a Completions message returns None."""
    assert (
        _convert_content_to_chat_message(conversation.SystemContent(content="")) is None
    )
