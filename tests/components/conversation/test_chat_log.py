"""Test the conversation session."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import ExitStack, suppress
import contextvars
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock, patch

from freezegun import freeze_time
import probatio
import pytest
from pytest_homeassistant.common import MockUser, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.components import tts
from homeassistant.components.conversation import (
    AssistantContent,
    AssistantContentDeltaDict,
    ConversationAudioInput,
    ConversationBusyError,
    ConversationInput,
    ConverseError,
    ToolResultContent,
    UserContent,
    async_get_chat_log,
)
from homeassistant.components.conversation.chat_log import (
    DATA_CHAT_LOGS,
    Attachment,
    ChatLog,
    ChatLogEventType,
    async_subscribe_chat_logs,
)
from homeassistant.components.conversation.trace import (
    ConversationTraceEventType,
    async_conversation_trace,
)
from homeassistant.components.llm import LLMTools
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import chat_session, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture(autouse=True)
async def setup_llm(hass: HomeAssistant) -> None:
    """Set up the llm integration so the Assist API can pull its tools."""
    assert await async_setup_component(hass, "llm", {})


async def test_cleanup(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test cleanup of the chat log."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        conversation_id = session.conversation_id
        # Add message so it persists
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="mock-agent-id",
                content="Hey!",
            )
        )

    assert conversation_id in hass.data[DATA_CHAT_LOGS]

    # Set the last updated to be older than the timeout
    hass.data[chat_session.DATA_CHAT_SESSION][conversation_id].last_updated = (
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT
    )

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT * 2 + timedelta(seconds=1),
    )

    assert conversation_id not in hass.data[DATA_CHAT_LOGS]


async def test_default_content(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test filtering of messages."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log2,
    ):
        assert chat_log is chat_log2
        assert len(chat_log.content) == 2
        assert chat_log.content[0].role == "system"
        assert chat_log.content[0].content == ""
        assert chat_log.content[1].role == "user"
        assert chat_log.content[1].content == mock_conversation_input.text


async def test_llm_api(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test when we reference an LLM API."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )

    assert isinstance(chat_log.llm_api, llm.APIInstance)
    assert chat_log.llm_api.api.id == "assist"
    assert "is not available, continuing without it" not in caplog.text


class CountingAPI(llm.API):
    """Test API that counts the created instances."""

    instances = 0

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Return the API instance."""
        self.instances += 1
        return llm.APIInstance(self, "Counting API Prompt", llm_context, [])


@pytest.mark.parametrize(
    (
        "agent_id",
        "user_id",
        "device_id",
        "llm_hass_api",
        "extra_system_prompt",
        "instances",
    ),
    [
        pytest.param(
            "mock-agent-id", None, None, ["counting"], None, 1, id="same_agent"
        ),
        pytest.param(
            "mock-agent-id",
            None,
            None,
            ["counting"],
            "Be brief",
            1,
            id="same_extra_prompt",
        ),
        pytest.param(
            "other-agent-id", None, None, ["counting"], None, 2, id="other_agent"
        ),
        pytest.param(
            "mock-agent-id",
            "other-user-id",
            None,
            ["counting"],
            None,
            2,
            id="other_user",
        ),
        pytest.param(
            "mock-agent-id",
            None,
            "other-device-id",
            ["counting"],
            None,
            2,
            id="other_device",
        ),
        pytest.param(
            "mock-agent-id",
            None,
            None,
            ["counting", "assist"],
            None,
            2,
            id="other_apis",
        ),
        pytest.param(
            "mock-agent-id",
            None,
            None,
            ["counting"],
            "Be long",
            2,
            id="new_extra_prompt",
        ),
        pytest.param(None, None, None, ["counting"], None, 2, id="no_agent"),
    ],
)
async def test_llm_api_reuse(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    agent_id: str | None,
    user_id: str | None,
    device_id: str | None,
    llm_hass_api: list[str],
    extra_system_prompt: str | None,
    instances: int,
) -> None:
    """Test the LLM API instance is reused only for the same agent and user."""
    api = CountingAPI(hass=hass, id="counting", name="Counting")
    llm.async_register_api(hass, api)

    with chat_session.async_get_chat_session(hass, context=None) as session:
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api=["counting"],
                user_extra_system_prompt="Be brief",
            )
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(agent_id="mock-agent-id", content="Hi")
            )
            system_prompt = chat_log.content[0]

        llm_context = mock_conversation_input.as_llm_context("test")
        llm_context.agent_id = agent_id
        llm_context.context = Context(user_id=user_id)
        llm_context.device_id = device_id
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                llm_context,
                user_llm_hass_api=llm_hass_api,
                user_extra_system_prompt=extra_system_prompt,
            )

    assert api.instances == instances
    # A reused instance keeps the system prompt as it was.
    assert (chat_log.content[0] is system_prompt) == (instances == 1)
    assert chat_log.llm_api is not None
    assert chat_log.llm_api.llm_context is llm_context


async def test_llm_api_cleared(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test the LLM API instance is cleared when no LLM API is requested."""
    with chat_session.async_get_chat_session(hass, context=None) as session:
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api="assist",
            )
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(agent_id="mock-agent-id", content="Hi")
            )

        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            assert chat_log.llm_api is not None
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("other")
            )

    assert chat_log.llm_api is None


async def test_unknown_llm_api(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    snapshot: SnapshotAssertion,
) -> None:
    """Test when we reference an LLM API that does not exists."""
    with (
        pytest.raises(ConverseError) as exc_info,
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="unknown-api",
            user_llm_prompt=None,
        )

    assert str(exc_info.value) == "Error getting LLM API unknown-api"
    assert exc_info.value.as_conversation_result().as_dict() == snapshot
    assert [(c.role, c.content) for c in chat_log.content[1:]] == [
        ("user", mock_conversation_input.text),
        ("assistant", "Error: API unknown-api not found"),
    ]


async def test_unavailable_llm_api_is_skipped(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an unavailable LLM API is left out when another one is available."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=["assist", "unknown-api"],
            user_llm_prompt=None,
        )

    assert chat_log.llm_api
    assert chat_log.llm_api.api.id == "assist"
    assert "LLM API unknown-api for test is not available" in caplog.text


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        pytest.param("other", "late", "counting|late", id="restored"),
        pytest.param("late", "other", "counting", id="removed"),
    ],
)
async def test_unavailable_llm_api_restored(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    before: str,
    after: str,
    expected: str,
) -> None:
    """Test that a later turn reflects a change in API availability."""
    api = CountingAPI(hass=hass, id="counting", name="Counting")
    llm.async_register_api(hass, api)
    unregister = llm.async_register_api(
        hass, CountingAPI(hass=hass, id=before, name=before)
    )

    with chat_session.async_get_chat_session(hass, context=None) as session:
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api=["counting", "late"],
            )
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(agent_id="mock-agent-id", content="Hi")
            )
        unregister()
        llm.async_register_api(hass, CountingAPI(hass=hass, id=after, name=after))
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api=["counting", "late"],
            )

    assert api.instances == 2
    assert chat_log.llm_api is not None
    assert chat_log.llm_api.api.id == expected


async def test_unavailable_llm_api_is_reused(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the LLM API instance is reused while a requested API stays unavailable."""
    with chat_session.async_get_chat_session(hass, context=None) as session:
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api=["assist", "unknown-api"],
            )
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(agent_id="mock-agent-id", content="Hi")
            )
            llm_api = chat_log.llm_api

        caplog.clear()
        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api=["assist", "unknown-api"],
            )

    assert llm_api is not None
    assert llm_api.api.id == "assist"
    assert chat_log.llm_api is llm_api
    assert "LLM API unknown-api for test is not available" in caplog.text


