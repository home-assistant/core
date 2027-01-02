"""Test the telegram bot notify platform."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import async_capture_events
from telegram import Chat, Message
from telegram.constants import ChatType, ParseMode
from telegram.error import InvalidToken

from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.components.telegram_bot.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import TargetKey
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


@pytest.mark.freeze_time("2025-01-09T12:00:00+00:00")
async def test_send_message_with_message_thread(
    hass: HomeAssistant,
    webhook_bot_with_message_thread: None,
) -> None:
    """Test send message with message thread."""
    context = Context()
    events = async_capture_events(hass, "telegram_sent")

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.send_message",
        AsyncMock(
            return_value=Message(
                message_id=12345,
                date=dt_util.utcnow(),
                chat=Chat(id=12345678, type=ChatType.SUPERGROUP),
            )
        ),
    ) as mock_send_message:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.mock_chat_987",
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
            message_thread_id=987,
        )

    state = hass.states.get("notify.mock_chat_987")
    assert state
    assert state.state == "2025-01-09T12:00:00+00:00"

    assert len(events) == 1
    assert events[0].context == context


@pytest.mark.usefixtures("webhook_bot")
async def test_send_message_invalid_token(hass: HomeAssistant) -> None:
    """Test that a notify action that finds an invalid token starts reauth."""
    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.send_message",
            side_effect=InvalidToken("Unauthorized"),
        ),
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
    await hass.async_block_till_done()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "invalid_api_key"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
