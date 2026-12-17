"""Base entity for OpenAI."""

import base64
from collections.abc import AsyncGenerator, Callable, Iterable
import json
from mimetypes import guess_file_type
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Literal, cast

from chatgpt_connect import ChatGPTError, ErrorKind, normalize_error, provider_error
import openai
from openai._streaming import AsyncStream
from openai.types.responses import (
    EasyInputMessageParam,
    FunctionToolParam,
    ResponseCodeInterpreterToolCall,
    ResponseCodeInterpreterToolCallParam,
    ResponseCompletedEvent,
    ResponseErrorEvent,
    ResponseFailedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseFunctionCallArgumentsDoneEvent,
    ResponseFunctionToolCall,
    ResponseFunctionToolCallParam,
    ResponseFunctionWebSearch,
    ResponseFunctionWebSearchParam,
    ResponseIncompleteEvent,
    ResponseInputFileParam,
    ResponseInputImageParam,
    ResponseInputMessageContentListParam,
    ResponseInputParam,
    ResponseInputTextParam,
    ResponseOutputItemAddedEvent,
    ResponseOutputItemDoneEvent,
    ResponseOutputMessage,
    ResponseReasoningItem,
    ResponseReasoningItemParam,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseStreamEvent,
    ResponseTextDeltaEvent,
    ToolChoiceTypesParam,
    ToolParam,
    WebSearchToolParam,
)
from openai.types.responses.namespace_tool_param import (
    NamespaceToolParam,
    Tool as NamespacedTool,
)
from openai.types.responses.response_code_interpreter_tool_call_param import (
    Output as CodeInterpreterOutputParam,
)
from openai.types.responses.response_create_params import (
    Reasoning,
    ResponseCreateParamsStreaming,
)
from openai.types.responses.response_input_param import (
    FunctionCallOutput,
    ImageGenerationCall as ImageGenerationCallParam,
)
from openai.types.responses.response_output_item import ImageGenerationCall
from openai.types.responses.tool_param import (
    CodeInterpreter,
    CodeInterpreterContainerCodeInterpreterToolAuto,
    ImageGeneration,
)
from openai.types.responses.web_search_tool_param import UserLocation
from openai.types.shared import ReasoningEffort
import probatio

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir, llm
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.json import json_dumps
from homeassistant.util import slugify

from .chatgpt import uses_chatgpt
from .const import (
    CONF_CHAT_MODEL,
    CONF_CODE_INTERPRETER,
    CONF_IMAGE_MODEL,
    CONF_MAX_TOKENS,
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
    DOMAIN,
    LOGGER,
    RECOMMENDED_CHAT_MODEL,
    RECOMMENDED_IMAGE_MODEL,
    RECOMMENDED_MAX_TOKENS,
    RECOMMENDED_PRO_MODE,
    RECOMMENDED_REASONING_SUMMARY,
    RECOMMENDED_SERVICE_TIER,
    RECOMMENDED_STORE_RESPONSES,
    RECOMMENDED_STT_MODEL,
    RECOMMENDED_TEMPERATURE,
    RECOMMENDED_TOP_P,
    RECOMMENDED_VERBOSITY,
    RECOMMENDED_WEB_SEARCH_CONTEXT_SIZE,
    RECOMMENDED_WEB_SEARCH_INLINE_CITATIONS,
    UNSUPPORTED_EXTENDED_CACHE_RETENTION_MODELS,
)
from .model_options import ModelCapabilities
from .schema import adjust_schema

if TYPE_CHECKING:
    from . import OpenAIConfigEntry


# Max number of back and forth with the LLM to generate a response
MAX_TOOL_ITERATIONS = 10


def _format_structured_output(
    schema: probatio.Schema, llm_api: llm.APIInstance | None
) -> dict[str, Any]:
    """Format the schema to be compatible with OpenAI API."""
    result: dict[str, Any] = probatio.to_openapi(
        schema,
        custom_serializer=(
            llm_api.custom_serializer if llm_api else llm.selector_serializer
        ),
        openapi_version="3.1.0",
    )

    adjust_schema(result)

    return result


