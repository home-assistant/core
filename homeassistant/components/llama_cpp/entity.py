"""Base entity for llama.cpp Conversation."""

import base64
from collections.abc import AsyncGenerator, Callable
import json
import logging
from typing import TYPE_CHECKING, Any, Literal, cast

from openai import AsyncOpenAI
from openai._streaming import AsyncStream
from openai._types import Omit
from openai.types import CompletionUsage
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionChunk,
    ChatCompletionContentPartParam,
    ChatCompletionContentPartTextParam,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessage,
    ChatCompletionMessageFunctionToolCall,
    ChatCompletionMessageParam,
    ChatCompletionMessageToolCallParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.chat.chat_completion_message_function_tool_call_param import Function
from openai.types.shared_params import FunctionDefinition, ResponseFormatJSONSchema
import probatio

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.json import json_dumps
from homeassistant.util import slugify

from .api import api_error_handler
from .const import (
    CONF_CHAT_MODEL,
    CONF_MAX_TOKENS,
    CONF_STREAMING,
    CONF_TEMPERATURE,
    CONF_TOP_P,
    DEFAULT_MODEL,
    DOMAIN,
    LOGGER,
    RECOMMENDED_MAX_TOKENS,
    RECOMMENDED_TEMPERATURE,
    RECOMMENDED_TOP_P,
)

if TYPE_CHECKING:
    from . import LlamaCppConfigEntry

# Max number of back and forth with the LLM to generate a response
MAX_TOOL_ITERATIONS = 10

_LOGGER = logging.getLogger(__name__)


def _format_structured_output(
    name: str, structure: probatio.Schema, llm_api: llm.APIInstance | None
) -> ResponseFormatJSONSchema:
    """Format structured output specification."""
    schema = probatio.to_openapi(
        structure,
        custom_serializer=(
            (llm_api and llm_api.custom_serializer) or llm.selector_serializer
        ),
        openapi_version="3.1.0",
    )
    return ResponseFormatJSONSchema(
        type="json_schema",
        json_schema={
            "name": slugify(name)[:64] or "response",
            # Strict mode requires every field, but structure fields are optional
            "strict": False,
            "schema": cast(dict[str, object], schema),
        },
    )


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
    """Convert any native chat message for this agent to the native format."""
    _LOGGER.debug("_convert_content_to_chat_message=%s", content)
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
                ChatCompletionMessageToolCallParam(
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
    LOGGER.warning("Could not convert message to OpenAI API: %s", content)
    return None


def _decode_tool_arguments(arguments: str) -> Any:
    """Decode tool call arguments."""
    try:
        return json.loads(arguments)
    except json.JSONDecodeError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="json_parse_error",
            translation_placeholders={"message": str(err)},
        ) from err


