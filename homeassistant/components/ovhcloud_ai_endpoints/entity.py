"""Base entity for OVHcloud AI Endpoints."""

from collections.abc import AsyncGenerator, AsyncIterable, Callable
from contextlib import aclosing
import json
from typing import Any, Literal

import openai
from openai.types.chat import (
    ChatCompletionAssistantMessageParam,
    ChatCompletionChunk,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.chat.chat_completion_chunk import ChoiceDelta
from openai.types.chat.chat_completion_message_function_tool_call_param import Function
from openai.types.shared_params import FunctionDefinition
import probatio

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_MODEL
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.json import json_dumps
from homeassistant.util import slugify
from homeassistant.util.json import json_loads

from . import OVHcloudAIEndpointsConfigEntry
from .const import DOMAIN, LOGGER

MAX_TOOL_ITERATIONS = 10

_THINK_START = "<think>"
_THINK_END = "</think>"


def _format_tool(
    tool: llm.Tool,
    custom_serializer: Callable[[Any], Any] | None,
) -> ChatCompletionFunctionToolParam:
    """Format tool specification."""
    tool_spec = FunctionDefinition(
        name=tool.name,
        parameters=probatio.to_openapi(
            tool.parameters,
            custom_serializer=custom_serializer,
            openapi_version="3.1.0",
        ),
    )
    if tool.description:
        tool_spec["description"] = tool.description
    return ChatCompletionFunctionToolParam(type="function", function=tool_spec)


def _convert_content_to_chat_message(
    content: conversation.Content,
) -> ChatCompletionMessageParam | None:
    """Convert chat message for this agent to the native format."""
    LOGGER.debug("_convert_content_to_chat_message=%s", content)
    if isinstance(content, conversation.ToolResultContent):
        return ChatCompletionToolMessageParam(
            role="tool",
            tool_call_id=content.tool_call_id,
            content=json_dumps(
                {"data": content.result.data, "error": content.result.error}
            ),
        )

    role: Literal["user", "assistant", "system"] = content.role
    if role == "system" and content.content:
        return ChatCompletionSystemMessageParam(role="system", content=content.content)

    if role == "user" and content.content:
        return ChatCompletionUserMessageParam(role="user", content=content.content)

    if role == "assistant":
        param = ChatCompletionAssistantMessageParam(
            role="assistant",
            content=content.content,
        )
        if isinstance(content, conversation.AssistantContent) and content.tool_calls:
            param["tool_calls"] = [
                ChatCompletionMessageFunctionToolCallParam(
                    type="function",
                    id=tool_call.id,
                    function=Function(
                        arguments=json_dumps(tool_call.tool_args),
                        name=tool_call.tool_name,
                    ),
                )
                for tool_call in content.tool_calls
            ]
        return param
    LOGGER.warning("Could not convert message to Completions API: %s", content)
    return None


def _decode_tool_arguments(arguments: str) -> Any:
    """Decode tool call arguments."""
    try:
        return json_loads(arguments)
    except json.JSONDecodeError as err:
        raise HomeAssistantError(f"Unexpected tool argument response: {err}") from err


def _reasoning_text(delta: ChoiceDelta) -> str | None:
    """Return the reasoning text that the server keeps out of the content.

    ``reasoning`` comes from OpenRouter, and vLLM >= 0.16.0 with a
    ``reasoning_parser`` configured, following OpenAI's recommendation for
    gpt-oss. ``reasoning_content`` comes from the DeepSeek API, and vLLM < 0.16.0
    with a ``reasoning_parser`` configured.
    """
    extras = delta.model_extra or {}
    for key in ("reasoning", "reasoning_content"):
        value = extras.get(key)
        if isinstance(value, str) and value:
            return value
    return None


class _ThinkBlockSplitter:
    """Split the ``<think>…</think>`` block that opens streamed content.

    Reasoning models on vLLM without a ``reasoning_parser`` set write their
    reasoning first in the content, between these tags. The content is held
    back while it can still open such a block, and the block until it closes.
    """

    def __init__(self) -> None:
        """Initialize the splitter."""
        self._held: str | None = ""
        self._strip = False

    def feed(self, text: str) -> tuple[str, str]:
        """Return the content and the thinking text that can be emitted."""
        if self._held is None:
            # Drop the whitespace between the block and the answer
            if self._strip:
                text = text.lstrip()
                self._strip = not text
            return text, ""
        self._held += text
        opening = self._held.lstrip()
        if not opening.startswith(_THINK_START):
            if _THINK_START.startswith(opening):
                return "", ""
            return self.flush()
        end = opening.find(_THINK_END)
        if end == -1:
            return "", ""
        self._held = None
        content = opening[end + len(_THINK_END) :].lstrip()
        self._strip = not content
        return content, opening[len(_THINK_START) : end].strip()

    def flush(self, *, raw: bool = False) -> tuple[str, str]:
        """Stop splitting, and return the content and thinking text held back.

        With ``raw``, the text held back is returned as content, as it is.
        """
        held, self._held = self._held or "", None
        opening = held.lstrip()
        if not raw and opening.startswith(_THINK_START):
            # The answer ended in its reasoning, for example at a token limit
            return "", opening[len(_THINK_START) :].strip()
        return held, ""


async def _transform_stream(
    chunks: AsyncIterable[ChatCompletionChunk],
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Transform the streamed completion chunks to the ChatLog format."""
    think_block = _ThinkBlockSplitter()
    tool_calls: dict[int, dict[str, str]] = {}
    has_choices = False
    has_output = False
    finish_reason: str | None = None

    yield {"role": "assistant"}

    async for chunk in chunks:
        LOGGER.debug("Received chunk: %s", chunk)
        if not chunk.choices:
            continue
        has_choices = True
        choice = chunk.choices[0]
        if choice.finish_reason is not None:
            finish_reason = choice.finish_reason

        for tool_call in choice.delta.tool_calls or ():
            current = tool_calls.setdefault(
                tool_call.index, {"id": "", "name": "", "arguments": ""}
            )
            if tool_call.id:
                current["id"] = tool_call.id
            if tool_call.function and tool_call.function.name:
                current["name"] = tool_call.function.name
            if tool_call.function and tool_call.function.arguments:
                current["arguments"] += tool_call.function.arguments

        content = thinking = ""
        if reasoning := _reasoning_text(choice.delta):
            # The server keeps the reasoning out of the content, so the
            # content is taken as it is, including the text held back
            content, thinking = think_block.flush(raw=True)
            thinking += reasoning
        if choice.delta.content:
            content_part, thinking_part = think_block.feed(choice.delta.content)
            content += content_part
            thinking += thinking_part
        data: conversation.AssistantContentDeltaDict = {}
        if content:
            data["content"] = content
        if thinking:
            data["thinking_content"] = thinking
        if data:
            has_output = True
            yield data

    if not has_choices:
        # pylint: disable-next=home-assistant-log-and-raise
        LOGGER.error("API returned empty choices")
        raise HomeAssistantError("API returned empty response")

    # Every answer ends with a finish reason: a stream without one is treated as cut.
    # Tool calls only run after a normal ending. At the token limit, a call may
    # lack its arguments, or the next call may be missing, and other endings,
    # such as a content filter or an aborted request, can stop them as early.
    if finish_reason is None or (
        tool_calls and finish_reason not in ("stop", "tool_calls")
    ):
        raise HomeAssistantError("API returned an incomplete response")

    data = {}
    content, thinking = think_block.flush()
    if content:
        data["content"] = content
    if thinking:
        data["thinking_content"] = thinking
    # The tool calls run only once the whole answer has arrived
    if tool_calls:
        data["tool_calls"] = [
            llm.ToolInput(
                id=call["id"],
                tool_name=call["name"],
                tool_args=_decode_tool_arguments(call["arguments"])
                if call["arguments"]
                else {},
            )
            for _, call in sorted(tool_calls.items())
        ]
    if not data and not has_output:
        # An empty answer is a silent response
        data["content"] = ""
    if data:
        yield data


class OVHcloudAIEndpointsEntity(Entity):
    """Base entity for OVHcloud AI Endpoints."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: OVHcloudAIEndpointsConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Initialize the entity."""
        self.entry = entry
        self.subentry = subentry
        self.model = subentry.data[CONF_MODEL]
        self._attr_unique_id = subentry.subentry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    async def _async_handle_chat_log(
        self,
        chat_log: conversation.ChatLog,
        structure_name: str | None = None,
        structure: probatio.Schema | None = None,
    ) -> None:
        """Generate an answer for the chat log."""
        model_args: dict[str, Any] = {
            "model": self.model,
        }

        tools: list[ChatCompletionFunctionToolParam] | None = None
        if chat_log.llm_api:
            tools = [
                _format_tool(tool, chat_log.llm_api.custom_serializer)
                for tool in chat_log.llm_api.tools
            ]

        if tools:
            model_args["tools"] = tools

        model_args["messages"] = [
            m
            for content in chat_log.content
            if (m := _convert_content_to_chat_message(content))
        ]

        if structure is not None:
            model_args["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": slugify(structure_name or "response")[:64] or "response",
                    "schema": probatio.to_openapi(
                        structure,
                        custom_serializer=(
                            chat_log.llm_api.custom_serializer
                            if chat_log.llm_api
                            else llm.selector_serializer
                        ),
                        openapi_version="3.1.0",
                    ),
                },
            }

        client = self.entry.runtime_data

        for _iteration in range(MAX_TOOL_ITERATIONS):
            # The stream raises API errors while it is read, not only when
            # the request is sent
            try:
                stream = await client.chat.completions.create(**model_args, stream=True)
                # Close the response even when the turn stops reading it early
                async with aclosing(stream):
                    model_args["messages"].extend(
                        [
                            msg
                            async for content in chat_log.async_add_delta_content_stream(
                                self.entity_id, _transform_stream(stream)
                            )
                            if (msg := _convert_content_to_chat_message(content))
                        ]
                    )
            except openai.OpenAIError as err:
                # pylint: disable-next=home-assistant-log-and-raise
                LOGGER.error("Error talking to API: %s", err)
                raise HomeAssistantError("Error talking to API") from err

            if not chat_log.unresponded_tool_results:
                break