def _format_tool(
    tool: llm.Tool, custom_serializer: Callable[[Any], Any] | None
) -> FunctionToolParam:
    """Format tool specification."""
    unsupported_keys = {"oneOf", "anyOf", "allOf", "enum", "not"}
    schema = probatio.to_openapi(
        tool.parameters, custom_serializer=custom_serializer, openapi_version="3.1.0"
    )
    if unsupported_keys.intersection(schema):
        schema = {k: v for k, v in schema.items() if k not in unsupported_keys}

    return FunctionToolParam(
        type="function",
        name=tool.name,
        parameters=schema,
        description=tool.description,
        strict=False,
    )


def _assist_tools(
    llm_api: llm.APIInstance | None, namespace: str | None
) -> list[ToolParam]:
    """Group Assist tools under the plan namespace when needed."""
    if not llm_api or not llm_api.tools:
        return []
    functions = [
        _format_tool(tool, llm_api.custom_serializer) for tool in llm_api.tools
    ]
    if namespace is None:
        return [*functions]
    return [
        NamespaceToolParam(
            type="namespace",
            name=namespace,
            description="Home Assistant tools",
            tools=cast(Iterable[NamespacedTool], functions),
        )
    ]


def _function_call(
    tool_call: llm.ToolInput, namespace: str | None
) -> ResponseFunctionToolCallParam:
    """Replay a tool call in the same namespace as its definition."""
    call = ResponseFunctionToolCallParam(
        type="function_call",
        name=tool_call.tool_name,
        arguments=json_dumps(tool_call.tool_args),
        call_id=tool_call.id,
    )
    if namespace:
        call["namespace"] = namespace
    return call


def _convert_content_to_param(
    chat_content: Iterable[conversation.Content],
    *,
    namespace: str | None = None,
) -> ResponseInputParam:
    """Convert any native chat message for this agent to the native format."""
    messages: ResponseInputParam = []
    reasoning_summary: list[str] = []
    web_search_calls: dict[str, ResponseFunctionWebSearchParam] = {}
    code_interpreter_calls: dict[str, llm.ToolInput] = {}

    for content in chat_content:
        if isinstance(content, conversation.ToolResultContent):
            if (
                content.tool_name == "web_search_call"
                and content.tool_call_id in web_search_calls
            ):
                web_search_call = web_search_calls.pop(content.tool_call_id)
                web_search_call["status"] = content.result.data.get(  # type: ignore[typeddict-item]
                    "status", "completed"
                )
                messages.append(web_search_call)
            elif (
                content.tool_name == "code_interpreter"
                and content.tool_call_id in code_interpreter_calls
            ):
                tool_call = code_interpreter_calls.pop(content.tool_call_id)
                messages.append(
                    ResponseCodeInterpreterToolCallParam(
                        type="code_interpreter_call",
                        id=tool_call.id,
                        code=tool_call.tool_args["code"],
                        container_id=cast(str, content.result.data["container_id"]),
                        outputs=cast(
                            list[CodeInterpreterOutputParam] | None,
                            content.result.data["output"],
                        ),
                        status=content.result.data["status"],  # type: ignore[typeddict-item]
                    )
                )
            else:
                messages.append(
                    FunctionCallOutput(
                        type="function_call_output",
                        call_id=content.tool_call_id,
                        output=json_dumps(
                            {
                                "data": content.result.data,
                                "error": content.result.error,
                            }
                        ),
                    )
                )
            continue

        if content.content:
            role: Literal["user", "assistant", "system", "developer"] = content.role
            if role == "system":
                role = "developer"
            messages.append(
                EasyInputMessageParam(
                    type="message", role=role, content=content.content
                )
            )

        if not isinstance(content, conversation.AssistantContent):
            continue

        for tool_call in content.tool_calls or ():
            if (
                tool_call.external
                and tool_call.tool_name == "web_search_call"
                and "action" in tool_call.tool_args
            ):
                web_search_calls[tool_call.id] = ResponseFunctionWebSearchParam(
                    type="web_search_call",
                    id=tool_call.id,
                    action=tool_call.tool_args["action"],
                    status="completed",
                )
            elif tool_call.external and tool_call.tool_name == "code_interpreter":
                code_interpreter_calls[tool_call.id] = tool_call
            else:
                messages.append(_function_call(tool_call, namespace))

        if content.thinking_content:
            reasoning_summary.append(content.thinking_content)

        if isinstance(content.native, ResponseReasoningItem):
            messages.append(
                ResponseReasoningItemParam(
                    type="reasoning",
                    id=content.native.id,
                    summary=(
                        [
                            {
                                "type": "summary_text",
                                "text": summary,
                            }
                            for summary in reasoning_summary
                        ]
                        if content.thinking_content
                        else []
                    ),
                    encrypted_content=content.native.encrypted_content,
                )
            )
            reasoning_summary = []
        elif isinstance(content.native, ImageGenerationCall):
            messages.append(cast(ImageGenerationCallParam, content.native.to_dict()))

    return messages