async def _transform_response(
    message: ChatCompletionMessage,
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Transform the OpenAI API message to a ChatLog format."""
    data: conversation.AssistantContentDeltaDict = {
        "role": message.role,
        "content": message.content,
    }
    if message.tool_calls:
        data["tool_calls"] = [
            llm.ToolInput(
                id=tool_call.id,
                tool_name=tool_call.function.name,
                tool_args=_decode_tool_arguments(tool_call.function.arguments),
            )
            for tool_call in message.tool_calls
            if isinstance(tool_call, ChatCompletionMessageFunctionToolCall)
        ]
    yield data


def _convert_content_to_param(
    content: conversation.Content,
) -> ChatCompletionMessageParam:
    """Convert any native chat message for this agent to the native format."""
    if isinstance(content, conversation.ToolResultContent):
        return ChatCompletionToolMessageParam(
            role="tool",
            tool_call_id=content.tool_call_id,
            content=json_dumps(
                {"data": content.result.data, "error": content.result.error}
            ),
        )
    if not isinstance(content, conversation.AssistantContent) or not content.tool_calls:
        if isinstance(content, conversation.SystemContent):
            return ChatCompletionSystemMessageParam(
                role="system",
                content=content.content or "",
            )
        return cast(
            ChatCompletionMessageParam,
            {"role": content.role, "content": content.content or ""},
        )

    return ChatCompletionAssistantMessageParam(
        role="assistant",
        content=content.content,
        tool_calls=[
            ChatCompletionMessageToolCallParam(
                id=tool_call.id,
                function=Function(
                    arguments=json_dumps(tool_call.tool_args),
                    name=tool_call.tool_name,
                ),
                type="function",
            )
            for tool_call in content.tool_calls
        ],
    )


def _token_stats_from_usage(usage: CompletionUsage) -> conversation.TokenStats:
    """Convert OpenAI-compatible completion usage to normalized TokenStats."""
    prompt_details = usage.prompt_tokens_details
    completion_details = usage.completion_tokens_details
    thought_tokens = (
        completion_details.reasoning_tokens or 0 if completion_details else 0
    )
    return conversation.TokenStats(
        input_tokens=usage.prompt_tokens,
        cached_input_tokens=(
            prompt_details.cached_tokens or 0 if prompt_details else 0
        ),
        cache_creation_input_tokens=(
            prompt_details.cache_write_tokens if prompt_details else None
        ),
        output_tokens=max(usage.completion_tokens - thought_tokens, 0),
        thought_tokens=thought_tokens,
    )


async def _transform_stream(
    chat_log: conversation.ChatLog,
    result: AsyncStream[ChatCompletionChunk],
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Transform an OpenAI delta stream into HA format."""
    current_tool_call: dict[str, Any] | None = None
    yielded_role = False
    last_usage: CompletionUsage | None = None

    try:
        async for chunk in result:
            LOGGER.debug("Received chunk: %s", chunk)
            if chunk.usage is not None:
                last_usage = chunk.usage
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            # The chunk that carries finish_reason can still carry a delta: some
            # servers send the last words or the last piece of tool call arguments
            # with it, so the delta is handled before the stream ends.
            delta = choice.delta

            if current_tool_call is None and not delta.tool_calls:
                yield_dict: conversation.AssistantContentDeltaDict = {}
                if not yielded_role and delta.role == "assistant":
                    yield_dict["role"] = "assistant"
                    yielded_role = True
                if delta.content is not None:
                    yield_dict["content"] = delta.content
                if yield_dict:
                    yield yield_dict
            for delta_tool_call in delta.tool_calls or ():
                if not delta_tool_call.function:
                    continue
                if (
                    current_tool_call
                    and delta_tool_call.index == current_tool_call["index"]
                ):
                    current_tool_call["tool_args"] += (
                        delta_tool_call.function.arguments or ""
                    )
                else:
                    if current_tool_call:
                        yield {
                            "tool_calls": [
                                llm.ToolInput(
                                    id=current_tool_call["id"],
                                    tool_name=current_tool_call["tool_name"],
                                    tool_args=_decode_tool_arguments(
                                        current_tool_call["tool_args"]
                                    ),
                                )
                            ]
                        }
                    current_tool_call = {
                        "index": delta_tool_call.index,
                        "id": delta_tool_call.id,
                        "tool_name": delta_tool_call.function.name,
                        "tool_args": delta_tool_call.function.arguments or "",
                    }

            if choice.finish_reason and current_tool_call:
                yield {
                    "tool_calls": [
                        llm.ToolInput(
                            id=current_tool_call["id"],
                            tool_name=current_tool_call["tool_name"],
                            tool_args=_decode_tool_arguments(
                                current_tool_call["tool_args"]
                            )
                            if current_tool_call["tool_args"]
                            else {},
                        )
                    ]
                }
                current_tool_call = None
    finally:
        if last_usage is not None:
            chat_log.async_trace(
                {"stats": _token_stats_from_usage(last_usage).as_dict()}
            )


class LlamaCppBaseLLMEntity(Entity):
    """llama.cpp base LLM entity."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry: LlamaCppConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the entity."""
        self.entry = entry
        self.subentry = subentry
        self._attr_unique_id = subentry.subentry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="llama.cpp",
            model=subentry.data.get(CONF_CHAT_MODEL, DEFAULT_MODEL),
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    async def _async_handle_chat_log(
        self,
        chat_log: conversation.ChatLog,
        structure_name: str | None = None,
        structure: probatio.Schema | None = None,
    ) -> None:
        """Generate an answer for the chat log."""
        options = self.subentry.data

        tools: list[ChatCompletionFunctionToolParam] | None = None
        if chat_log.llm_api:
            tools = [
                _format_tool(tool, chat_log.llm_api.custom_serializer)
                for tool in chat_log.llm_api.tools
            ]

        model: str = options.get(CONF_CHAT_MODEL, DEFAULT_MODEL)

        last_content = chat_log.content[-1]
        attachment_content = (
            last_content
            if isinstance(last_content, conversation.UserContent)
            and last_content.attachments
            else None
        )
        messages = [
            m
            for content in (
                chat_log.content[:-1] if attachment_content else chat_log.content
            )
            if (m := _convert_content_to_chat_message(content))
        ]
        if attachment_content:
            parts: list[ChatCompletionContentPartParam] = []
            if attachment_content.content:
                parts.append(
                    ChatCompletionContentPartTextParam(
                        type="text", text=attachment_content.content
                    )
                )
            parts.extend(
                await async_prepare_files_for_prompt(
                    self.hass, attachment_content.attachments or []
                )
            )
            messages.append(ChatCompletionUserMessageParam(role="user", content=parts))

        response_format: ResponseFormatJSONSchema | Omit = Omit()
        if structure:
            response_format = _format_structured_output(
                structure_name or "", structure, chat_log.llm_api
            )

        client: AsyncOpenAI = self.entry.runtime_data
        streaming = bool(
            self.entry.data.get(CONF_STREAMING, options.get(CONF_STREAMING, False))
        )

        async def async_complete(
            request_tools: list[ChatCompletionFunctionToolParam] | None,
            request_format: ResponseFormatJSONSchema | Omit,
        ) -> None:
            """Send the messages and add the answer to the chat log."""
            with api_error_handler():
                result = await client.chat.completions.create(
                    messages=messages,
                    model=model,
                    tools=request_tools or Omit(),
                    response_format=request_format,
                    max_tokens=cast(
                        int, options.get(CONF_MAX_TOKENS, RECOMMENDED_MAX_TOKENS)
                    ),
                    top_p=cast(float, options.get(CONF_TOP_P, RECOMMENDED_TOP_P)),
                    temperature=cast(
                        float, options.get(CONF_TEMPERATURE, RECOMMENDED_TEMPERATURE)
                    ),
                    user=chat_log.conversation_id,
                    stream=cast(Any, streaming),
                    stream_options={"include_usage": True} if streaming else Omit(),
                )

            convert_message: Callable[[Any], Any]
            async_generator: AsyncGenerator[conversation.AssistantContentDeltaDict]
            if streaming:
                convert_message = _convert_content_to_param
                async_generator = _transform_stream(
                    chat_log,
                    cast(AsyncStream[ChatCompletionChunk], result),
                )
            else:
                completion = cast(ChatCompletion, result)
                if completion.usage is not None:
                    chat_log.async_trace(
                        {"stats": _token_stats_from_usage(completion.usage).as_dict()}
                    )
                convert_message = _convert_content_to_chat_message
                async_generator = _transform_response(completion.choices[0].message)

            # Streamed responses raise API errors while being consumed
            with api_error_handler():
                messages.extend(
                    [
                        msg
                        async for content in chat_log.async_add_delta_content_stream(
                            self.entity_id, async_generator
                        )
                        if (msg := convert_message(content))
                    ]
                )

        # A grammar-constrained response cannot call tools, so tools and the
        # structured answer are requested separately
        structured_after_tools = bool(tools) and not isinstance(response_format, Omit)

        for _iteration in range(MAX_TOOL_ITERATIONS):
            await async_complete(
                tools, Omit() if structured_after_tools else response_format
            )
            if not chat_log.unresponded_tool_results:
                break

        if structured_after_tools:
            last_message = messages[-1]
            if last_message["role"] == "assistant" and not last_message.get(
                "tool_calls"
            ):
                # llama.cpp rejects a trailing assistant message (prefill) with a
                # structured response_format
                messages.pop()
            content_count = len(chat_log.content)
            await async_complete(None, response_format)
            if len(chat_log.content) == content_count:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="response_not_found"
                )


async def async_prepare_files_for_prompt(
    hass: HomeAssistant, attachments: list[conversation.Attachment]
) -> list[ChatCompletionContentPartParam]:
    """Prepare image attachments for OpenAI-compatible API.

    Caller needs to ensure that the files are allowed.
    """

    def append_files_to_content() -> list[ChatCompletionContentPartParam]:
        content: list[ChatCompletionContentPartParam] = []

        for attachment in attachments:
            if not attachment.mime_type.startswith("image/"):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="unsupported_file_type",
                    translation_placeholders={"file_path": str(attachment.path)},
                )
            if not attachment.path.exists():
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="file_not_found",
                    translation_placeholders={"file_path": str(attachment.path)},
                )

            base64_file = base64.b64encode(attachment.path.read_bytes()).decode("utf-8")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{attachment.mime_type};base64,{base64_file}",
                        "detail": "auto",
                    },
                }
            )

        return content

    return await hass.async_add_executor_job(append_files_to_content)
