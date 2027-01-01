"""Conversation chat log."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
import logging
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

import probatio

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers import chat_session, frame, intent, llm, template
from homeassistant.util.dt import utcnow
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import JsonObjectType

from . import trace
from .const import DOMAIN, ChatLogEventType
from .models import ConversationInput, ConversationResult

DATA_CHAT_LOGS: HassKey[dict[str, ChatLog]] = HassKey("conversation_chat_logs")
DATA_SUBSCRIPTIONS: HassKey[
    list[Callable[[str, ChatLogEventType, dict[str, Any]], None]]
] = HassKey("conversation_chat_log_subscriptions")
LOGGER = logging.getLogger(__name__)

current_chat_log: ContextVar[ChatLog | None] = ContextVar(
    "current_chat_log", default=None
)


@callback
def async_subscribe_chat_logs(
    hass: HomeAssistant,
    callback_func: Callable[[str, ChatLogEventType, dict[str, Any]], None],
) -> Callable[[], None]:
    """Subscribe to all chat logs."""
    subscriptions = hass.data.get(DATA_SUBSCRIPTIONS)
    if subscriptions is None:
        subscriptions = []
        hass.data[DATA_SUBSCRIPTIONS] = subscriptions

    subscriptions.append(callback_func)

    @callback
    def unsubscribe() -> None:
        """Unsubscribe from chat logs."""
        subscriptions.remove(callback_func)

    return unsubscribe


@callback
def _async_notify_subscribers(
    hass: HomeAssistant,
    conversation_id: str,
    event_type: ChatLogEventType,
    data: dict[str, Any],
) -> None:
    """Notify subscribers of a chat log event."""
    if subscriptions := hass.data.get(DATA_SUBSCRIPTIONS):
        for callback_func in subscriptions:
            callback_func(conversation_id, event_type, data)


@contextmanager
def async_get_chat_log(
    hass: HomeAssistant,
    session: chat_session.ChatSession,
    user_input: ConversationInput | None = None,
    *,
    chat_log_delta_listener: Callable[[ChatLog, dict], None] | None = None,
) -> Generator[ChatLog]:
    """Return chat log for a specific chat session."""
    agent_id = (user_input.agent_id if user_input else None) or DOMAIN

    # If a chat log is already active and it's the requested conversation ID,
    # return that. We won't update the last updated time in this case.
    if (
        chat_log := current_chat_log.get()
    ) and chat_log.conversation_id == session.conversation_id:
        if chat_log_delta_listener is not None:
            raise RuntimeError(
                "Cannot attach chat log delta listener unless initial caller"
            )
        if (
            user_input is not None
            and user_input.audio is None
            and (
                (content := chat_log.content[-1]).role != "user"
                or content.content != user_input.text
            )
        ):
            chat_log.async_add_user_content(UserContent(content=user_input.text))

        try:
            yield chat_log
        finally:
            chat_log.async_trace_turn()
        return

    all_chat_logs = hass.data.get(DATA_CHAT_LOGS)
    if all_chat_logs is None:
        all_chat_logs = {}
        hass.data[DATA_CHAT_LOGS] = all_chat_logs

    if chat_log := all_chat_logs.get(session.conversation_id):
        if chat_log.turn_active:
            raise ConversationBusyError(session.conversation_id)
        is_new_log = False
    else:
        chat_log = ChatLog(hass, session.conversation_id)
        is_new_log = True
        all_chat_logs[session.conversation_id] = chat_log

    chat_log.turn_start = len(chat_log.content)
    if user_input is not None and user_input.audio is not None:
        # The agent adds the transcript, which may come after its response
        chat_log.transcript_index = chat_log.turn_start
        chat_log.end_audio_input = user_input.audio.async_end_input
    elif user_input is not None:
        user_content = UserContent(content=user_input.text)
        if is_new_log:
            chat_log.content.append(user_content)
        else:
            chat_log.async_add_user_content(user_content)

    if is_new_log:
        _async_notify_subscribers(
            hass,
            session.conversation_id,
            ChatLogEventType.CREATED,
            {"chat_log": chat_log.as_dict()},
        )

    if chat_log_delta_listener:
        chat_log.delta_listener = chat_log_delta_listener

    last_message = chat_log.content[-1]

    token = current_chat_log.set(chat_log)
    chat_log.turn_active = True
    try:
        yield chat_log
    except (Exception, asyncio.CancelledError) as err:
        chat_log.async_add_error(agent_id, err)
        raise
    finally:
        chat_log.transcript_index = None
        chat_log._async_end_audio_input()  # noqa: SLF001
        chat_log.turn_active = False
        current_chat_log.reset(token)
        chat_log.delta_listener = None

        if chat_log.content[-1] is last_message and user_input is not None:
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(agent_id=agent_id, content="(no response)")
            )
        chat_log.async_trace_turn()

        if not is_new_log:
            _async_notify_subscribers(
                hass,
                session.conversation_id,
                ChatLogEventType.UPDATED,
                {"chat_log": chat_log.as_dict()},
            )
        elif chat_log.content[-1] is last_message:
            all_chat_logs.pop(session.conversation_id)
            _async_notify_subscribers(
                hass,
                session.conversation_id,
                ChatLogEventType.DELETED,
                {},
            )
        else:

            @callback
            def do_cleanup() -> None:
                """Handle cleanup."""
                all_chat_logs.pop(session.conversation_id)
                _async_notify_subscribers(
                    hass,
                    session.conversation_id,
                    ChatLogEventType.DELETED,
                    {},
                )

            session.async_on_cleanup(do_cleanup)


class ConverseError(HomeAssistantError):
    """Error during initialization of conversation.

    The chat log stores the underlying error.
    """

    def __init__(
        self, message: str, conversation_id: str, response: intent.IntentResponse
    ) -> None:
        """Initialize the error."""
        super().__init__(message)
        self.conversation_id = conversation_id
        self.response = response

    def as_conversation_result(self) -> ConversationResult:
        """Return the error as a conversation result."""
        return ConversationResult(
            response=self.response,
            conversation_id=self.conversation_id,
        )


class ConversationBusyError(HomeAssistantError):
    """Error when another turn of the conversation is in progress."""

    def __init__(self, conversation_id: str) -> None:
        """Initialize the error."""
        super().__init__("This conversation is busy with another message")
        self.conversation_id = conversation_id


@dataclass(frozen=True)
class SystemContent:
    """Base class for chat messages."""

    role: Literal["system"] = field(init=False, default="system")
    content: str
    created: datetime = field(init=False, default_factory=utcnow)

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the content."""
        return {
            "role": self.role,
            "content": self.content,
            "created": self.created,
        }