async def test_all_llm_apis_unavailable(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the conversation still fails when no listed LLM API is available."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        pytest.raises(ConverseError),
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=["unknown-a", "unknown-b"],
            user_llm_prompt=None,
        )

    assert "is not available, continuing without it" not in caplog.text


async def test_concurrent_turn_busy(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test a second turn of a conversation raises while the first is open."""

    async def run_turn() -> None:
        with (
            chat_session.async_get_chat_session(hass, "koala", context=None) as session,
            async_get_chat_log(hass, session, mock_conversation_input),
        ):
            pass

    with (
        chat_session.async_get_chat_session(hass, "koala", context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input),
        pytest.raises(ConversationBusyError),
    ):
        # A new context runs the request like a separate task would.
        await asyncio.create_task(run_turn(), context=contextvars.Context())

    with (
        pytest.raises(ValueError),
        chat_session.async_get_chat_session(hass, "koala", context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input),
    ):
        raise ValueError

    # The failed turn has ended, so the next turn may start.
    await run_turn()


async def test_turn_without_reply(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test a user message without an assistant reply gets a placeholder reply."""
    with (
        chat_session.async_get_chat_session(hass, "koala", context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        pass

    assert hass.data[DATA_CHAT_LOGS]["koala"] is chat_log
    assert [(item.role, item.content) for item in chat_log.content[1:]] == [
        ("user", "Hello"),
        ("assistant", "(no response)"),
    ]
    assert chat_log.content[-1].agent_id == "mock-agent-id"


async def test_trace_keeps_messages_of_its_turn(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test a later turn does not change the messages in the trace of a turn."""
    with (
        async_conversation_trace() as conversation_trace,
        chat_session.async_get_chat_session(hass, "koala", context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=None,
        )
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(agent_id="mock-agent-id", content="Hi")
        )

    with async_get_chat_log(hass, session, mock_conversation_input) as chat_log:
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(agent_id="mock-agent-id", content="Hi again")
        )

    detail, turn = conversation_trace.as_dict()["events"]
    assert [message["role"] for message in detail["data"]["messages"]] == [
        "system",
        "user",
    ]
    assert turn["event_type"] == ConversationTraceEventType.TURN_CONTENT
    assert [content["role"] for content in turn["data"]["content"]] == [
        "user",
        "assistant",
    ]


@pytest.mark.parametrize(
    "layers",
    [
        pytest.param(["raises", "chat_log"], id="turn"),
        pytest.param(["raises", "chat_log", "chat_log"], id="nested_turn"),
    ],
)
async def test_failed_turn_stored(
    hass: HomeAssistant, mock_conversation_input: ConversationInput, layers: list[str]
) -> None:
    """Test a failed turn stays in the history with its error once."""
    with (
        chat_session.async_get_chat_session(hass, "koala", context=None) as session,
        ExitStack() as stack,
    ):
        for layer in layers:
            stack.enter_context(
                pytest.raises(HomeAssistantError)
                if layer == "raises"
                else async_get_chat_log(hass, session, mock_conversation_input)
            )
        raise HomeAssistantError("Provider is down")

    content = hass.data[DATA_CHAT_LOGS]["koala"].content
    assert [(item.role, item.content) for item in content] == [
        ("system", ""),
        ("user", "Hello"),
        ("assistant", "Error: Provider is down"),
    ]
    assert content[-1].agent_id == "mock-agent-id"


@freeze_time("2025-10-31 12:00:00")
async def test_failed_turn_tool_call_result(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test a failed turn gets an error result for a tool call without one."""

    async def failing_tool() -> llm.ToolResult:
        raise ValueError("Tool is broken")

    async def run_turn() -> None:
        with (
            chat_session.async_get_chat_session(hass, "koala", context=None) as session,
            async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        ):
            await chat_log.async_provide_llm_data(
                mock_conversation_input.as_llm_context("test"),
                user_llm_hass_api="assist",
            )
            async for _ in chat_log.async_add_assistant_content(
                AssistantContent(
                    agent_id="mock-agent-id",
                    content=None,
                    tool_calls=[
                        llm.ToolInput(
                            id="mock-tool-call-id", tool_name="test_tool", tool_args={}
                        )
                    ],
                ),
                tool_call_tasks={
                    "mock-tool-call-id": hass.async_create_task(failing_tool())
                },
            ):
                pass

    with pytest.raises(ValueError):
        await run_turn()

    content = hass.data[DATA_CHAT_LOGS]["koala"].content
    assert content[-2] == ToolResultContent(
        agent_id="mock-agent-id",
        tool_call_id="mock-tool-call-id",
        tool_name="test_tool",
        result=llm.ToolResult(
            data={"error": "ValueError", "error_text": "Tool is broken"},
            error=True,
        ),
    )
    assert content[-1].content == "Error: Tool is broken"


@freeze_time("2025-10-31 12:00:00")
async def test_failed_turn_trigger_sentence_result(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test a failed turn gets an error result for an open sentence trigger."""
    trigger_call = llm.ToolInput(
        tool_name="trigger_sentence", tool_args={}, external=True
    )
    provider_call = llm.ToolInput(tool_name="web_search", tool_args={}, external=True)

    def run_turn() -> None:
        with (
            chat_session.async_get_chat_session(hass, "koala", context=None) as session,
            async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        ):
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(
                    agent_id="mock-agent-id",
                    content=None,
                    tool_calls=[trigger_call, provider_call],
                )
            )
            raise HomeAssistantError("Automation failed")

    with pytest.raises(HomeAssistantError):
        run_turn()

    content = hass.data[DATA_CHAT_LOGS]["koala"].content
    # The provider tool is left to the provider.
    assert content[-2] == ToolResultContent(
        agent_id="mock-agent-id",
        tool_call_id=trigger_call.id,
        tool_name="trigger_sentence",
        result=llm.ToolResult(
            data={"error": "HomeAssistantError", "error_text": "Automation failed"},
            error=True,
        ),
    )
    assert content[-1].content == "Error: Automation failed"


async def test_streamed_reply_sent_to_subscribers(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test subscribers get a streamed reply."""
    events: list[tuple[ChatLogEventType, dict[str, Any]]] = []
    async_subscribe_chat_logs(
        hass, lambda _conversation_id, event, data: events.append((event, data))
    )

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        yield {"role": "assistant"}
        yield {"content": "Hi"}

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        async for _ in chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        ):
            pass

    event, data = events[-1]
    assert event == ChatLogEventType.CONTENT_ADDED
    assert data["content"]["content"] == "Hi"


class AdminAPI(llm.API):
    """Test API that requires an admin user."""

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Return the API instance."""
        return llm.APIInstance(self, "Admin API Prompt", llm_context, [])


@pytest.mark.parametrize(
    "user_id",
    [
        pytest.param(None, id="no_user"),
        pytest.param("unknown-user", id="unknown_user"),
        pytest.param("non-admin-user", id="non_admin_user"),
    ],
)
async def test_llm_api_object_requires_admin_unauthorized(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    user_id: str | None,
) -> None:
    """Test an admin-only LLM API object is refused for a non-admin context."""
    MockUser(id="non-admin-user").add_to_hass(hass)
    api = AdminAPI(hass=hass, id="admin-api", name="Admin", requires_admin=True)

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        pytest.raises(Unauthorized),
    ):
        await chat_log.async_provide_llm_data(
            llm.LLMContext(
                platform="test",
                context=Context(user_id=user_id),
                language="en",
                assistant=None,
                device_id=None,
            ),
            user_llm_hass_api=api,
        )

    assert chat_log.llm_api is None


@pytest.mark.parametrize(
    ("get_user_llm_hass_api", "expected_error"),
    [
        pytest.param(lambda api: api, Unauthorized, id="api_object"),
        pytest.param(lambda api: api.id, ConverseError, id="api_id"),
        pytest.param(
            lambda api: [api.id, "open-api"], ConverseError, id="merged_api_ids"
        ),
    ],
)
async def test_llm_api_requires_admin_checked_each_turn(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    hass_admin_user: MockUser,
    get_user_llm_hass_api: Callable[[llm.API], str | list[str] | llm.API],
    expected_error: type[Exception],
) -> None:
    """Test a user who lost admin rights cannot reuse an admin-only LLM API."""
    admin_api = AdminAPI(hass=hass, id="admin-api", name="Admin", requires_admin=True)
    llm.async_register_api(hass, admin_api)
    llm.async_register_api(hass, AdminAPI(hass=hass, id="open-api", name="Open"))
    api = get_user_llm_hass_api(admin_api)
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="en",
        assistant=None,
        device_id=None,
        agent_id="conversation.test",
    )

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(llm_context, user_llm_hass_api=api)
        llm_api = chat_log.llm_api
        assert llm_api

        await chat_log.async_provide_llm_data(llm_context, user_llm_hass_api=api)
        assert chat_log.llm_api is llm_api

        await hass.auth.async_update_user(hass_admin_user, group_ids=[GROUP_ID_USER])
        with pytest.raises(expected_error):
            await chat_log.async_provide_llm_data(llm_context, user_llm_hass_api=api)

        assert chat_log.llm_api is None


async def test_llm_api_object_requires_admin_authorized(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    hass_admin_user: MockUser,
) -> None:
    """Test an admin-only LLM API object is allowed for an admin user."""
    api = AdminAPI(hass=hass, id="admin-api", name="Admin", requires_admin=True)

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            llm.LLMContext(
                platform="test",
                context=Context(user_id=hass_admin_user.id),
                language="en",
                assistant=None,
                device_id=None,
                agent_id="mock-agent-id",
            ),
            user_llm_hass_api=api,
        )

    assert chat_log.llm_api
    assert chat_log.llm_api.api is api
    api_instance = chat_log.llm_api
    await chat_log.async_provide_llm_data(
        api_instance.llm_context, user_llm_hass_api=api
    )
    assert chat_log.llm_api is api_instance


async def test_multiple_llm_apis(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test when we reference an LLM API."""

    class MyTool(llm.Tool):
        """Test tool."""

        name = "test_tool"
        description = "Test function"
        integration = "test"
        parameters = probatio.Schema(
            {probatio.Optional("param1", description="Test parameters"): str}
        )

    class MyAPI(llm.API):
        """Test API."""

        async def async_get_api_instance(
            self, llm_context: llm.LLMContext
        ) -> llm.APIInstance:
            """Return a list of tools."""
            return llm.APIInstance(self, "My API Prompt", llm_context, [MyTool()])

    api = MyAPI(hass=hass, id="my-api", name="Test")
    llm.async_register_api(hass, api)

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=["assist", "my-api"],
            user_llm_prompt=None,
        )

    assert chat_log.llm_api
    assert chat_log.llm_api.api.id == "assist|my-api"


async def test_llm_api_ids_and_objects(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test an LLM API from a list that mixes ids and API objects."""
    api = CountingAPI(hass=hass, id="session-api", name="Session")
    llm_context = mock_conversation_input.as_llm_context("test")

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            llm_context, user_llm_hass_api=[llm.LLM_API_ASSIST, api]
        )
        llm_api = chat_log.llm_api
        assert llm_api
        assert llm_api.api.id == "assist|session-api"
        assert "Counting API Prompt" in chat_log.content[0].content

        # The same APIs keep the instance, so the prompt stays cacheable
        await chat_log.async_provide_llm_data(
            llm_context, user_llm_hass_api=[llm.LLM_API_ASSIST, api]
        )
        assert chat_log.llm_api is llm_api
        assert api.instances == 1


async def test_dynamic_time_injection(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test that dynamic time injection works correctly."""

    class MyAPI(llm.API):
        """Test API."""

        async def async_get_api_instance(
            self, llm_context: llm.LLMContext
        ) -> llm.APIInstance:
            """Return a list of tools."""
            return llm.APIInstance(self, "My API Prompt", llm_context, [])

    not_assist_1_api = MyAPI(hass=hass, id="not-assist-1", name="Not Assist 1")
    llm.async_register_api(hass, not_assist_1_api)

    not_assist_2_api = MyAPI(hass=hass, id="not-assist-2", name="Not Assist 2")
    llm.async_register_api(hass, not_assist_2_api)

    time_tool_prompt = "call the `llm__GetDateTime` tool"

    # Helper to track which prompts are rendered
    rendered_prompts = []

    async def fake_expand_prompt_template(
        llm_context, prompt, language, user_name=None
    ):
        rendered_prompts.append(prompt)
        return prompt

    # Case 1: No API used -> prompt should contain the time
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        chat_log._async_expand_prompt_template = fake_expand_prompt_template
        rendered_prompts.clear()
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=None,
        )
        assert llm.DATE_TIME_PROMPT in rendered_prompts
        assert time_tool_prompt not in chat_log.content[0].content

    # Case 2: Single API (not assist) -> prompt should contain the time
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        chat_log._async_expand_prompt_template = fake_expand_prompt_template
        rendered_prompts.clear()
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=["not-assist-1"],
            user_llm_prompt=None,
        )
        assert llm.DATE_TIME_PROMPT in rendered_prompts
        assert time_tool_prompt not in chat_log.content[0].content

    # Case 3: Single API (assist) -> prompt should NOT contain the time
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        chat_log._async_expand_prompt_template = fake_expand_prompt_template
        rendered_prompts.clear()
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=[llm.LLM_API_ASSIST],
            user_llm_prompt=None,
        )
        assert llm.DATE_TIME_PROMPT not in rendered_prompts
        assert time_tool_prompt in chat_log.content[0].content

    # Case 4: Merged API (without assist) -> prompt should contain the time
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        chat_log._async_expand_prompt_template = fake_expand_prompt_template
        rendered_prompts.clear()
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=["not-assist-1", "not-assist-2"],
            user_llm_prompt=None,
        )
        assert llm.DATE_TIME_PROMPT in rendered_prompts
        assert time_tool_prompt not in chat_log.content[0].content

    # Case 5: Merged API (with assist) -> prompt should NOT contain the time
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        chat_log._async_expand_prompt_template = fake_expand_prompt_template
        rendered_prompts.clear()
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=[llm.LLM_API_ASSIST, "not-assist-1"],
            user_llm_prompt=None,
        )
        assert llm.DATE_TIME_PROMPT not in rendered_prompts
        assert time_tool_prompt in chat_log.content[0].content