def _check_response(
    chat_log: conversation.ChatLog,
    event: ResponseCompletedEvent | ResponseIncompleteEvent | ResponseFailedEvent,
    *,
    chatgpt: bool,
) -> None:
    """Trace usage for every terminal event, including unsuccessful responses."""
    response = event.response
    if usage := response.usage:
        chat_log.async_trace(
            {
                "stats": {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                }
            }
        )

    if isinstance(event, ResponseFailedEvent):
        if chatgpt:
            raise provider_error(response.error.code if response.error else None)
        reason = response.error.message if response.error else "unknown reason"
        raise HomeAssistantError(f"OpenAI response failed: {reason}")

    if isinstance(event, ResponseIncompleteEvent):
        details = response.incomplete_details
        reason = details.reason if details and details.reason else "unknown reason"
        if reason == "max_output_tokens":
            reason = "max output tokens reached"
        elif reason == "content_filter":
            reason = "content filter triggered"
        raise HomeAssistantError(f"OpenAI response incomplete: {reason}")


async def _transform_stream(
    chat_log: conversation.ChatLog,
    stream: AsyncStream[ResponseStreamEvent],
    remove_citations: bool = False,
    *,
    chatgpt: bool = False,
) -> AsyncGenerator[
    conversation.AssistantContentDeltaDict | conversation.ToolResultContentDeltaDict
]:
    """Transform an OpenAI delta stream into HA format."""
    last_summary_index = None
    last_role: Literal["assistant", "tool_result"] | None = None

    # Non-reasoning models don't follow our request to remove citations, so we remove
    # them manually here. They always follow the same pattern: the citation is always
    # in parentheses in Markdown format, the citation is always in a single delta event,
    # and sometimes the closing parenthesis is split into a separate delta event.
    remove_parentheses: bool = False
    citation_regexp = re.compile(r"\(\[([^\]]+)\]\((https?:\/\/[^\)]+)\)")

    async for event in stream:
        LOGGER.debug("Received event: %s", event)

        if isinstance(event, ResponseOutputItemAddedEvent):
            if isinstance(event.item, ResponseFunctionToolCall):
                current_tool_call = event.item
            # Start each tool call in its own message so Assist can execute it immediately.
            if (
                isinstance(
                    event.item, (ResponseFunctionToolCall, ResponseOutputMessage)
                )
                or (
                    isinstance(event.item, ResponseReasoningItem)
                    and last_summary_index is not None
                )  # Subsequent ResponseReasoningItem
                or last_role != "assistant"
            ):
                yield {"role": "assistant"}
                last_role = "assistant"
                last_summary_index = None
        elif isinstance(event, ResponseOutputItemDoneEvent):
            if isinstance(event.item, ResponseReasoningItem):
                yield {
                    "native": ResponseReasoningItem(
                        type="reasoning",
                        id=event.item.id,
                        summary=[],  # Remove summaries
                        encrypted_content=event.item.encrypted_content,
                    )
                }
                last_summary_index = len(event.item.summary) - 1
            elif isinstance(event.item, ResponseCodeInterpreterToolCall):
                yield {
                    "tool_calls": [
                        llm.ToolInput(
                            id=event.item.id,
                            tool_name="code_interpreter",
                            tool_args={"code": event.item.code},
                            external=True,
                        )
                    ]
                }
                yield {
                    "role": "tool_result",
                    "tool_call_id": event.item.id,
                    "tool_name": "code_interpreter",
                    "result": llm.ToolResult(
                        data={
                            "container_id": event.item.container_id,
                            "output": (
                                [output.to_dict() for output in event.item.outputs]  # type: ignore[misc]
                                if event.item.outputs is not None
                                else None
                            ),
                            "status": event.item.status,
                        },
                        error=event.item.status == "failed",
                    ),
                }
                last_role = "tool_result"
            elif isinstance(event.item, ResponseFunctionWebSearch):
                yield {
                    "tool_calls": [
                        llm.ToolInput(
                            id=event.item.id,
                            tool_name="web_search_call",
                            tool_args={
                                "action": event.item.action.to_dict()
                                if event.item.action is not None
                                else None,
                            },
                            external=True,
                        )
                    ]
                }
                yield {
                    "role": "tool_result",
                    "tool_call_id": event.item.id,
                    "tool_name": "web_search_call",
                    "result": llm.ToolResult(
                        data={"status": event.item.status},
                        error=event.item.status == "failed",
                    ),
                }
                last_role = "tool_result"
            elif isinstance(event.item, ImageGenerationCall):
                if last_summary_index is not None:
                    yield {"role": "assistant"}
                    last_role = "assistant"
                    last_summary_index = None
                yield {"native": event.item}
                last_summary_index = -1  # Trigger new assistant message on next turn
        elif isinstance(event, ResponseTextDeltaEvent):
            data = event.delta
            if remove_parentheses:
                data = data.removeprefix(")")
                remove_parentheses = False
            elif remove_citations and (match := citation_regexp.search(data)):
                match_start, match_end = match.span()
                # remove leading space if any
                if data[match_start - 1 : match_start] == " ":
                    match_start -= 1
                # remove closing parenthesis:
                if data[match_end : match_end + 1] == ")":
                    match_end += 1
                else:
                    remove_parentheses = True
                data = data[:match_start] + data[match_end:]
            if data:
                yield {"content": data}
        elif isinstance(event, ResponseReasoningSummaryTextDeltaEvent):
            # OpenAI can output several reasoning summaries
            # in a single ResponseReasoningItem. We split them as separate
            # AssistantContent messages. Only last of them will have
            # the reasoning `native` field set.
            if (
                last_summary_index is not None
                and event.summary_index != last_summary_index
            ):
                yield {"role": "assistant"}
                last_role = "assistant"
            last_summary_index = event.summary_index
            yield {"thinking_content": event.delta}
        elif isinstance(event, ResponseFunctionCallArgumentsDeltaEvent):
            current_tool_call.arguments += event.delta
        elif isinstance(event, ResponseFunctionCallArgumentsDoneEvent):
            current_tool_call.status = "completed"
            yield {
                "tool_calls": [
                    llm.ToolInput(
                        id=current_tool_call.call_id,
                        tool_name=current_tool_call.name,
                        tool_args=json.loads(current_tool_call.arguments),
                    )
                ]
            }
        elif isinstance(
            event,
            (ResponseCompletedEvent, ResponseIncompleteEvent, ResponseFailedEvent),
        ):
            _check_response(chat_log, event, chatgpt=chatgpt)
            if (
                event.response.output
                and isinstance(
                    message := event.response.output[-1], ResponseOutputMessage
                )
                and message.status == "completed"
                and message.content
                and all(
                    part.type == "output_text" and part.text == ""
                    for part in message.content
                )
            ):
                yield {"content": ""}
        elif isinstance(event, ResponseErrorEvent):
            if chatgpt:
                raise provider_error(event.code)
            raise HomeAssistantError(f"OpenAI response error: {event.message}")