@dataclass(frozen=True)
class UserContent:
    """Assistant content."""

    role: Literal["user"] = field(init=False, default="user")
    content: str
    attachments: list[Attachment] | None = field(default=None)
    created: datetime = field(init=False, default_factory=utcnow)

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the content."""
        result: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
            "created": self.created,
        }
        if self.attachments:
            result["attachments"] = [
                attachment.as_dict() for attachment in self.attachments
            ]
        return result


@dataclass(frozen=True)
class Attachment:
    """Attachment for a chat message."""

    media_content_id: str
    """Media content ID of the attachment."""

    mime_type: str
    """MIME type of the attachment."""

    path: Path
    """Path to the attachment on disk."""

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the attachment."""
        return {
            "media_content_id": self.media_content_id,
            "mime_type": self.mime_type,
            "path": str(self.path),
        }


@dataclass(frozen=True)
class AssistantContent:
    """Assistant content."""

    role: Literal["assistant"] = field(init=False, default="assistant")
    agent_id: str
    content: str | None = None
    thinking_content: str | None = None
    tool_calls: list[llm.ToolInput] | None = None
    native: Any = None
    created: datetime = field(init=False, default_factory=utcnow)

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the content."""
        result: dict[str, Any] = {
            "role": self.role,
            "agent_id": self.agent_id,
            "created": self.created,
        }
        if self.content is not None:
            result["content"] = self.content
        if self.thinking_content:
            result["thinking_content"] = self.thinking_content
        if self.tool_calls:
            result["tool_calls"] = self.tool_calls
        return result


@dataclass(frozen=True)
class ToolResultContent:
    """Tool result content."""

    role: Literal["tool_result"] = field(init=False, default="tool_result")
    agent_id: str
    tool_call_id: str
    tool_name: str
    result: llm.ToolResult
    created: datetime = field(init=False, default_factory=utcnow)

    @property
    def tool_result(self) -> JsonObjectType:
        """Return the data of the result.

        Deprecated compatibility shim: the result is available as `result`.
        It can be removed in HA Core 2027.11.
        """
        frame.report_usage(
            "accesses `ToolResultContent.tool_result`, which is deprecated; "
            "use `ToolResultContent.result` instead",
            breaks_in_ha_version="2027.11.0",
            core_behavior=frame.ReportBehavior.ERROR,
            core_integration_behavior=frame.ReportBehavior.ERROR,
            custom_integration_behavior=frame.ReportBehavior.LOG,
            exclude_integrations={DOMAIN},
        )
        return self.result.data

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the content."""
        return {
            "role": self.role,
            "agent_id": self.agent_id,
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "result": asdict(self.result),
            # Deprecated, can be removed in HA Core 2027.11.
            "tool_result": self.result.data,
            "created": self.created,
        }