async def test_template_error(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that template error handling works."""
    with (
        pytest.raises(ConverseError) as exc_info,
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt="{{ invalid_syntax",
        )

    assert str(exc_info.value) == "Error rendering prompt"
    assert exc_info.value.as_conversation_result().as_dict() == snapshot
    assert [(c.role, c.content) for c in chat_log.content[1:]] == [
        ("user", mock_conversation_input.text),
        ("assistant", f"Error: {exc_info.value.__cause__}"),
    ]


async def test_template_variables(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test that template variables work."""
    mock_user = Mock()
    mock_user.id = "12345"
    mock_user.name = "Test User"
    mock_conversation_input.context = Context(user_id=mock_user.id)

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        patch("homeassistant.auth.AuthManager.async_get_user", return_value=mock_user),
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=(
                "The instance name is {{ ha_name }}. "
                "The user name is {{ user_name }}. "
                "The user id is {{ llm_context.context.user_id }}."
                "The calling platform is {{ llm_context.platform }}."
            ),
        )

    assert "The instance name is test home." in chat_log.content[0].content
    assert "The user name is Test User." in chat_log.content[0].content
    assert "The user id is 12345." in chat_log.content[0].content
    assert "The calling platform is test." in chat_log.content[0].content


async def test_extra_systen_prompt(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test that extra system prompt works."""
    extra_system_prompt = (
        "Garage door cover.garage_door has been left open"
        " for 30 minutes. We asked the user if they want"
        " to close it."
    )
    extra_system_prompt2 = (
        "User person.paulus came home. Asked him what he wants to do."
    )
    mock_conversation_input.extra_system_prompt = extra_system_prompt

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=None,
            user_extra_system_prompt=mock_conversation_input.extra_system_prompt,
        )
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="mock-agent-id",
                content="Hey!",
            )
        )

    assert chat_log.extra_system_prompt == extra_system_prompt
    assert chat_log.content[0].content.endswith(extra_system_prompt)

    # Verify that follow-up conversations with no system prompt take previous one
    conversation_id = chat_log.conversation_id
    mock_conversation_input.extra_system_prompt = None

    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=None,
            user_extra_system_prompt=mock_conversation_input.extra_system_prompt,
        )

    assert chat_log.extra_system_prompt == extra_system_prompt
    assert chat_log.content[0].content.endswith(extra_system_prompt)

    # Verify that we take new system prompts
    mock_conversation_input.extra_system_prompt = extra_system_prompt2

    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=None,
            user_extra_system_prompt=mock_conversation_input.extra_system_prompt,
        )
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="mock-agent-id",
                content="Hey!",
            )
        )

    assert chat_log.extra_system_prompt == extra_system_prompt2
    assert chat_log.content[0].content.endswith(extra_system_prompt2)
    assert extra_system_prompt not in chat_log.content[0].content

    # Verify that follow-up conversations with no system prompt take previous one
    mock_conversation_input.extra_system_prompt = None

    with (
        chat_session.async_get_chat_session(
            hass, conversation_id, context=None
        ) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api=None,
            user_llm_prompt=None,
            user_extra_system_prompt=mock_conversation_input.extra_system_prompt,
        )

    assert chat_log.extra_system_prompt == extra_system_prompt2
    assert chat_log.content[0].content.endswith(extra_system_prompt2)


@freeze_time("2025-10-31 18:00:00")
@pytest.mark.parametrize(
    "prerun_tool_tasks",
    [
        (),
        ("mock-tool-call-id",),
        ("mock-tool-call-id", "mock-tool-call-id-2"),
    ],
)
async def test_tool_call(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    prerun_tool_tasks: tuple[str],
) -> None:
    """Test using the session tool calling API."""

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema(
        {probatio.Optional("param1", description="Test parameters"): str}
    )
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )
        content = AssistantContent(
            agent_id=mock_conversation_input.agent_id,
            content="",
            tool_calls=[
                llm.ToolInput(
                    id="mock-tool-call-id",
                    tool_name="test_tool",
                    tool_args={"param1": "Test Param"},
                ),
                llm.ToolInput(
                    id="mock-tool-call-id-2",
                    tool_name="test_tool",
                    tool_args={"param1": "Test Param"},
                ),
            ],
        )

        tool_call_tasks = {
            tool_call_id: hass.async_create_task(
                chat_log.llm_api.async_call_tool(content.tool_calls[0]),
                tool_call_id,
            )
            for tool_call_id in prerun_tool_tasks
        }

        with pytest.raises(ValueError):
            chat_log.async_add_assistant_content_without_tools(content)

        results = [
            tool_result_content
            async for tool_result_content in chat_log.async_add_assistant_content(
                content, tool_call_tasks=tool_call_tasks or None
            )
        ]

        assert results[0] == ToolResultContent(
            agent_id=mock_conversation_input.agent_id,
            tool_call_id="mock-tool-call-id",
            result=llm.ToolResult(data="Test response"),
            tool_name="test_tool",
        )
        assert results[1] == ToolResultContent(
            agent_id=mock_conversation_input.agent_id,
            tool_call_id="mock-tool-call-id-2",
            result=llm.ToolResult(data="Test response"),
            tool_name="test_tool",
        )


@freeze_time("2025-10-31 12:00:00")
async def test_tool_call_exception(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test using the session tool calling API."""

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema(
        {probatio.Optional("param1", description="Test parameters"): str}
    )
    mock_tool.async_call.side_effect = HomeAssistantError("Test error")

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )
        result = None
        async for tool_result_content in chat_log.async_add_assistant_content(
            AssistantContent(
                agent_id=mock_conversation_input.agent_id,
                content="",
                tool_calls=[
                    llm.ToolInput(
                        id="mock-tool-call-id",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param"},
                    )
                ],
            )
        ):
            assert result is None
            result = tool_result_content

    assert result == ToolResultContent(
        agent_id=mock_conversation_input.agent_id,
        tool_call_id="mock-tool-call-id",
        result=llm.ToolResult(
            data={"error": "HomeAssistantError", "error_text": "Test error"},
            error=True,
        ),
        tool_name="test_tool",
    )


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.parametrize(
    "deltas",
    [
        [],
        # With content
        [
            {"role": "assistant"},
            {"content": "Test"},
        ],
        # With 2 content
        [
            {"role": "assistant"},
            {"content": "Test"},
            {"role": "assistant"},
            {"content": "Test 2"},
        ],
        # With 1 tool call
        [
            {"role": "assistant"},
            {
                "tool_calls": [
                    llm.ToolInput(
                        id="mock-tool-call-id",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param 1"},
                    )
                ]
            },
        ],
        # With content and 1 tool call
        [
            {"role": "assistant"},
            {"content": "Test"},
            {
                "tool_calls": [
                    llm.ToolInput(
                        id="mock-tool-call-id",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param 1"},
                    )
                ]
            },
        ],
        # With 2 contents and 1 tool call
        [
            {"role": "assistant"},
            {"content": "Test"},
            {
                "tool_calls": [
                    llm.ToolInput(
                        id="mock-tool-call-id",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param 1"},
                    )
                ]
            },
            {"role": "assistant"},
            {"content": "Test 2"},
        ],
        # With 2 tool calls
        [
            {"role": "assistant"},
            {
                "tool_calls": [
                    llm.ToolInput(
                        id="mock-tool-call-id",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param 1"},
                    )
                ]
            },
            {
                "tool_calls": [
                    llm.ToolInput(
                        id="mock-tool-call-id-2",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param 2"},
                    )
                ]
            },
        ],
        # With thinking content
        [
            {"role": "assistant"},
            {"thinking_content": "Test Thinking"},
        ],
        # With content and thinking content
        [
            {"role": "assistant"},
            {"content": "Test"},
            {"thinking_content": "Test Thinking"},
        ],
        # With native content
        [
            {"role": "assistant"},
            {"native": {"type": "test", "value": "Test Native"}},
        ],
        # With native object content
        [
            {"role": "assistant"},
            {"native": object()},
        ],
        # With external tool calls
        [
            {"role": "assistant"},
            {"content": "Test"},
            {
                "tool_calls": [
                    llm.ToolInput(
                        id="mock-tool-call-id",
                        tool_name="test_tool",
                        tool_args={"param1": "Test Param 1"},
                        external=True,
                    )
                ]
            },
            {
                "role": "tool_result",
                "tool_call_id": "mock-tool-call-id",
                "tool_name": "test_tool",
                "result": llm.ToolResult(data="Test Result"),
            },
        ],
    ],
)
async def test_add_delta_content_stream(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    snapshot: SnapshotAssertion,
    deltas: list[dict],
) -> None:
    """Test streaming deltas."""

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema(
        {probatio.Optional("param1", description="Test parameters"): str}
    )

    async def tool_call(
        hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        """Call the tool."""
        return llm.ToolResult(data=tool_input.tool_args["param1"])

    mock_tool.async_call.side_effect = tool_call

    async def stream():
        """Yield deltas."""
        for d in deltas:
            yield d

    # The deltas of each assistant message, without the native content
    message_deltas: list[list[dict]] = []
    for d in deltas:
        if d.get("role") == "tool_result":
            continue
        if "role" in d:
            message_deltas.append([])
        if filtered_delta := {k: v for k, v in d.items() if k != "native"}:
            message_deltas[-1].append(filtered_delta)

    captured_deltas = []

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(
            hass,
            session,
            mock_conversation_input,
            chat_log_delta_listener=lambda chat_log, delta: captured_deltas.append(
                delta
            ),
        ) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )

        results = []
        expected_delta = []
        async for content in chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        ):
            results.append(content)

            # The listener gets the deltas in the order of the chat log
            if content.role == "tool_result":
                expected_delta.append(content.as_dict())
            else:
                expected_delta.extend(message_deltas.pop(0))

        assert captured_deltas == expected_delta
        assert results == snapshot
        assert chat_log.content[2:] == results


