"""Test the telegram bot notify platform."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import async_capture_events
from telegram import Chat, Message
from telegram.constants import ChatType, ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, TimedOut

from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.components.telegram_bot.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, TargetKey
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util


@pytest.mark.freeze_time("2025-01-09T12:00:00+00:00")
async def test_send_message(
    hass: HomeAssistant,
    webhook_bot: None,
) -> None:
    """Test send message."""

    context = Context()
    events = async_capture_events(hass, "telegram_sent")

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.send_message",
        AsyncMock(
            return_value=Message(
                message_id=12345,
                date=dt_util.utcnow(),
                chat=Chat(id=12345678, type=ChatType.PRIVATE),
            )
        ),
    ) as mock_send_message:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.mock_chat",
                NotifyServiceArgument.MESSAGE: "mock message",
                NotifyServiceArgument.TITLE: "mock title",
            },
            blocking=True,
            context=context,
        )
        await hass.async_block_till_done()

        mock_send_message.assert_called_once_with(
            12345678,
            "mock title\nmock message",
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=None,
            disable_notification=False,
            reply_to_message_id=None,
            reply_markup=None,
            message_thread_id=None,
        )

    state = hass.states.get("notify.mock_chat")
    assert state
    assert state.state == "2025-01-09T12:00:00+00:00"

    assert len(events) == 1
    assert events[0].context == context


@pytest.mark.usefixtures("webhook_bot")
@pytest.mark.parametrize(
    ("error", "translation_key", "translation_placeholders"),
    [
        pytest.param(
            NetworkError("httpx.ConnectError: All connection attempts failed"),
            "cannot_connect",
            None,
            id="network_error",
        ),
        pytest.param(TimedOut("Timed out"), "cannot_connect", None, id="timed_out"),
        pytest.param(
            Forbidden("Forbidden: bot was blocked by the user"),
            "action_failed",
            {"error": "Forbidden: bot was blocked by the user"},
            id="forbidden",
        ),
        pytest.param(
            BadRequest("Chat not found"),
            "action_failed",
            {"error": "Chat not found"},
            id="bad_request",
        ),
    ],
)
async def test_send_message_telegram_error(
    hass: HomeAssistant,
    error: Exception,
    translation_key: str,
    translation_placeholders: dict[str, str] | None,
) -> None:
    """Test a Telegram error is raised as HomeAssistantError."""

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.send_message",
            AsyncMock(side_effect=error),
        ) as mock_send_message,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.mock_chat",
                NotifyServiceArgument.MESSAGE: "mock message",
            },
            blocking=True,
        )

    mock_send_message.assert_called_once()
    assert err.value.__cause__ is error
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == translation_placeholders

    # A failed send is not recorded as a notification
    state = hass.states.get("notify.mock_chat")
    assert state
    assert state.state == STATE_UNKNOWN
