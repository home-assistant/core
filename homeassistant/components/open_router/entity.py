"""Base entity for Open Router."""

import base64
from collections.abc import AsyncGenerator, AsyncIterable, Callable
import json
from mimetypes import guess_file_type
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import openai
from openai.types.chat import (
    ChatCompletionAssistantMessageParam,
    ChatCompletionChunk,
    ChatCompletionContentPartImageParam,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionToolMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.chat.chat_completion_message_function_tool_call_param import Function
from openai.types.shared_params import FunctionDefinition, ResponseFormatJSONSchema
from openai.types.shared_params.response_format_json_schema import JSONSchema
import probatio

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_MODEL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.json import json_dumps
from homeassistant.util import slugify

from . import OpenRouterConfigEntry
from .const import CONF_REASONING, CONF_WEB_SEARCH, DOMAIN, LOGGER
from .schema import adjust_schema

MAX_TOOL_ITERATIONS = 10


def _format_structured_output(
    name: str, schema: probatio.Schema, llm_api: llm.APIInstance | None
) -> JSONSchema:
    """Format the schema to be compatible with OpenRouter API."""
    result: JSONSchema = {
        "name": slugify(name)[:64] or "response",
        "strict": True,
    }
    result_schema = probatio.to_openapi(
        schema,
        custom_serializer=(
            llm_api.custom_serializer if llm_api else llm.selector_serializer
        ),
        openapi_version="3.1.0",
    )

    adjust_schema(result_schema)

    result["schema"] = result_schema
    return result


def _format_tool(
    tool: llm.Tool,
    custom_serializer: Callable[[Any], Any] | None,
) -> ChatCompletionFunctionToolParam:
    """Format tool specification."""
    unsupported_keys = {"oneOf", "anyOf", "allOf"}
    schema = probatio.to_openapi(
        tool.parameters, custom_serializer=custom_serializer, openapi_version="3.1.0"
    )
    schema = {k: v for k, v in schema.items() if k not in unsupported_keys}

    tool_spec = FunctionDefinition(
        name=tool.name,
        parameters=schema,
    )
    if tool.description:
        tool_spec["description"] = tool.description
    return ChatCompletionFunctionToolParam(type="function", function=tool_spec)


def _convert_content_to_chat_message(
    content: conversation.Content,
) -> ChatCompletionMessageParam | None:
    """Convert any native chat message for this agent to the native format."""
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
        return json.loads(arguments)
    except json.JSONDecodeError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="tool_args_parse_error",
            translation_placeholders={"error": str(err)},
        ) from err