@freeze_time("2025-10-31 12:00:00")
@pytest.mark.parametrize(
    ("deltas", "expected_content"),
    [
        pytest.param([{"role": "assistant"}], [], id="role-only"),
        pytest.param([{"role": "assistant", "content": ""}], [""], id="empty-message"),
        pytest.param([{"role": "assistant"}, {"content": ""}], [""], id="empty-delta"),
        pytest.param(
            [
                {"role": "assistant", "content": ""},
                {"role": "assistant", "content": "Next"},
            ],
            ["", "Next"],
            id="empty-before-next-message",
        ),
        pytest.param(
            [{"role": "assistant", "content": ""}, {"content": "Hello"}],
            ["Hello"],
            id="text-after-empty-delta",
        ),
    ],
)
async def test_add_delta_content_stream_empty_content(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    deltas: list[AssistantContentDeltaDict],
    expected_content: list[str],
) -> None:
    """Test explicit empty content is preserved but role-only messages are not."""

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        for delta in deltas:
            yield delta

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        results = [
            content
            async for content in chat_log.async_add_delta_content_stream(
                "mock-agent-id", stream()
            )
        ]

    assert results == [
        AssistantContent(agent_id="mock-agent-id", content=content)
        for content in expected_content
    ]


async def test_add_delta_content_stream_errors(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test streaming deltas error handling."""

    async def stream(deltas):
        """Yield deltas."""
        for d in deltas:
            yield d

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        # Stream content without LLM API set
        with pytest.raises(ValueError):
            async for _tool_result_content in chat_log.async_add_delta_content_stream(
                "mock-agent-id",
                stream(
                    [
                        {"role": "assistant"},
                        {
                            "tool_calls": [
                                llm.ToolInput(
                                    id="mock-tool-call-id",
                                    tool_name="test_tool",
                                    tool_args={},
                                )
                            ]
                        },
                    ]
                ),
            ):
                pass

        # Non assistant role
        for role in "system", "user":
            with pytest.raises(ValueError):
                async for (
                    _tool_result_content
                ) in chat_log.async_add_delta_content_stream(
                    "mock-agent-id",
                    stream([{"role": role}]),
                ):
                    pass

        # Second native content
        with pytest.raises(RuntimeError):
            async for _tool_result_content in chat_log.async_add_delta_content_stream(
                "mock-agent-id",
                stream(
                    [
                        {"role": "assistant"},
                        {"native": "Test Native"},
                        {"native": "Test Native 2"},
                    ]
                ),
            ):
                pass


@pytest.mark.parametrize("tool_calls_in_role_delta", [False, True])
async def test_add_delta_content_stream_parallel_messages(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    tool_calls_in_role_delta: bool,
) -> None:
    """Test the tool calls of several messages run at the same time."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})

    second_call_started = asyncio.Event()

    async def tool_call(
        hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        """Finish the first call only after the second call started."""
        if tool_input.id == "call-2":
            second_call_started.set()
        else:
            await second_call_started.wait()
        return llm.ToolResult(data={"id": tool_input.id})

    mock_tool.async_call.side_effect = tool_call

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        for call_id in ("call-1", "call-2"):
            tool_calls = [
                llm.ToolInput(id=call_id, tool_name="test_tool", tool_args={})
            ]
            if tool_calls_in_role_delta:
                yield {"role": "assistant", "tool_calls": tool_calls}
            else:
                yield {"role": "assistant"}
                yield {"tool_calls": tool_calls}

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )

        async with asyncio.timeout(1):
            results = [
                content
                async for content in chat_log.async_add_delta_content_stream(
                    "mock-agent-id", stream()
                )
            ]

        assert [
            content.tool_calls[0].id
            if isinstance(content, AssistantContent)
            else content.tool_call_id
            for content in results
        ] == ["call-1", "call-1", "call-2", "call-2"]
        assert [content.role for content in results] == [
            "assistant",
            "tool_result",
            "assistant",
            "tool_result",
        ]
        assert chat_log.content[2:] == results


async def test_add_delta_content_stream_closed(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test closing the content stream stops reading the delta stream."""
    stream_closed = False

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        nonlocal stream_closed
        try:
            yield {"role": "assistant", "content": "Hello"}
            yield {"role": "assistant", "content": "World"}
            await asyncio.Future()
        finally:
            stream_closed = True

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        content_stream = chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        )
        assert (await anext(content_stream)).content == "Hello"
        await content_stream.aclose()

    assert stream_closed


@pytest.mark.parametrize("stream_close_fails", [False, True])
async def test_add_delta_content_stream_closed_cancels_tool_calls(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    stream_close_fails: bool,
) -> None:
    """Test closing the content stream cancels the tool calls that still run."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    cancelled: list[str] = []

    async def tool_call(
        hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.append(tool_input.id)
            raise
        return llm.ToolResult(data={})

    mock_tool.async_call.side_effect = tool_call

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        for call_id in ("call-1", "call-2"):
            yield {"role": "assistant"}
            yield {
                "tool_calls": [
                    llm.ToolInput(id=call_id, tool_name="test_tool", tool_args={})
                ]
            }
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            if stream_close_fails:
                raise RuntimeError("Close failed") from None
            raise

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )

        content_stream = chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        )
        content = await anext(content_stream)
        assert isinstance(content, AssistantContent)
        assert content.tool_calls[0].id == "call-1"
        await content_stream.aclose()

    assert cancelled == ["call-1", "call-2"]


async def test_add_delta_content_stream_raises(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test an error of the delta stream reaches the caller."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    cancelled: list[str] = []

    async def tool_call(
        hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.append(tool_input.id)
            raise
        return llm.ToolResult(data={})

    mock_tool.async_call.side_effect = tool_call

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        yield {"role": "assistant", "content": "Hello"}
        yield {"role": "assistant"}
        yield {
            "tool_calls": [
                llm.ToolInput(id="call-1", tool_name="test_tool", tool_args={})
            ]
        }
        raise RuntimeError("Stream failed")

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            mock_conversation_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )

        content_stream = chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        )
        content = await anext(content_stream)
        assert content.content == "Hello"
        with pytest.raises(RuntimeError, match="Stream failed"):
            await anext(content_stream)

        assert chat_log.content[2:] == [content]

    assert cancelled == ["call-1"]


async def test_chat_log_reuse(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test that we can reuse a chat log."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        assert chat_log.conversation_id == session.conversation_id
        assert len(chat_log.content) == 1

        with async_get_chat_log(hass, session) as chat_log2:
            assert chat_log2 is chat_log
            assert len(chat_log.content) == 1

        with async_get_chat_log(hass, session, mock_conversation_input) as chat_log2:
            assert chat_log2 is chat_log
            assert len(chat_log.content) == 2
            assert chat_log.content[1].role == "user"
            assert chat_log.content[1].content == mock_conversation_input.text


async def test_chat_log_continue_conversation(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test continue conversation."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        assert chat_log.continue_conversation is False
        chat_log.async_add_user_content(UserContent(mock_conversation_input.text))
        assert chat_log.continue_conversation is False
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="mock-agent-id",
                content="Hey? ",
            )
        )
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="mock-agent-id",
                content="Ποιο είναι το αγαπημένο σου χρώμα στα ελληνικά;",
            )
        )
        assert chat_log.continue_conversation is True


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("What is your favorite color?", True, id="english"),
        pytest.param("Ποιο είναι το αγαπημένο σου χρώμα;", True, id="greek"),
        pytest.param("你最喜欢什么颜色？", True, id="chinese"),
        pytest.param("ما هو لونك المفضل؟", True, id="arabic"),
        pytest.param("The lights are on.", False, id="statement"),
    ],
)
async def test_chat_log_continue_conversation_question_marks(
    hass: HomeAssistant,
    content: str,
    expected: bool,
) -> None:
    """Test that a reply ending in a question mark continues the conversation."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session) as chat_log,
    ):
        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(agent_id="mock-agent-id", content=content)
        )
        assert chat_log.continue_conversation is expected


@pytest.mark.parametrize(
    ("content", "expected_content"),
    [
        pytest.param(None, {}, id="absent-content"),
        pytest.param("", {"content": ""}, id="empty-content"),
        pytest.param("Hello", {"content": "Hello"}, id="nonempty-content"),
    ],
)
async def test_assistant_content_serialization(
    hass: HomeAssistant,
    content: str | None,
    expected_content: dict[str, str],
) -> None:
    """Test chat logs and events distinguish empty text from absent text."""
    chat_log = ChatLog(hass, "test-conversation")
    message = AssistantContent(agent_id="test-agent", content=content)
    expected_message = {
        "role": "assistant",
        "agent_id": "test-agent",
        "created": message.created,
        **expected_content,
    }
    event_callback = Mock()
    unsubscribe = async_subscribe_chat_logs(hass, event_callback)

    chat_log.async_add_assistant_content_without_tools(message)

    assert message.as_dict() == expected_message
    assert chat_log.as_dict()["content"][-1] == expected_message
    event_callback.assert_called_once_with(
        "test-conversation",
        ChatLogEventType.CONTENT_ADDED,
        {"content": expected_message},
    )
    unsubscribe()


@freeze_time("2025-10-31 12:00:00")
async def test_chat_log_subscription(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test comprehensive chat log subscription functionality."""

    # Track all events received
    received_events = []

    def event_callback(
        conversation_id: str, event_type: ChatLogEventType, data: dict[str, Any]
    ) -> None:
        """Track received events."""
        received_events.append((conversation_id, event_type, data))

    # Subscribe to chat log events
    unsubscribe = async_subscribe_chat_logs(hass, event_callback)

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
    ):
        conversation_id = session.conversation_id

        # Test adding different types of content and verify events are sent
        chat_log.async_add_user_content(
            UserContent(
                content="Check this image",
                attachments=[
                    Attachment(
                        mime_type="image/jpeg",
                        media_content_id="media-source://bla",
                        path=Path("test_image.jpg"),
                    )
                ],
            )
        )
        # Check user content with attachments event
        assert received_events[-1][1] == ChatLogEventType.CONTENT_ADDED
        user_event = received_events[-1][2]["content"]
        assert user_event["content"] == "Check this image"
        assert len(user_event["attachments"]) == 1
        assert user_event["attachments"][0]["mime_type"] == "image/jpeg"

        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="test-agent", content="Hello! How can I help you?"
            )
        )
        # Check basic assistant content event
        assert received_events[-1][1] == ChatLogEventType.CONTENT_ADDED
        basic_event = received_events[-1][2]["content"]
        assert basic_event["content"] == "Hello! How can I help you?"
        assert basic_event["agent_id"] == "test-agent"

        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="test-agent",
                content="Let me think about that...",
                thinking_content="I need to analyze the user's request carefully.",
            )
        )
        # Check assistant content with thinking event
        assert received_events[-1][1] == ChatLogEventType.CONTENT_ADDED
        thinking_event = received_events[-1][2]["content"]
        assert (
            thinking_event["thinking_content"]
            == "I need to analyze the user's request carefully."
        )

        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="test-agent",
                content="Here's some data:",
                native={"type": "chart", "data": [1, 2, 3, 4, 5]},
            )
        )
        # Check assistant content with native event
        assert received_events[-1][1] == ChatLogEventType.CONTENT_ADDED
        native_event = received_events[-1][2]["content"]
        assert native_event["content"] == "Here's some data:"
        assert native_event["agent_id"] == "test-agent"

        chat_log.async_add_assistant_content_without_tools(
            ToolResultContent(
                agent_id="test-agent",
                tool_call_id="test-tool-call-123",
                tool_name="test_tool",
                result=llm.ToolResult(data="Tool execution completed successfully"),
            )
        )
        # Check tool result content event
        assert received_events[-1][1] == ChatLogEventType.CONTENT_ADDED
        tool_result_event = received_events[-1][2]["content"]
        assert tool_result_event["tool_name"] == "test_tool"
        assert tool_result_event["result"] == {
            "data": "Tool execution completed successfully",
            "error": False,
        }
        assert (
            tool_result_event["tool_result"] == "Tool execution completed successfully"
        )

        chat_log.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="test-agent",
                content="I'll call an external service",
                tool_calls=[
                    llm.ToolInput(
                        id="external-tool-call-123",
                        tool_name="external_api_call",
                        tool_args={"endpoint": "https://api.example.com/data"},
                        external=True,
                    )
                ],
            )
        )
        # Check external tool call event
        assert received_events[-1][1] == ChatLogEventType.CONTENT_ADDED
        external_tool_event = received_events[-1][2]["content"]
        assert len(external_tool_event["tool_calls"]) == 1
        assert external_tool_event["tool_calls"][0].tool_name == "external_api_call"

    # Verify we received the expected events
    # Should have: 1 CREATED event + 6 CONTENT_ADDED events
    assert len(received_events) == 7

    # Check the first event is CREATED, with the message of the first turn
    assert received_events[0][1] == ChatLogEventType.CREATED
    assert received_events[0][2]["chat_log"]["conversation_id"] == conversation_id
    assert received_events[0][2]["chat_log"]["content"][-1]["content"] == "Hello"

    # Test cleanup functionality
    assert conversation_id in hass.data[chat_session.DATA_CHAT_SESSION]

    # Set the last updated to be older than the timeout
    hass.data[chat_session.DATA_CHAT_SESSION][conversation_id].last_updated = (
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT
    )

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT * 2 + timedelta(seconds=1),
    )

    # Check that DELETED event was sent
    assert received_events[-1][1] == ChatLogEventType.DELETED
    assert received_events[-1][0] == conversation_id

    # Test that unsubscribing stops receiving events
    events_before_unsubscribe = len(received_events)
    unsubscribe()

    # Create a new session and add content - should not receive events
    with (
        chat_session.async_get_chat_session(hass, context=None) as session2,
        async_get_chat_log(hass, session2, mock_conversation_input) as chat_log2,
    ):
        chat_log2.async_add_assistant_content_without_tools(
            AssistantContent(
                agent_id="test-agent", content="This should not be received"
            )
        )

    # Verify no new events were received after unsubscribing
    assert len(received_events) == events_before_unsubscribe