def _suppress_citations(messages: ResponseInputParam) -> None:
    """Ask the model to omit web search citations from spoken answers."""
    system_message = cast(EasyInputMessageParam, messages[0])
    content = system_message["content"]
    if isinstance(content, str):
        content = [ResponseInputTextParam(type="input_text", text=content)]
    system_message["content"] = [
        *content,
        ResponseInputTextParam(
            type="input_text",
            text="When doing a web search, do not include source citations",
        ),
    ]


def _use_fallback_tier(
    model_args: ResponseCreateParamsStreaming, err: openai.RateLimitError
) -> bool:
    """Switch to a supported fallback only for retryable API tier errors."""
    tier = model_args.get("service_tier")
    if tier == "flex" and "resource unavailable" in (err.message or "").lower():
        LOGGER.info("Flex tier unavailable, retrying with default tier")
        model_args["service_tier"] = "default"
        return True
    if tier == "ultrafast" and err.code == "rate_limit_exceeded":
        LOGGER.info("Ultrafast tier rate limited, retrying with priority tier")
        model_args["service_tier"] = "priority"
        return True
    return False


class OpenAIBaseLLMEntity(Entity):
    """OpenAI conversation agent."""

    _attr_has_entity_name = True
    _attr_name: str | None = None

    def __init__(self, entry: OpenAIConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the entity."""
        self.entry = entry
        self.subentry = subentry
        self._attr_unique_id = subentry.subentry_id
        default_model = (
            RECOMMENDED_STT_MODEL
            if subentry.subentry_type == "stt"
            else RECOMMENDED_CHAT_MODEL
        )
        self._model = ModelCapabilities(
            subentry.data.get(CONF_CHAT_MODEL, default_model),
            chatgpt=uses_chatgpt(entry),
        )
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="OpenAI",
            model=self._model.name,
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    def _model_args(
        self, messages: ResponseInputParam, conversation_id: str
    ) -> ResponseCreateParamsStreaming:
        """Build the shared request before applying API-key-only options."""
        options = self.subentry.data
        model = self._model
        args = ResponseCreateParamsStreaming(
            model=model.name, input=messages, store=False, stream=True
        )
        reasoning: Reasoning = {}
        if model.supports_reasoning:
            reasoning["effort"] = cast(
                ReasoningEffort,
                model.reasoning_effort(options.get(CONF_REASONING_EFFORT)),
            )
            summary = options.get(CONF_REASONING_SUMMARY, RECOMMENDED_REASONING_SUMMARY)
            if summary != "off":
                reasoning["summary"] = summary
            if model.supports_pro_mode and options.get(
                CONF_PRO_MODE, RECOMMENDED_PRO_MODE
            ):
                reasoning["mode"] = "pro"
            args["reasoning"] = reasoning
        if model.supports_verbosity:
            args["text"] = {
                "verbosity": options.get(CONF_VERBOSITY, RECOMMENDED_VERBOSITY)
            }

        if model.chatgpt:
            return args

        args["max_output_tokens"] = options.get(CONF_MAX_TOKENS, RECOMMENDED_MAX_TOKENS)
        args["safety_identifier"] = conversation_id
        args["prompt_cache_key"] = self.subentry.subentry_id
        args["service_tier"] = options.get(CONF_SERVICE_TIER, RECOMMENDED_SERVICE_TIER)
        args["store"] = options.get(CONF_STORE_RESPONSES, RECOMMENDED_STORE_RESPONSES)
        if model.supports_sampling(reasoning.get("effort")):
            args["top_p"] = options.get(CONF_TOP_P, RECOMMENDED_TOP_P)
            args["temperature"] = options.get(CONF_TEMPERATURE, RECOMMENDED_TEMPERATURE)
        if model.name.startswith(("gpt-5.6", "gpt-6")):
            args["prompt_cache_options"] = {"ttl": "30m"}
        elif not model.name.startswith(
            tuple(UNSUPPORTED_EXTENDED_CACHE_RETENTION_MODELS)
        ):
            args["prompt_cache_retention"] = "24h"
        return args

    def _web_search_tool(self) -> WebSearchToolParam:
        """Include approximate location only when explicitly enabled."""
        options = self.subentry.data
        web_search = WebSearchToolParam(
            type="web_search",
            search_context_size=options.get(
                CONF_WEB_SEARCH_CONTEXT_SIZE, RECOMMENDED_WEB_SEARCH_CONTEXT_SIZE
            ),
        )
        if not self._model.chatgpt and options.get(CONF_WEB_SEARCH_USER_LOCATION):
            web_search["user_location"] = UserLocation(
                type="approximate",
                city=options.get(CONF_WEB_SEARCH_CITY, ""),
                region=options.get(CONF_WEB_SEARCH_REGION, ""),
                country=options.get(CONF_WEB_SEARCH_COUNTRY, ""),
                timezone=options.get(CONF_WEB_SEARCH_TIMEZONE, ""),
            )
        return web_search

    def _image_tool(self, effort: str | None) -> ImageGeneration:
        """Choose the image model and supported quality settings."""
        options = self.subentry.data
        image_model = options.get(CONF_IMAGE_MODEL, RECOMMENDED_IMAGE_MODEL)
        image_tool = ImageGeneration(
            type="image_generation",
            model=image_model,
            output_format="png",
        )
        if image_model.startswith("gpt-image-2.6"):
            match effort:
                case "none" | "minimal":
                    image_tool["complexity"] = "low"
                case "xhigh" | "max":
                    image_tool["complexity"] = "high"
        if image_model in ("gpt-image-1", "gpt-image-1.5"):
            image_tool["input_fidelity"] = "high"
        return image_tool

    async def _async_handle_chat_log(
        self,
        chat_log: conversation.ChatLog,
        structure_name: str | None = None,
        structure: probatio.Schema | None = None,
        force_image: bool = False,
        max_iterations: int = MAX_TOOL_ITERATIONS,
    ) -> None:
        """Generate an answer for the chat log."""
        options = self.subentry.data
        namespace = "home_assistant" if self._model.chatgpt else None
        messages = _convert_content_to_param(chat_log.content, namespace=namespace)
        model_args = self._model_args(messages, chat_log.conversation_id)
        tools = _assist_tools(chat_log.llm_api, namespace)
        remove_citations = False
        if self._model.supports_web_search and options.get(CONF_WEB_SEARCH):
            tools.append(self._web_search_tool())
            if not options.get(
                CONF_WEB_SEARCH_INLINE_CITATIONS,
                RECOMMENDED_WEB_SEARCH_INLINE_CITATIONS,
            ):
                _suppress_citations(messages)
                # o-series models obey the instruction without post-processing.
                remove_citations = not self._model.name.startswith("o")

        if self._model.supports_code_interpreter and options.get(CONF_CODE_INTERPRETER):
            tools.append(
                CodeInterpreter(
                    type="code_interpreter",
                    container=CodeInterpreterContainerCodeInterpreterToolAuto(
                        type="auto"
                    ),
                )
            )
            model_args["include"] = ["code_interpreter_call.outputs"]

        if force_image:
            reasoning = model_args.get("reasoning") or {}
            tools.append(self._image_tool(reasoning.get("effort")))
            # Follow-up prompts reference the stored image by conversation ID.
            model_args["store"] = True
            model_args["tool_choice"] = ToolChoiceTypesParam(type="image_generation")

        if tools:
            model_args["tools"] = tools

        last_content = chat_log.content[-1]

        # Handle attachments by adding them to the last user message
        if last_content.role == "user" and last_content.attachments:
            files = await async_prepare_files_for_prompt(
                self.hass,
                [(a.path, a.mime_type) for a in last_content.attachments],
            )
            last_message = messages[-1]
            assert (
                last_message["type"] == "message"
                and last_message["role"] == "user"
                and isinstance(last_message["content"], str)
            )
            last_message["content"] = [
                {"type": "input_text", "text": last_message["content"]},
                *files,
            ]

        if structure and structure_name:
            model_args.setdefault("text", {})["format"] = {
                "type": "json_schema",
                "name": slugify(structure_name),
                "schema": _format_structured_output(structure, chat_log.llm_api),
                "strict": True,
            }

        client = self.entry.runtime_data

        # To prevent infinite loops, we limit the number of iterations
        for _iteration in range(max_iterations):
            try:
                stream = await client.responses.create(**model_args)

                content_stream = chat_log.async_add_delta_content_stream(
                    self.entity_id,
                    _transform_stream(
                        chat_log, stream, remove_citations, chatgpt=self._model.chatgpt
                    ),
                )
                messages.extend(
                    _convert_content_to_param(
                        [content async for content in content_stream],
                        namespace=namespace,
                    )
                )
            except (openai.OpenAIError, ChatGPTError) as err:
                if isinstance(err, openai.RateLimitError) and _use_fallback_tier(
                    model_args, err
                ):
                    continue
                raise self._response_error(err) from err

            if not chat_log.unresponded_tool_results:
                break

    def _response_error(
        self, err: openai.OpenAIError | ChatGPTError
    ) -> HomeAssistantError:
        """Report failures in terms of the account used for this request."""
        if self._model.chatgpt:
            return self._chatgpt_error(err)

        if isinstance(err, openai.RateLimitError):
            LOGGER.error("Rate limited by OpenAI: %s", err)
            return HomeAssistantError("Rate limited or insufficient funds")
        if isinstance(err, openai.APIError) and err.type == "insufficient_quota":
            LOGGER.error("Insufficient funds for OpenAI: %s", err)
            return HomeAssistantError("Insufficient funds for OpenAI")
        if "Verify Organization" in str(err):
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"organization_verification_required_{self.entry.entry_id}",
                config_entry_id=self.entry.entry_id,
                is_fixable=False,
                is_persistent=False,
                learn_more_url="https://help.openai.com/en/articles/10910291-api-organization-verification",
                severity=ir.IssueSeverity.WARNING,
                translation_key="organization_verification_required",
                translation_placeholders={
                    "platform_settings": "https://platform.openai.com/settings/organization/general"
                },
            )

        LOGGER.error("Error talking to OpenAI: %s", err)
        return HomeAssistantError("Error talking to OpenAI")

    def _chatgpt_error(
        self, err: openai.OpenAIError | ChatGPTError
    ) -> HomeAssistantError:
        """Only ask for a new sign-in after losing access to the account."""
        error = normalize_error(err)
        if error.kind is ErrorKind.AUTHENTICATION:
            self.entry.async_start_reauth(self.hass)
        elif error.kind is not ErrorKind.LIMIT:
            LOGGER.error(
                "ChatGPT request failed (status %s, code %s)",
                error.status,
                error.code or error.kind,
            )
        key = {
            ErrorKind.AUTHENTICATION: "chatgpt_sign_in",
            ErrorKind.LIMIT: "chatgpt_limit",
            ErrorKind.INELIGIBLE: "chatgpt_ineligible",
            ErrorKind.REQUEST: "chatgpt_request",
            ErrorKind.UNSUPPORTED: "chatgpt_request",
            ErrorKind.UNAVAILABLE: "chatgpt_unavailable",
        }[error.kind]
        return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)


async def async_prepare_files_for_prompt(
    hass: HomeAssistant, files: list[tuple[Path, str | None]]
) -> ResponseInputMessageContentListParam:
    """Append files to a prompt.

    Caller needs to ensure that the files are allowed.
    """

    def append_files_to_content() -> ResponseInputMessageContentListParam:
        content: ResponseInputMessageContentListParam = []

        for file_path, mime_type in files:
            if not file_path.exists():
                raise HomeAssistantError(f"`{file_path}` does not exist")

            if mime_type is None:
                mime_type = guess_file_type(file_path)[0]

            if not mime_type or not mime_type.startswith(("image/", "application/pdf")):
                raise HomeAssistantError(
                    "Only images and PDF are supported by the OpenAI API,"
                    f"`{file_path}` is not an image file or PDF"
                )

            base64_file = base64.b64encode(file_path.read_bytes()).decode("utf-8")

            if mime_type.startswith("image/"):
                content.append(
                    ResponseInputImageParam(
                        type="input_image",
                        image_url=f"data:{mime_type};base64,{base64_file}",
                        detail="auto",
                    )
                )
            elif mime_type.startswith("application/pdf"):
                content.append(
                    ResponseInputFileParam(
                        type="input_file",
                        filename=str(file_path),
                        file_data=f"data:{mime_type};base64,{base64_file}",
                    )
                )

        return content

    return await hass.async_add_executor_job(append_files_to_content)