async def _transform_stream(
    chunks: AsyncIterable[ChatCompletionChunk],
) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Transform the streamed completion chunks from OpenRouter to a ChatLog format."""
    is_role_emitted = False
    has_choices = False

    tool_calls: dict[int, dict[str, str]] = {}
    images: list[Any] = []

    async for chunk in chunks:
        if not chunk.choices:
            continue

        has_choices = True

        choice = chunk.choices[0]

        data: conversation.AssistantContentDeltaDict = {}

        if choice.delta.role == "assistant" and not is_role_emitted:
            is_role_emitted = True
            data["role"] = "assistant"

        if choice.delta.content is not None:
            data["content"] = choice.delta.content

        if choice.delta.tool_calls:
            for tool_call in choice.delta.tool_calls:
                current_tool_call = tool_calls.setdefault(
                    tool_call.index,
                    {
                        "id": "",
                        "name": "",
                        "arguments": "",
                    },
                )

                if tool_call.id:
                    current_tool_call["id"] = tool_call.id

                if tool_call.function and tool_call.function.name:
                    current_tool_call["name"] = tool_call.function.name

                if tool_call.function and tool_call.function.arguments:
                    current_tool_call["arguments"] = (
                        current_tool_call["arguments"] + tool_call.function.arguments
                    )

        # OpenRouter repeats the finish reason in the chunk carrying the usage,
        # so the tool calls are emitted only once.
        if choice.finish_reason == "tool_calls" and tool_calls:
            completed_tool_calls = [tool_calls[index] for index in sorted(tool_calls)]
            tool_calls.clear()

            data["tool_calls"] = [
                llm.ToolInput(
                    id=tool_call["id"],
                    tool_name=tool_call["name"],
                    tool_args=_decode_tool_arguments(tool_call["arguments"])
                    if tool_call["arguments"]
                    else {},
                )
                for tool_call in completed_tool_calls
            ]

        # OpenRouter returns generated images in a non-standard `images` field that
        # the OpenAI SDK preserves as an extra attribute.
        if delta_images := (choice.delta.model_extra or {}).get("images"):
            images.extend(delta_images)

        if data:
            yield data

    if images:
        yield {"native": images}

    if not has_choices:
        # pylint: disable-next=home-assistant-log-and-raise
        LOGGER.error("API returned empty choices")
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="empty_response"
        )


async def async_prepare_files_for_prompt(
    hass: HomeAssistant, files: list[tuple[Path, str | None]]
) -> list[ChatCompletionContentPartImageParam]:
    """Append files to a prompt.

    Caller needs to ensure that the files are allowed.
    """

    def append_files_to_content() -> list[ChatCompletionContentPartImageParam]:
        content: list[ChatCompletionContentPartImageParam] = []

        for file_path, mime_type in files:
            if not file_path.exists():
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="file_not_found",
                    translation_placeholders={"file_path": str(file_path)},
                )

            if mime_type is None:
                mime_type = guess_file_type(file_path)[0]

            if not mime_type or not mime_type.startswith(("image/", "application/pdf")):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="unsupported_file_type",
                    translation_placeholders={"file_path": str(file_path)},
                )

            base64_file = base64.b64encode(file_path.read_bytes()).decode("utf-8")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{base64_file}"},
                }
            )

        return content

    return await hass.async_add_executor_job(append_files_to_content)


class OpenRouterEntity(Entity):
    """Base entity for Open Router."""

    _attr_has_entity_name = True

    def __init__(self, entry: OpenRouterConfigEntry, subentry: ConfigSubentry) -> None:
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
        force_image: bool = False,
    ) -> None:
        """Generate an answer for the chat log."""

        model = self.model

        extra_body: dict[str, Any] = {
            "provider": {"require_parameters": True},
            "session_id": chat_log.conversation_id,
        }
        if force_image:
            extra_body["modalities"] = ["image", "text"]
        match self.subentry.data.get(CONF_REASONING):
            case "off":
                extra_body["reasoning"] = {"enabled": False}
            case "on":
                extra_body["reasoning"] = {"enabled": True}
            case None | "auto":
                pass
            case effort:
                extra_body["reasoning"] = {"effort": effort}

        tools: list[ChatCompletionFunctionToolParam | dict[str, Any]] = []
        if chat_log.llm_api:
            tools.extend(
                [
                    _format_tool(tool, chat_log.llm_api.custom_serializer)
                    for tool in chat_log.llm_api.tools
                ]
            )

        match self.subentry.data.get(CONF_WEB_SEARCH):
            case "plugin":
                model += ":online"
                LOGGER.debug("Using plugin web search mode: %s", model)
            case "tool":
                tools.append(
                    {"type": "openrouter:web_search", "parameters": {"engine": "auto"}}
                )
                LOGGER.debug("Using auto tool web search mode: %s", model)
            case "tool_native":
                tools.append(
                    {
                        "type": "openrouter:web_search",
                        "parameters": {"engine": "native"},
                    }
                )
                LOGGER.debug("Using native tool web search mode: %s", model)
            case "tool_exa":
                tools.append(
                    {"type": "openrouter:web_search", "parameters": {"engine": "exa"}}
                )
                LOGGER.debug("Using Exa tool web search mode: %s", model)
            case "tool_firecrawl":
                tools.append(
                    {
                        "type": "openrouter:web_search",
                        "parameters": {"engine": "firecrawl"},
                    }
                )
                LOGGER.debug("Using Firecrawl tool web search mode: %s", model)
            case "tool_parallel":
                tools.append(
                    {
                        "type": "openrouter:web_search",
                        "parameters": {"engine": "parallel"},
                    }
                )
                LOGGER.debug("Using Parallel tool web search mode: %s", model)
            case "tool_perplexity":
                tools.append(
                    {
                        "type": "openrouter:web_search",
                        "parameters": {"engine": "perplexity"},
                    }
                )
                LOGGER.debug("Using Perplexity tool web search mode: %s", model)

        if tools:
            extra_body["tools"] = tools

        model_args = {
            "model": model,
            "user": chat_log.conversation_id,
            "extra_headers": {
                "X-Title": "Home Assistant",
                "HTTP-Referer": "https://www.home-assistant.io/integrations/open_router",
            },
            "extra_body": extra_body,
        }

        model_args["messages"] = [
            m
            for content in chat_log.content
            if (m := _convert_content_to_chat_message(content))
        ]

        last_content = chat_log.content[-1]

        # Handle attachments by adding them to the last user message
        if last_content.role == "user" and last_content.attachments:
            last_message: ChatCompletionMessageParam = model_args["messages"][-1]
            assert last_message["role"] == "user" and isinstance(
                last_message["content"], str
            )
            # Encode files with base64 and append them to the text prompt
            files = await async_prepare_files_for_prompt(
                self.hass,
                [(a.path, a.mime_type) for a in last_content.attachments],
            )
            last_message["content"] = [
                {"type": "text", "text": last_message["content"]},
                *files,
            ]

        if structure:
            if TYPE_CHECKING:
                assert structure_name is not None
            model_args["response_format"] = ResponseFormatJSONSchema(
                type="json_schema",
                json_schema=_format_structured_output(
                    structure_name, structure, chat_log.llm_api
                ),
            )

        client = self.entry.runtime_data

        for _iteration in range(MAX_TOOL_ITERATIONS):
            try:
                result = await client.chat.completions.create(**model_args, stream=True)
            except openai.OpenAIError as err:
                # pylint: disable-next=home-assistant-log-and-raise
                LOGGER.error("Error talking to API: %s", err)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="api_error",
                    translation_placeholders={"error": str(err)},
                ) from err

            model_args["messages"].extend(
                [
                    msg
                    async for content in chat_log.async_add_delta_content_stream(
                        self.entity_id, _transform_stream(result)
                    )
                    if (msg := _convert_content_to_chat_message(content))
                ]
            )
            if not chat_log.unresponded_tool_results:
                break