type Content = SystemContent | UserContent | AssistantContent | ToolResultContent


class AssistantContentDeltaDict(TypedDict, total=False):
    """Partial content to define an AssistantContent."""

    role: Literal["assistant"]
    content: str | None
    thinking_content: str | None
    tool_calls: list[llm.ToolInput] | None
    native: Any


class ToolResultContentDeltaDict(TypedDict, total=False):
    """Tool result content."""

    role: Literal["tool_result"]
    tool_call_id: str
    tool_name: str
    result: llm.ToolResult
    tool_result: JsonObjectType


@dataclass
class ChatLog:
    """Class holding the chat history of a specific conversation."""

    hass: HomeAssistant
    conversation_id: str
    content: list[Content] = field(default_factory=lambda: [SystemContent(content="")])
    extra_system_prompt: str | None = None
    llm_api: llm.APIInstance | None = None
    _llm_api_key: tuple[Any, ...] | None = None
    delta_listener: Callable[[ChatLog, dict], None] | None = None
    llm_input_provided_index = 0
    created: datetime = field(init=False, default_factory=utcnow)
    turn_active: bool = field(default=False, init=False, repr=False)
    turn_start: int = field(default=0, init=False, repr=False)
    transcript_index: int | None = field(default=None, init=False, repr=False)
    """Where the transcript of the spoken audio of this turn goes."""
    end_audio_input: Callable[[], None] | None = field(
        default=None, init=False, repr=False
    )
    """Ends the spoken input of this turn once the agent responds."""

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the chat log."""
        return {
            "conversation_id": self.conversation_id,
            "continue_conversation": self.continue_conversation,
            "content": [c.as_dict() for c in self.content],
            "created": self.created,
        }

    @property
    def continue_conversation(self) -> bool:
        """Return whether the conversation should continue."""
        if not self.content:
            return False

        last_msg = self.content[-1]

        return (
            last_msg.role == "assistant"
            and last_msg.content is not None
            and last_msg.content.strip().endswith(
                (
                    "?",
                    ";",  # Greek question mark
                    "？",  # Chinese question mark
                    "؟",  # Arabic question mark
                )
            )
        )

    @property
    def unresponded_tool_results(self) -> bool:
        """Return if there are unresponded tool results."""
        return self.content[-1].role == "tool_result"

    @callback
    def async_add_user_content(self, content: UserContent) -> None:
        """Add user content to the log.

        The transcript of spoken audio goes to the start of its turn, also when
        the agent only has it after it started to answer.
        """
        LOGGER.debug("Adding user content: %s", content)
        index = self.transcript_index
        self.transcript_index = None
        if (index is None) or (index == len(self.content)):
            self.content.append(content)
            event_type = ChatLogEventType.CONTENT_ADDED
            event_data: dict[str, Any] = {"content": content.as_dict()}
        else:
            self.content.insert(index, content)
            if index <= self.llm_input_provided_index:
                self.llm_input_provided_index += 1
            # Subscribers only append added content
            event_type = ChatLogEventType.UPDATED
            event_data = {"chat_log": self.as_dict()}
        if self.delta_listener:
            self.delta_listener(self, content.as_dict())
        _async_notify_subscribers(
            self.hass, self.conversation_id, event_type, event_data
        )

    @callback
    def async_add_error(self, agent_id: str, error: BaseException) -> None:
        """Add the error that ended a turn as assistant content."""
        # The chat log adds the cause before it raises ConverseError.
        if isinstance(error, ConverseError):
            return
        error_text = str(error) or type(error).__name__
        # LLM providers refuse a tool call without a result.
        answered: set[str] = set()
        index = len(self.content) - 1
        while isinstance(content := self.content[index], ToolResultContent):
            answered.add(content.tool_call_id)
            index -= 1
        if isinstance(content, AssistantContent) and content.tool_calls:
            for tool_call in content.tool_calls:
                if tool_call.id in answered or (
                    # The provider handles its own tools, but sentence
                    # triggers are sent to it as a regular tool call.
                    tool_call.external and tool_call.tool_name != "trigger_sentence"
                ):
                    continue
                self.async_add_assistant_content_without_tools(
                    ToolResultContent(
                        agent_id=content.agent_id,
                        tool_call_id=tool_call.id,
                        tool_name=tool_call.tool_name,
                        result=llm.ToolResult(
                            data={
                                "error": type(error).__name__,
                                "error_text": error_text,
                            },
                            error=True,
                        ),
                    )
                )

        self.async_add_assistant_content_without_tools(
            AssistantContent(agent_id=agent_id, content=f"Error: {error_text}")
        )

    @callback
    def _async_end_audio_input(self) -> None:
        """End the spoken input of the turn, as the agent heard the user."""
        if (end_audio_input := self.end_audio_input) is not None:
            self.end_audio_input = None
            end_audio_input()

    @callback
    def async_add_assistant_content_without_tools(
        self, content: AssistantContent | ToolResultContent
    ) -> None:
        """Add assistant content to the log.

        Allows assistant content without tool calls or with external tool calls only,
        as well as tool results for the external tools.
        """
        LOGGER.debug("Adding assistant content: %s", content)
        if (
            isinstance(content, AssistantContent)
            and content.tool_calls is not None
            and any(not tool_call.external for tool_call in content.tool_calls)
        ):
            raise ValueError("Non-external tool calls not allowed")
        self._async_end_audio_input()
        self.content.append(content)
        _async_notify_subscribers(
            self.hass,
            self.conversation_id,
            ChatLogEventType.CONTENT_ADDED,
            {"content": content.as_dict()},
        )

    async def async_add_assistant_content(
        self,
        content: AssistantContent | ToolResultContent,
        /,
        tool_call_tasks: dict[str, asyncio.Task] | None = None,
    ) -> AsyncGenerator[ToolResultContent]:
        """Add assistant content and execute tool calls.

        tool_call_tasks can contain tasks for tool calls
        that are already in progress.

        This method is an async generator and will yield
        the tool results as they come in.
        """
        LOGGER.debug("Adding assistant content: %s", content)
        self._async_end_audio_input()
        self.content.append(content)
        _async_notify_subscribers(
            self.hass,
            self.conversation_id,
            ChatLogEventType.CONTENT_ADDED,
            {"content": content.as_dict()},
        )

        if (
            not isinstance(content, AssistantContent)
            or content.tool_calls is None
            or all(tool_call.external for tool_call in content.tool_calls)
        ):
            return

        if self.llm_api is None:
            raise ValueError("No LLM API configured")

        if tool_call_tasks is None:
            tool_call_tasks = {}
        for tool_input in content.tool_calls:
            if tool_input.id not in tool_call_tasks and not tool_input.external:
                tool_call_tasks[tool_input.id] = self.hass.async_create_task(
                    self.llm_api.async_call_tool(tool_input),
                    name=f"llm_tool_{tool_input.id}",
                )

        for tool_input in content.tool_calls:
            if tool_input.external:
                continue

            LOGGER.debug(
                "Tool call: %s(%s)", tool_input.tool_name, tool_input.tool_args
            )

            try:
                tool_result = await tool_call_tasks[tool_input.id]
            except (HomeAssistantError, probatio.Invalid) as e:
                error_data: JsonObjectType = {"error": type(e).__name__}
                if str(e):
                    error_data["error_text"] = str(e)
                tool_result = llm.ToolResult(data=error_data, error=True)
            LOGGER.debug("Tool response: %s", tool_result)

            response_content = ToolResultContent(
                agent_id=content.agent_id,
                tool_call_id=tool_input.id,
                tool_name=tool_input.tool_name,
                result=tool_result,
            )
            self.content.append(response_content)
            _async_notify_subscribers(
                self.hass,
                self.conversation_id,
                ChatLogEventType.CONTENT_ADDED,
                {
                    "content": response_content.as_dict(),
                },
            )
            yield response_content

    async def _async_read_delta_stream(
        self,
        stream: AsyncIterable[AssistantContentDeltaDict | ToolResultContentDeltaDict],
        deltas: asyncio.Queue[
            AssistantContentDeltaDict | ToolResultContentDeltaDict | None
        ],
        tool_call_tasks: dict[str, asyncio.Task],
    ) -> None:
        """Read the stream into the queue and start its tool calls.

        The stream is also read while the results of a message are awaited,
        so the tool calls of later messages start right away.
        """
        try:
            async for delta in stream:
                self._async_end_audio_input()
                # ToolResultContentDeltaDict will always have a role
                if delta.get("role", "assistant") != "assistant":
                    deltas.put_nowait(delta)
                    continue

                tool_calls = cast(AssistantContentDeltaDict, delta).get("tool_calls")
                for tool_call in tool_calls or ():
                    if tool_call.external:
                        continue
                    if self.llm_api is None:
                        raise ValueError("No LLM API configured")

                    tool_call_tasks[tool_call.id] = self.hass.async_create_task(
                        self.llm_api.async_call_tool(tool_call),
                        name=f"llm_tool_{tool_call.id}",
                    )
                deltas.put_nowait(delta)
        finally:
            deltas.put_nowait(None)

    async def async_add_delta_content_stream(
        self,
        agent_id: str,
        stream: AsyncIterable[AssistantContentDeltaDict | ToolResultContentDeltaDict],
    ) -> AsyncGenerator[AssistantContent | ToolResultContent]:
        """Stream content into the chat log.

        Returns a generator with all content that was added
        to the chat log.

        stream iterates over dictionaries with optional keys
        role, content and tool_calls.

        When a delta contains a role key, the current message
        is considered complete and a new message is started.

        The keys content and tool_calls will be concatenated
        if they appear multiple times.

        An explicit empty content string is preserved as a silent response.
        """
        current_content: str | None = None
        current_thinking_content = ""
        current_native: Any = None
        current_tool_calls: list[llm.ToolInput] = []
        tool_call_tasks: dict[str, asyncio.Task] = {}

        deltas: asyncio.Queue[
            AssistantContentDeltaDict | ToolResultContentDeltaDict | None
        ] = asyncio.Queue()

        read_task = self.hass.async_create_task(
            self._async_read_delta_stream(stream, deltas, tool_call_tasks),
            name=f"chat_log_stream_{self.conversation_id}",
        )
        try:
            while (delta := await deltas.get()) is not None:
                LOGGER.debug("Received delta: %s", delta)

                # Indicates update to current message
                if "role" not in delta:
                    # ToolResultContentDeltaDict will always have a role
                    assistant_delta = cast(AssistantContentDeltaDict, delta)
                    if (delta_content := assistant_delta.get("content")) is not None:
                        current_content = (current_content or "") + delta_content
                    if delta_thinking_content := assistant_delta.get(
                        "thinking_content"
                    ):
                        current_thinking_content += delta_thinking_content
                    if delta_native := assistant_delta.get("native"):
                        if current_native is not None:
                            raise RuntimeError(
                                "Native content already set, cannot overwrite"
                            )
                        current_native = delta_native
                    if delta_tool_calls := assistant_delta.get("tool_calls"):
                        current_tool_calls += delta_tool_calls
                    if self.delta_listener:
                        if filtered_delta := {
                            k: v for k, v in assistant_delta.items() if k != "native"
                        }:
                            # We do not want to send the native content to the listener
                            # as it is not JSON serializable
                            self.delta_listener(self, filtered_delta)
                    continue

                # Starting a new message
                # Yield the previous message if it has content
                if (
                    current_content is not None
                    or current_thinking_content
                    or current_tool_calls
                    or current_native
                ):
                    content: AssistantContent | ToolResultContent = AssistantContent(
                        agent_id=agent_id,
                        content=current_content,
                        thinking_content=current_thinking_content or None,
                        tool_calls=current_tool_calls or None,
                        native=current_native,
                    )
                    yield content
                    async for tool_result in self.async_add_assistant_content(
                        content, tool_call_tasks=tool_call_tasks
                    ):
                        yield tool_result
                        if self.delta_listener:
                            self.delta_listener(self, tool_result.as_dict())
                    current_content = None
                    current_thinking_content = ""
                    current_native = None
                    current_tool_calls = []

                if delta["role"] == "assistant":
                    current_content = delta.get("content")
                    current_thinking_content = delta.get("thinking_content") or ""
                    current_tool_calls = delta.get("tool_calls") or []
                    current_native = delta.get("native")

                    if self.delta_listener:
                        if filtered_delta := {
                            k: v for k, v in delta.items() if k != "native"
                        }:
                            self.delta_listener(self, filtered_delta)
                elif delta["role"] == "tool_result":
                    if (result := delta.get("result")) is None:
                        frame.report_usage(
                            "sets `tool_result` on a tool result delta, which is "
                            "deprecated; set `result` to a ToolResult instead",
                            breaks_in_ha_version="2027.11.0",
                            core_behavior=frame.ReportBehavior.ERROR,
                            core_integration_behavior=frame.ReportBehavior.ERROR,
                            custom_integration_behavior=frame.ReportBehavior.LOG,
                            exclude_integrations={DOMAIN},
                        )
                        result = llm.ToolResult(data=delta["tool_result"])
                    content = ToolResultContent(
                        agent_id=agent_id,
                        tool_call_id=delta["tool_call_id"],
                        tool_name=delta["tool_name"],
                        result=result,
                    )
                    yield content
                    if self.delta_listener:
                        self.delta_listener(self, content.as_dict())
                    self.async_add_assistant_content_without_tools(content)
                else:
                    raise ValueError(
                        "Only assistant and tool_result roles expected."
                        f" Got {delta['role']}"
                    )

            # Raises the error that ended the stream
            await read_task

            if (
                current_content is not None
                or current_thinking_content
                or current_tool_calls
                or current_native
            ):
                content = AssistantContent(
                    agent_id=agent_id,
                    content=current_content,
                    thinking_content=current_thinking_content or None,
                    tool_calls=current_tool_calls or None,
                    native=current_native,
                )
                yield content
                async for tool_result in self.async_add_assistant_content(
                    content, tool_call_tasks=tool_call_tasks
                ):
                    yield tool_result
                    if self.delta_listener:
                        self.delta_listener(self, tool_result.as_dict())
        finally:
            # Stop the reader first, so it starts no more tool calls
            read_task.cancel()
            await asyncio.gather(read_task, return_exceptions=True)
            # No tool call keeps running for a turn that ended early
            for task in tool_call_tasks.values():
                task.cancel()
            await asyncio.gather(*tool_call_tasks.values(), return_exceptions=True)

    async def _async_expand_prompt_template(
        self,
        llm_context: llm.LLMContext,
        prompt: str,
        language: str | None,
        user_name: str | None = None,
    ) -> str:
        try:
            return template.Template(prompt, self.hass).async_render(
                {
                    "ha_name": self.hass.config.location_name,
                    "user_name": user_name,
                    "llm_context": llm_context,
                },
                parse_result=False,
            )
        except TemplateError as err:
            LOGGER.error("Error rendering prompt: %s", err)
            intent_response = intent.IntentResponse(language=language or "")
            intent_response.async_set_error(
                intent.IntentResponseErrorCode.UNKNOWN,
                "Sorry, I had a problem with my template",
            )
            self.async_add_error(llm_context.agent_id or DOMAIN, err)
            raise ConverseError(
                "Error rendering prompt",
                conversation_id=self.conversation_id,
                response=intent_response,
            ) from err

    async def async_update_llm_data(
        self,
        conversing_domain: str,
        user_input: ConversationInput,
        user_llm_hass_api: str | list[str] | None = None,
        user_llm_prompt: str | None = None,
    ) -> None:
        """Set the LLM system prompt."""
        frame.report_usage(
            "ChatLog.async_update_llm_data",
            breaks_in_ha_version="2026.1",
        )
        return await self.async_provide_llm_data(
            llm_context=user_input.as_llm_context(conversing_domain),
            user_llm_hass_api=user_llm_hass_api,
            user_llm_prompt=user_llm_prompt,
            user_extra_system_prompt=user_input.extra_system_prompt,
        )

    @callback
    def _async_match_external_tool_names(self, tools: list[llm.Tool]) -> None:
        """Rename external intent calls to the intent tool the LLM is offered.

        Some models fail when the history calls a tool that is not offered.
        """
        tool_names = {tool.name for tool in tools}
        # Map the names an intent call can carry in the history to the name it
        # is offered as now: the intent type recorded by local handling, and
        # this or an inner tool name a previous namespace prefix left behind.
        intent_names: dict[str, str | None] = {}
        intent_types: dict[str, str | None] = {}
        for tool in tools:
            inner = tool
            names = {tool.name}
            while isinstance(inner, llm.NamespacedTool):
                inner = inner.tool
                names.add(inner.name)
            if not isinstance(inner, llm.IntentTool):
                continue
            for name in names:
                # Two tools answering to one name can never match uniquely.
                intent_names[name] = None if name in intent_names else tool.name
            intent_types[inner.intent_type] = (
                None if inner.intent_type in intent_types else tool.name
            )
        renamed: dict[str, str] = {}
        for index, content in enumerate(self.content):
            if isinstance(content, AssistantContent) and content.tool_calls:
                tool_calls = content.tool_calls.copy()
                for call_index, tool_call in enumerate(tool_calls):
                    if not tool_call.external or tool_call.tool_name in tool_names:
                        continue
                    # A name renamed in an earlier turn may carry an old prefix,
                    # so also try every suffix that is still a prefixed name.
                    # A bare suffix may be part of the intent type itself.
                    names = {tool_call.tool_name}
                    pos = 0
                    while (pos := tool_call.tool_name.find("__", pos)) != -1:
                        pos += 2
                        if "__" in (suffix := tool_call.tool_name[pos:]):
                            names.add(suffix)
                    # An intent type recorded by local handling names the tool
                    # exactly, so it wins over a name that only shares a suffix.
                    matched = intent_types.get(tool_call.tool_name)
                    if matched is None:
                        matches = {
                            match
                            for name in names
                            if (match := intent_names.get(name)) is not None
                        }
                        if len(matches) == 1:
                            matched = next(iter(matches))
                    if matched is not None:
                        tool_calls[call_index] = replace(tool_call, tool_name=matched)
                        renamed[tool_call.id] = matched
                if tool_calls != content.tool_calls:
                    self.content[index] = replace(content, tool_calls=tool_calls)
            elif (
                isinstance(content, ToolResultContent)
                and content.tool_call_id in renamed
            ):
                self.content[index] = replace(
                    content, tool_name=renamed[content.tool_call_id]
                )

    async def async_provide_llm_data(
        self,
        llm_context: llm.LLMContext,
        user_llm_hass_api: str | Sequence[str | llm.API] | llm.API | None = None,
        user_llm_prompt: str | None = None,
        user_extra_system_prompt: str | None = None,
    ) -> None:
        """Set the LLM system prompt.

        The LLM API can be given as ids of registered APIs, API objects, or a
        list that mixes both.
        """
        llm_api: llm.APIInstance | None = None
        if isinstance(user_llm_hass_api, llm.API):
            api_ids: tuple[str, ...] = (user_llm_hass_api.id,)
        elif isinstance(user_llm_hass_api, str):
            api_ids = (user_llm_hass_api,)
        else:
            api_ids = tuple(
                api.id if isinstance(api, llm.API) else api
                for api in user_llm_hass_api or ()
            )
        llm_api_key = (
            llm_context.agent_id,
            llm_context.context.user_id if llm_context.context else None,
            llm_context.device_id,
            api_ids,
        )

        if (
            user_llm_hass_api
            and self.llm_api is not None
            and llm_context.agent_id is not None
            and llm_api_key == self._llm_api_key
            and user_extra_system_prompt in (None, self.extra_system_prompt)
        ):
            # Keep the system prompt and tools static between turns, so LLM
            # providers can cache them. Tool calls use the context of this turn.
            self.llm_api.llm_context = llm_context
            self._async_match_external_tool_names(self.llm_api.tools)
            self.llm_input_provided_index = len(self.content)
            self.async_trace(
                {"messages": list(self.content), "tools": self.llm_api.tools}
            )
            return

        if not user_llm_hass_api:
            pass
        elif isinstance(user_llm_hass_api, llm.API):
            llm_api = await llm.async_get_authorized_api_instance(
                user_llm_hass_api, llm_context
            )
        else:
            try:
                llm_api = await llm.async_get_api(
                    self.hass,
                    user_llm_hass_api,
                    llm_context,
                )
            except HomeAssistantError as err:
                LOGGER.error(
                    "Error getting LLM API %s for %s: %s",
                    user_llm_hass_api,
                    llm_context.platform,
                    err,
                )
                intent_response = intent.IntentResponse(
                    language=llm_context.language or ""
                )
                intent_response.async_set_error(
                    intent.IntentResponseErrorCode.UNKNOWN,
                    "Error preparing LLM API",
                )
                self.async_add_error(llm_context.agent_id or DOMAIN, err)
                raise ConverseError(
                    f"Error getting LLM API {user_llm_hass_api}",
                    conversation_id=self.conversation_id,
                    response=intent_response,
                ) from err

        user_name: str | None = None

        if (
            llm_context.context
            and llm_context.context.user_id
            and (
                user := await self.hass.auth.async_get_user(llm_context.context.user_id)
            )
        ):
            user_name = user.name

        prompt_parts = []
        prompt_parts.append(
            await self._async_expand_prompt_template(
                llm_context,
                (user_llm_prompt or llm.DEFAULT_INSTRUCTIONS_PROMPT),
                llm_context.language,
                user_name,
            )
        )

        if llm_api:
            prompt_parts.append(llm_api.api_prompt)

        # Append current date and time to the prompt if the
        # corresponding tool is not provided
        llm_tools: list[llm.Tool] = llm_api.tools if llm_api else []
        if time_tool_name := next(
            (tool.name for tool in llm_tools if tool.name.endswith("GetDateTime")),
            None,
        ):
            prompt_parts.append(
                llm.GET_DATE_TIME_PROMPT.format(tool_name=time_tool_name)
            )
        else:
            prompt_parts.append(
                await self._async_expand_prompt_template(
                    llm_context,
                    llm.DATE_TIME_PROMPT,
                    llm_context.language,
                    user_name,
                )
            )

        if extra_system_prompt := (
            # Take new system prompt if one was given
            user_extra_system_prompt or self.extra_system_prompt
        ):
            prompt_parts.append(extra_system_prompt)

        prompt = "\n".join(prompt_parts)

        if llm_api:
            self._async_match_external_tool_names(llm_api.tools)

        self.llm_input_provided_index = len(self.content)
        self.llm_api = llm_api
        self._llm_api_key = llm_api_key
        self.extra_system_prompt = extra_system_prompt
        self.content[0] = SystemContent(content=prompt)
        _async_notify_subscribers(
            self.hass,
            self.conversation_id,
            ChatLogEventType.UPDATED,
            {"chat_log": self.as_dict()},
        )

        LOGGER.debug("Prompt: %s", self.content)
        LOGGER.debug("Tools: %s", self.llm_api.tools if self.llm_api else None)

        self.async_trace(
            {
                "messages": list(self.content),
                "tools": self.llm_api.tools if self.llm_api else None,
            }
        )

    def async_trace_turn(self) -> None:
        """Add the content of the current turn to the conversation trace."""
        trace.async_conversation_trace_append(
            trace.ConversationTraceEventType.TURN_CONTENT,
            {"content": self.content[self.turn_start :]},
        )

    def async_trace(self, agent_details: dict[str, Any]) -> None:
        """Append agent specific details to the conversation trace."""
        trace.async_conversation_trace_append(
            trace.ConversationTraceEventType.AGENT_DETAIL,
            agent_details,
        )
