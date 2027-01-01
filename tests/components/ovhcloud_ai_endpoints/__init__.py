"""Tests for the OVHcloud AI Endpoints integration."""

from collections.abc import AsyncGenerator, Iterable
from typing import Any, Literal
from unittest.mock import AsyncMock

from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import (
    Choice,
    ChoiceDelta,
    ChoiceDeltaToolCall,
)
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant


async def setup_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_openai_client: AsyncMock,
) -> None:
    """Fixture for setting up the component."""
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_openai_client.chat.completions.create.reset_mock()


def chunk(
    content: str | None = None,
    *,
    role: Literal["assistant"] | None = None,
    tool_calls: list[ChoiceDeltaToolCall] | None = None,
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter"]
    | None = None,
    **extras: Any,
) -> ChatCompletionChunk:
    """Build a streamed chunk; extras are delta fields such as reasoning."""
    return ChatCompletionChunk(
        id="chatcmpl-1234567890ABCDEFGHIJKLMNOPQRS",
        choices=[
            Choice(
                index=0,
                delta=ChoiceDelta(
                    content=content, role=role, tool_calls=tool_calls, **extras
                ),
                finish_reason=finish_reason,
            )
        ],
        created=1700000000,
        model="Meta-Llama-3_3-70B-Instruct",
        object="chat.completion.chunk",
    )


def answer_chunks(*parts: str) -> list[ChatCompletionChunk]:
    """Build the chunks of an answer, shaped like the endpoint streams them."""
    return [
        chunk("", role="assistant"),
        *(chunk(part) for part in parts),
        chunk("", finish_reason="stop"),
    ]


async def stream_chunks(
    chunks: Iterable[ChatCompletionChunk],
) -> AsyncGenerator[ChatCompletionChunk]:
    """Stream chunks like the client does."""
    for item in chunks:
        yield item