@pytest.mark.usefixtures("mock_integration_frame")
async def test_tool_result_content_deprecated_property() -> None:
    """Test reading the deprecated tool_result property is reported."""
    content = ToolResultContent(
        agent_id="mock-agent-id",
        tool_call_id="mock-tool-call-id",
        tool_name="test_tool",
        result=llm.ToolResult(data={"answer": 42}),
    )

    with pytest.raises(RuntimeError, match="ToolResultContent.tool_result"):
        _ = content.tool_result


@pytest.mark.usefixtures("mock_integration_frame")
async def test_add_delta_content_stream_deprecated_tool_result(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
) -> None:
    """Test setting the deprecated tool_result key on a delta is reported."""

    async def stream():
        """Yield a tool result delta using the deprecated key."""
        yield {
            "role": "tool_result",
            "tool_call_id": "mock-tool-call-id",
            "tool_name": "test_tool",
            "tool_result": {"answer": 42},
        }

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, mock_conversation_input) as chat_log,
        pytest.raises(RuntimeError, match="tool result delta"),
    ):
        _ = [
            content
            async for content in chat_log.async_add_delta_content_stream(
                "mock-agent-id", stream()
            )
        ]


async def test_chat_log_delta_listener_user_content(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test the delta listener receives user content added after the input."""
    deltas: list[dict] = []

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(
            hass,
            session,
            mock_conversation_input,
            chat_log_delta_listener=lambda chat_log, delta: deltas.append(delta),
        ) as chat_log,
    ):
        assert chat_log.content[-1].content == "Hello"
        assert not deltas

        chat_log.async_add_user_content(UserContent(content="More"))

    assert deltas == [{"role": "user", "content": "More", "created": ANY}]


async def _audio_stream() -> AsyncGenerator[bytes]:
    """Yield spoken audio."""
    yield b"audio"


async def test_chat_log_audio_input(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test the agent adds the transcript of spoken audio to the chat log."""
    audio_input = _spoken_input(mock_conversation_input)
    deltas: list[dict] = []

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(
            hass,
            session,
            audio_input,
            chat_log_delta_listener=lambda chat_log, delta: deltas.append(delta),
        ) as chat_log,
    ):
        # There is no text from the user until the agent has a transcript
        assert [content.role for content in chat_log.content] == ["system"]

        # Like an agent that opens the chat log of the pipeline
        with async_get_chat_log(hass, session, audio_input) as agent_chat_log:
            assert agent_chat_log is chat_log
            assert [content.role for content in chat_log.content] == ["system"]

            agent_chat_log.async_add_user_content(UserContent(content="transcript"))

    assert deltas == [{"role": "user", "content": "transcript", "created": ANY}]
    audio_input.audio.async_end_input.assert_called_once()


def _spoken_input(conversation_input: ConversationInput) -> ConversationInput:
    """Return the conversation input as a spoken turn."""
    return replace(
        conversation_input,
        text="",
        audio=ConversationAudioInput(
            pcm_format=tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1),
            stream=_audio_stream(),
            async_end_input=Mock(),
        ),
    )


async def _add_without_tools(chat_log: ChatLog, content: AssistantContent) -> None:
    chat_log.async_add_assistant_content_without_tools(content)


async def _add_with_tools(chat_log: ChatLog, content: AssistantContent) -> None:
    async for _result in chat_log.async_add_assistant_content(content):
        pass


async def _add_streamed(chat_log: ChatLog, content: AssistantContent) -> None:
    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        yield {"role": "assistant"}
        yield {"content": content.content}

    async for _content in chat_log.async_add_delta_content_stream(
        content.agent_id, stream()
    ):
        pass


_ADD_CONTENT = pytest.mark.parametrize(
    "add_content",
    [
        pytest.param(_add_without_tools, id="without_tools"),
        pytest.param(_add_with_tools, id="with_tools"),
        pytest.param(_add_streamed, id="streamed"),
    ],
)


@_ADD_CONTENT
async def test_chat_log_late_transcript(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    add_content: Callable[[ChatLog, AssistantContent], Awaitable[None]],
) -> None:
    """Test a transcript that comes after the response goes before it."""
    answer = AssistantContent(agent_id="mock-agent-id", content="It's on")
    events: list[tuple[ChatLogEventType, dict[str, Any]]] = []
    unsubscribe = async_subscribe_chat_logs(
        hass,
        lambda conversation_id, event_type, data: events.append((event_type, data)),
    )

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(
            hass, session, _spoken_input(mock_conversation_input)
        ) as chat_log,
    ):
        # Like an agent that provides its LLM data at the start of the turn
        chat_log.llm_input_provided_index = len(chat_log.content)
        await add_content(chat_log, answer)
        chat_log.async_add_user_content(UserContent(content="turn on the light"))
        transcript_event = events[-1]

    unsubscribe()
    assert [(content.role, content.content) for content in chat_log.content] == [
        ("system", ""),
        ("user", "turn on the light"),
        ("assistant", "It's on"),
    ]
    # Still from the response of this turn on
    assert chat_log.llm_input_provided_index == 2
    # Subscribers get the whole log, as they only append added content
    assert transcript_event[0] is ChatLogEventType.UPDATED
    assert [
        content["content"] for content in transcript_event[1]["chat_log"]["content"]
    ] == ["", "turn on the light", "It's on"]


@_ADD_CONTENT
async def test_chat_log_response_ends_audio_input(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    add_content: Callable[[ChatLog, AssistantContent], Awaitable[None]],
) -> None:
    """Test the response of the agent ends the spoken input, once."""
    spoken_input = _spoken_input(mock_conversation_input)
    assert spoken_input.audio is not None

    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, spoken_input) as chat_log,
    ):
        for content in ("It's on", "Anything else?"):
            await add_content(
                chat_log, AssistantContent(agent_id="mock-agent-id", content=content)
            )

    spoken_input.audio.async_end_input.assert_called_once_with()


async def test_chat_log_tool_call_delta_ends_audio_input(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test the spoken input ends before a streamed tool call starts."""
    spoken_input = _spoken_input(mock_conversation_input)
    assert spoken_input.audio is not None
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    input_ended_at_call: list[bool] = []

    async def tool_call(
        hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> llm.ToolResult:
        input_ended_at_call.append(spoken_input.audio.async_end_input.called)
        return llm.ToolResult(data={})

    mock_tool.async_call.side_effect = tool_call

    async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
        yield {"role": "assistant"}
        yield {
            "tool_calls": [
                llm.ToolInput(id="call-1", tool_name="test_tool", tool_args={})
            ]
        }

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(hass, session, spoken_input) as chat_log,
    ):
        await chat_log.async_provide_llm_data(
            spoken_input.as_llm_context("test"),
            user_llm_hass_api="assist",
            user_llm_prompt=None,
        )
        async for _content in chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        ):
            pass

    assert input_ended_at_call == [True]


async def test_chat_log_transcript_in_delta_stream(
    hass: HomeAssistant, mock_conversation_input: ConversationInput
) -> None:
    """Test an agent can add the transcript from its delta stream."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        async_get_chat_log(
            hass, session, _spoken_input(mock_conversation_input)
        ) as chat_log,
    ):

        async def stream() -> AsyncGenerator[AssistantContentDeltaDict]:
            chat_log.async_add_user_content(UserContent(content="hello"))
            yield {"role": "assistant"}
            yield {"content": "Hi"}

        async for _content in chat_log.async_add_delta_content_stream(
            "mock-agent-id", stream()
        ):
            pass

    assert [(content.role, content.content) for content in chat_log.content] == [
        ("system", ""),
        ("user", "hello"),
        ("assistant", "Hi"),
    ]


def _return_without_transcript() -> None:
    """End the turn like an agent that returns without a transcript."""


def _fail_without_transcript() -> None:
    """End the turn like an agent that fails before it has a transcript."""
    raise HomeAssistantError("Agent failed")


@pytest.mark.parametrize(
    ("end_turn", "expected_reply"),
    [
        pytest.param(_return_without_transcript, "(no response)", id="no_response"),
        pytest.param(_fail_without_transcript, "Error: Agent failed", id="error"),
    ],
)
async def test_chat_log_spoken_turn_ends_without_transcript(
    hass: HomeAssistant,
    mock_conversation_input: ConversationInput,
    end_turn: Callable[[], None],
    expected_reply: str,
) -> None:
    """Test a spoken turn without a transcript still gets a reply in the log."""
    with (
        chat_session.async_get_chat_session(hass, context=None) as session,
        suppress(HomeAssistantError),
        async_get_chat_log(
            hass, session, _spoken_input(mock_conversation_input)
        ) as chat_log,
    ):
        end_turn()

    assert [(content.role, content.content) for content in chat_log.content] == [
        ("system", ""),
        ("assistant", expected_reply),
    ]
