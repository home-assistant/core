"""Tests for the telegram_bot component."""

import asyncio
import base64
from collections.abc import AsyncGenerator, Callable
from datetime import timedelta
import errno
import io
from ipaddress import ip_address
import logging
import os
from pathlib import Path
import ssl
from typing import Any
from unittest.mock import AsyncMock, MagicMock, mock_open, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import httpcore2
import httpx2
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_load_fixture,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from telegram import (
    Chat,
    File,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
    Message,
    Update,
)
from telegram.constants import ChatAction, ChatType, InputMediaType, ParseMode
from telegram.error import (
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)

from homeassistant.components.telegram_bot import bot as telegram_bot
from homeassistant.components.telegram_bot.bot import (
    ALLOWED_UPDATES,
    _read_file_as_bytesio,
)
from homeassistant.components.telegram_bot.const import (
    ATTR_MESSAGE_THREAD_ID,
    ATTR_PARSER,
    ATTR_REPLY_TO_MSGID,
    CONF_CHAT_ID,
    DOMAIN,
    PLATFORM_BROADCAST,
    SECTION_ADDITIONAL_SETTINGS,
    TelegramBotChatAction,
    TelegramBotParseMode,
    TelegramBotService,
    TelegramBotServiceArgument,
    TelegramBotServiceResponse,
)
from homeassistant.components.telegram_bot.webhooks import TELEGRAM_WEBHOOK_URL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_API_KEY,
    CONF_PLATFORM,
    HTTP_BASIC_AUTHENTICATION,
    HTTP_BEARER_AUTHENTICATION,
    HTTP_DIGEST_AUTHENTICATION,
    CommonServiceArgument,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Context,
    HomeAssistant,
    ServiceResponse,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.util import dt as dt_util, json as json_util
from homeassistant.util.file import write_utf8_file


async def test_webhook_platform_init(hass: HomeAssistant, webhook_bot) -> None:
    """Test initialization of the webhooks platform."""
    assert hass.services.has_service(DOMAIN, TelegramBotService.SEND_MESSAGE) is True


@pytest.mark.usefixtures("mock_external_calls", "mock_polling_calls")
async def test_polling_platform_init(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
) -> None:
    """Test initialization of the polling platform."""
    mock_polling_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, TelegramBotService.SEND_MESSAGE) is True


async def test_polling_platform_init_failed(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
) -> None:
    """Test failed initialization of the polling platform."""
    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.get_me",
        side_effect=NetworkError("mock network error"),
    ) as mock_get_me:
        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_get_me.assert_called_once()
    assert mock_polling_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_external_calls")
async def test_polling_platform_setup_failed(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
) -> None:
    """Test setup fails when the bot platform cannot be set up."""
    with patch(
        "homeassistant.components.telegram_bot.polling.async_setup_bot_platform",
        side_effect=RuntimeError("mock platform error"),
    ):
        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_polling_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_polling_config_entry.reason == "Failed to set up the Telegram bot"


@pytest.mark.usefixtures("mock_external_calls")
async def test_polling_platform_stopped_when_setup_fails(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
) -> None:
    """Test polling stops when setup fails after polling has started."""
    with (
        patch(
            "homeassistant.components.telegram_bot.polling.ApplicationBuilder"
        ) as application_builder_class,
        patch(
            "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
            side_effect=RuntimeError("mock forward error"),
        ),
    ):
        application = (
            application_builder_class.return_value.bot.return_value.build.return_value
        )
        application.initialize = AsyncMock()
        application.updater.start_polling = AsyncMock()
        application.start = AsyncMock()
        application.updater.stop = AsyncMock()
        application.stop = AsyncMock()
        application.shutdown = AsyncMock()

        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_polling_config_entry.state is ConfigEntryState.SETUP_ERROR
    application.updater.start_polling.assert_awaited_once()
    application.updater.stop.assert_awaited_once()
    application.stop.assert_awaited_once()
    application.shutdown.assert_awaited_once()


async def test_polling_platform_init_failed_does_not_log_token(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a connection failure does not put the bot token in the log."""
    api_key = mock_polling_config_entry.data[CONF_API_KEY]
    # The Telegram API URL embeds the bot token, and library errors quote it.
    error = NetworkError(
        "httpx2.HTTPStatusError: Client error '401 Unauthorized' for url "
        f"'https://api.telegram.org/bot{api_key}/getMe'"
    )

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.get_me", side_effect=error
    ):
        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_polling_config_entry.state is ConfigEntryState.SETUP_RETRY
    # Home Assistant strips the trailing period from translated messages.
    assert mock_polling_config_entry.reason == "Could not connect to Telegram"

    # Nothing at any level may carry the token: not the info line, not the
    # traceback config entry setup logs, not the library's own debug output.
    assert api_key not in caplog.text


@pytest.mark.parametrize(
    ("service", "input"),
    [
        (
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.MESSAGE: "test_message",
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
            },
        ),
        (
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.KEYBOARD: [
                    "/command1, /command2",
                    "/command3",
                ],
                TelegramBotServiceArgument.MESSAGE: "test_message",
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.HTML,
                TelegramBotServiceArgument.DISABLE_NOTIFICATION: True,
                TelegramBotServiceArgument.DISABLE_WEB_PAGE_PREVIEW: True,
                TelegramBotServiceArgument.MESSAGE_TAG: "mock_tag",
                TelegramBotServiceArgument.REPLY_TO_MESSAGE_ID: 12345,
            },
        ),
        (
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.KEYBOARD: [],
                TelegramBotServiceArgument.MESSAGE: "test_message",
            },
        ),
        (
            TelegramBotService.SEND_STICKER,
            {
                TelegramBotServiceArgument.STICKER_ID: "1",
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
            },
        ),
        (
            TelegramBotService.SEND_POLL,
            {
                TelegramBotServiceArgument.QUESTION: "Question",
                TelegramBotServiceArgument.OPTIONS: ["Yes", "No"],
            },
        ),
        (
            TelegramBotService.SEND_LOCATION,
            {
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
                TelegramBotServiceArgument.LONGITUDE: "1.123",
                TelegramBotServiceArgument.LATITUDE: "1.123",
            },
        ),
    ],
)
async def test_send_message(
    hass: HomeAssistant, webhook_bot, service: str, input: dict[str, Any]
) -> None:
    """Test services that do not require files to be sent."""
    context = Context()
    events = async_capture_events(hass, "telegram_sent")

    response = await hass.services.async_call(
        DOMAIN,
        service,
        input,
        blocking=True,
        context=context,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].context == context

    assert events[0].data["bot"]["id"] == 123456
    assert events[0].data["bot"]["first_name"] == "Testbot"
    assert events[0].data["bot"]["last_name"] == "mock last name"
    assert events[0].data["bot"]["username"] == "mock_bot"

    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 12345678,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat",
            }
        ]
    }


@pytest.mark.parametrize(
    ("input", "expected"),
    [
        (
            {
                TelegramBotServiceArgument.MESSAGE: "test_message",
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.PLAIN_TEXT,
                TelegramBotServiceArgument.INLINE_KEYBOARD: "command1:/cmd1,/cmd2,mock_link:https://mock_link",
            },
            InlineKeyboardMarkup(
                # 1 row with 3 buttons
                [
                    [
                        InlineKeyboardButton(callback_data="/cmd1", text="command1"),
                        InlineKeyboardButton(callback_data="/cmd2", text="CMD2"),
                        InlineKeyboardButton(url="https://mock_link", text="mock_link"),
                    ]
                ]
            ),
        ),
        (
            {
                TelegramBotServiceArgument.MESSAGE: "test_message",
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.PLAIN_TEXT,
                TelegramBotServiceArgument.INLINE_KEYBOARD: [
                    [["command1", "/cmd1"]],
                    [["mock_link", "https://mock_link"]],
                ],
            },
            InlineKeyboardMarkup(
                # 2 rows each with 1 button
                [
                    [InlineKeyboardButton(callback_data="/cmd1", text="command1")],
                    [InlineKeyboardButton(url="https://mock_link", text="mock_link")],
                ]
            ),
        ),
    ],
)
async def test_send_message_with_inline_keyboard(
    hass: HomeAssistant,
    webhook_bot,
    input: dict[str, Any],
    expected: InlineKeyboardMarkup,
) -> None:
    """Test the send_message service.

    Tests any service that does not require files to be sent.
    """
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
        response = await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            input,
            blocking=True,
            context=context,
            return_response=True,
        )
        await hass.async_block_till_done()

        mock_send_message.assert_called_once_with(
            12345678,
            "test_message",
            parse_mode=None,
            disable_web_page_preview=None,
            disable_notification=False,
            reply_to_message_id=None,
            reply_markup=expected,
            message_thread_id=None,
        )

    assert len(events) == 1
    assert events[0].context == context

    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 12345678,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat",
            }
        ]
    }


async def test_send_sticker_partial_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test the send_sticker service with multiple targets."""

    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.load_data",
        ) as mock_load_data,
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.send_sticker"
        ) as mock_send_sticker,
    ):
        mock_send_sticker.side_effect = NetworkError("mock network error")

        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                TelegramBotService.SEND_STICKER,
                {
                    TelegramBotServiceArgument.URL: "https://mock_sticker_url",
                    TelegramBotServiceArgument.CHAT_ID: [123456, 654321],
                },
                blocking=True,
                return_response=True,
            )

    await hass.async_block_till_done()

    assert mock_load_data.call_count == 2
    assert mock_send_sticker.call_count == 2
    assert err.value.translation_key == "multiple_errors"
    assert err.value.translation_placeholders == {
        "errors": (
            "`entity_id` notify.mock_chat_1:"
            " mock network error\n"
            "`entity_id` notify.mock_chat_2:"
            " mock network error"
        )
    }


async def test_send_sticker_error(hass: HomeAssistant, webhook_bot) -> None:
    """Test the send_message service with an error."""
    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.send_sticker",
    ) as mock_bot:
        mock_bot.side_effect = NetworkError("mock network error")

        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                TelegramBotService.SEND_STICKER,
                {
                    TelegramBotServiceArgument.STICKER_ID: "mock sticker id",
                },
                blocking=True,
            )

    await hass.async_block_till_done()

    mock_bot.assert_called_once()
    assert err.typename == "HomeAssistantError"
    assert "mock network error" in str(err.value)
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "action_failed"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.parametrize(
    "config_entry_fixture",
    [
        pytest.param("mock_broadcast_config_entry", id="broadcast"),
        pytest.param("mock_webhooks_config_entry", id="webhooks"),
    ],
)
@pytest.mark.usefixtures("mock_external_calls", "mock_register_webhook")
async def test_action_invalid_token_starts_reauth(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    config_entry_fixture: str,
) -> None:
    """Test that an action that finds an invalid token starts one reauth flow."""
    config_entry: MockConfigEntry = request.getfixturevalue(config_entry_fixture)
    chat_id = next(iter(config_entry.subentries.values())).data[CONF_CHAT_ID]
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.send_message",
        side_effect=InvalidToken("Unauthorized"),
    ) as mock_send_message:
        for _ in range(2):
            with pytest.raises(HomeAssistantError) as err:
                await hass.services.async_call(
                    DOMAIN,
                    TelegramBotService.SEND_MESSAGE,
                    {
                        TelegramBotServiceArgument.MESSAGE: "mock message",
                        TelegramBotServiceArgument.CHAT_ID: chat_id,
                    },
                    blocking=True,
                )
            await hass.async_block_till_done()
            assert err.value.translation_domain == DOMAIN
            assert err.value.translation_key == "invalid_api_key"

    assert mock_send_message.call_count == 2
    assert config_entry.state is ConfigEntryState.LOADED
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == config_entry.entry_id


async def test_send_message_with_invalid_inline_keyboard(
    hass: HomeAssistant,
    webhook_bot,
) -> None:
    """Test the send_message service with invalid inline keyboard."""

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.MESSAGE: "test_message",
                TelegramBotServiceArgument.INLINE_KEYBOARD: 1,
            },
            blocking=True,
            return_response=True,
        )

    await hass.async_block_till_done()
    assert err.value.translation_key == "invalid_inline_keyboard"


@patch(
    "builtins.open",
    mock_open(
        read_data=base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAABgAAAAYCAYAAADgdz34AAAABHNCSVQICAgIfAhkiAAAAAlwSFlzAAAApgAAAKYB3X3/OAAAABl0RVh0U29mdHdhcmUAd3d3Lmlua3NjYXBlLm9yZ5vuPBoAAANCSURBVEiJtZZPbBtFFMZ/M7ubXdtdb1xSFyeilBapySVU8h8OoFaooFSqiihIVIpQBKci6KEg9Q6H9kovIHoCIVQJJCKE1ENFjnAgcaSGC6rEnxBwA04Tx43t2FnvDAfjkNibxgHxnWb2e/u992bee7tCa00YFsffekFY+nUzFtjW0LrvjRXrCDIAaPLlW0nHL0SsZtVoaF98mLrx3pdhOqLtYPHChahZcYYO7KvPFxvRl5XPp1sN3adWiD1ZAqD6XYK1b/dvE5IWryTt2udLFedwc1+9kLp+vbbpoDh+6TklxBeAi9TL0taeWpdmZzQDry0AcO+jQ12RyohqqoYoo8RDwJrU+qXkjWtfi8Xxt58BdQuwQs9qC/afLwCw8tnQbqYAPsgxE1S6F3EAIXux2oQFKm0ihMsOF71dHYx+f3NND68ghCu1YIoePPQN1pGRABkJ6Bus96CutRZMydTl+TvuiRW1m3n0eDl0vRPcEysqdXn+jsQPsrHMquGeXEaY4Yk4wxWcY5V/9scqOMOVUFthatyTy8QyqwZ+kDURKoMWxNKr2EeqVKcTNOajqKoBgOE28U4tdQl5p5bwCw7BWquaZSzAPlwjlithJtp3pTImSqQRrb2Z8PHGigD4RZuNX6JYj6wj7O4TFLbCO/Mn/m8R+h6rYSUb3ekokRY6f/YukArN979jcW+V/S8g0eT/N3VN3kTqWbQ428m9/8k0P/1aIhF36PccEl6EhOcAUCrXKZXXWS3XKd2vc/TRBG9O5ELC17MmWubD2nKhUKZa26Ba2+D3P+4/MNCFwg59oWVeYhkzgN/JDR8deKBoD7Y+ljEjGZ0sosXVTvbc6RHirr2reNy1OXd6pJsQ+gqjk8VWFYmHrwBzW/n+uMPFiRwHB2I7ih8ciHFxIkd/3Omk5tCDV1t+2nNu5sxxpDFNx+huNhVT3/zMDz8usXC3ddaHBj1GHj/As08fwTS7Kt1HBTmyN29vdwAw+/wbwLVOJ3uAD1wi/dUH7Qei66PfyuRj4Ik9is+hglfbkbfR3cnZm7chlUWLdwmprtCohX4HUtlOcQjLYCu+fzGJH2QRKvP3UNz8bWk1qMxjGTOMThZ3kvgLI5AzFfo379UAAAAASUVORK5CYII="
        )
    ),
    create=True,
)
def _read_file_as_bytesio_mock(file_path):
    """Convert file to BytesIO for testing."""
    _file = None

    with open(file_path, encoding="utf8") as file_handler:
        _file = io.BytesIO(file_handler.read())

    _file.name = "dummy"
    _file.seek(0)

    return _file


@pytest.fixture
def allowlist_tmp_path(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Allow download_file to write into the temporary directory."""
    hass.config.allowlist_external_dirs = {
        *hass.config.allowlist_external_dirs,
        tmp_path.resolve().as_posix(),
    }
    return tmp_path


async def _run_download_file_service_with_mocks(
    hass: HomeAssistant,
    schema_request: dict[str, Any],
    telegram_file: File,
    download_bytes: Any,
) -> tuple[AsyncMock, AsyncMock, dict[str, Any], ServiceResponse]:
    """Run the download_file service with common mocks and return mocks/results.

    Returns (get_file_mock, download_as_bytearray_mock, write_called)
    """
    write_called: dict[str, Any] = {}

    def fake_write_bytes(self, data: bytes) -> None:
        write_called["self"] = self
        write_called["data"] = data

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
            AsyncMock(return_value=telegram_file),
        ) as get_file_mock,
        patch(
            "telegram.File.download_as_bytearray",
            AsyncMock(return_value=download_bytes),
        ) as download_as_bytearray_mock,
        patch("pathlib.Path.write_bytes", new=fake_write_bytes),
    ):
        response = await hass.services.async_call(
            DOMAIN,
            "download_file",
            schema_request,
            blocking=True,
            return_response=True,
        )
        await hass.async_block_till_done()

    return get_file_mock, download_as_bytearray_mock, write_called, response


def _assert_download_file_mocks_calls(
    file_content,
    expected_path,
    file_id,
    get_file_mock,
    download_as_bytearray_mock,
    write_called,
):
    """Common assert for mocks calls."""
    get_file_mock.assert_called_once_with(file_id=file_id)
    download_as_bytearray_mock.assert_called_once()
    assert "self" in write_called
    assert str(write_called["self"]) == expected_path
    assert write_called["data"] == file_content


def _assert_download_file_response(
    response: ServiceResponse, expected_path: str
) -> None:
    """Assert download file response."""
    assert response is not None
    assert len(response.keys()) == 1
    assert TelegramBotServiceResponse.FILE_PATH in response
    assert response[TelegramBotServiceResponse.FILE_PATH] == expected_path


async def test_send_chat_action(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test the send_chat_action service."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.send_chat_action",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_CHAT_ACTION,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_broadcast_config_entry.entry_id,
                TelegramBotServiceArgument.CHAT_ID: [123456],
                TelegramBotServiceArgument.CHAT_ACTION: TelegramBotChatAction.TYPING,
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: 123,
            },
            blocking=True,
            return_response=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once()
    mock.assert_called_with(
        chat_id=123456, action=ChatAction.TYPING, message_thread_id=123
    )


@pytest.mark.parametrize(
    "service",
    [
        TelegramBotService.SEND_PHOTO,
        TelegramBotService.SEND_ANIMATION,
        TelegramBotService.SEND_VIDEO,
        TelegramBotService.SEND_VOICE,
        TelegramBotService.SEND_DOCUMENT,
    ],
)
async def test_send_file(hass: HomeAssistant, webhook_bot, service: str) -> None:
    """Test the send_file service (photo, animation, video, document...)."""
    context = Context()
    events = async_capture_events(hass, "telegram_sent")

    hass.config.allowlist_external_dirs.add("/media/")

    # Mock the file handler read with our base64 encoded dummy file
    with patch(
        "homeassistant.components.telegram_bot.bot._read_file_as_bytesio",
        _read_file_as_bytesio_mock,
    ):
        response = await hass.services.async_call(
            DOMAIN,
            service,
            {
                TelegramBotServiceArgument.FILE: "/media/dummy",
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
            },
            blocking=True,
            context=context,
            return_response=True,
        )
        await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].context == context

    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 12345678,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat",
            }
        ]
    }


async def test_send_message_thread(hass: HomeAssistant, webhook_bot) -> None:
    """Test the send_message service for threads."""
    context = Context()
    events = async_capture_events(hass, "telegram_sent")

    await hass.services.async_call(
        DOMAIN,
        TelegramBotService.SEND_MESSAGE,
        {
            TelegramBotServiceArgument.MESSAGE: "test_message",
            TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
        },
        blocking=True,
        context=context,
    )
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].context == context
    assert events[0].data[ATTR_MESSAGE_THREAD_ID] == 123


@pytest.mark.parametrize(
    "reply_content",
    [
        pytest.param({"text": "ORIGINAL MESSAGE"}, id="text"),
        pytest.param(
            {
                "photo": [
                    {
                        "file_id": "photo-file-id",
                        "file_unique_id": "photo-file-unique-id",
                        "width": 640,
                        "height": 480,
                    }
                ]
            },
            id="photo",
        ),
    ],
)
async def test_webhook_endpoint_generates_telegram_text_reply_event(
    hass: HomeAssistant,
    webhook_bot: None,
    hass_client: ClientSessionGenerator,
    update_message_text: dict[str, Any],
    mock_generate_secret_token: str,
    reply_content: dict[str, Any],
) -> None:
    """Test a reply includes the replied-to message ID in the text event."""
    update_message_text["message"]["reply_to_message"] = {
        "message_id": 42,
        "date": 1441645500,
        "chat": update_message_text["message"]["chat"],
        **reply_content,
    }
    client = await hass_client()
    events = async_capture_events(hass, "telegram_text")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=update_message_text,
        headers={"X-Telegram-Bot-Api-Secret-Token": mock_generate_secret_token},
    )
    assert response.status == 200
    assert (await response.read()).decode("utf-8") == ""

    # Make sure event has fired
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["text"] == update_message_text["message"]["text"]
    assert (
        events[0].data[ATTR_REPLY_TO_MSGID]
        == (update_message_text["message"]["reply_to_message"]["message_id"])
    )
    assert isinstance(events[0].context, Context)


async def test_webhook_endpoint_generates_telegram_command_event(
    hass: HomeAssistant,
    webhook_bot,
    hass_client: ClientSessionGenerator,
    update_message_command,
    mock_generate_secret_token,
) -> None:
    """POST to webhook endpoint and assert fired telegram_command event."""
    client = await hass_client()
    events = async_capture_events(hass, "telegram_command")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=update_message_command,
        headers={"X-Telegram-Bot-Api-Secret-Token": mock_generate_secret_token},
    )
    assert response.status == 200
    assert (await response.read()).decode("utf-8") == ""

    # Make sure event has fired
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["command"] == update_message_command["message"]["text"]
    assert isinstance(events[0].context, Context)


async def test_webhook_callback_inline_query(
    hass: HomeAssistant,
    webhook_bot,
    hass_client: ClientSessionGenerator,
    update_callback_query,
    mock_generate_secret_token,
) -> None:
    """Test callback query triggered by inline query."""
    client = await hass_client()
    events = async_capture_events(hass, "telegram_callback")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=update_callback_query,
        headers={"X-Telegram-Bot-Api-Secret-Token": mock_generate_secret_token},
    )
    assert response.status == 200
    assert (await response.read()).decode("utf-8") == ""

    # Make sure event has fired
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["data"] == update_callback_query["callback_query"]["data"]
    assert isinstance(events[0].context, Context)


async def test_webhook_callback_inline_keyboard(
    hass: HomeAssistant,
    webhook_bot: None,
    hass_client: ClientSessionGenerator,
    update_callback_inline_keyboard,
    mock_generate_secret_token,
) -> None:
    """Test callback query triggered by inline keyboard button."""
    client = await hass_client()
    events = async_capture_events(hass, "telegram_callback")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=update_callback_inline_keyboard,
        headers={"X-Telegram-Bot-Api-Secret-Token": mock_generate_secret_token},
    )
    assert response.status == 200
    assert (await response.read()).decode("utf-8") == ""

    # Make sure event has fired
    await hass.async_block_till_done()

    assert len(events) == 1
    assert (
        events[0].data["chat_id"]
        == update_callback_inline_keyboard["callback_query"]["message"]["chat"]["id"]
    )
    expected_message = {
        **update_callback_inline_keyboard["callback_query"]["message"],
        "delete_chat_photo": False,
        "group_chat_created": False,
        "supergroup_chat_created": False,
        "channel_chat_created": False,
    }
    assert events[0].data["message"] == expected_message
    assert events[0].data["data"] == "/command arg1 arg2"
    assert events[0].data["command"] == "/command"
    assert events[0].data["args"] == ["arg1", "arg2"]
    assert isinstance(events[0].context, Context)


@pytest.mark.parametrize(
    ("attachment_type"),
    [
        ("photo"),
        ("document"),
    ],
)
async def test_webhook_endpoint_generates_telegram_attachment_event(
    hass: HomeAssistant,
    webhook_bot: None,
    hass_client: ClientSessionGenerator,
    mock_generate_secret_token: str,
    attachment_type: str,
) -> None:
    """POST to webhook and assert fired telegram_attachment event."""
    client = await hass_client()
    events = async_capture_events(hass, "telegram_attachment")
    update_message_attachment = await async_load_fixture(
        hass, f"update_message_attachment_{attachment_type}.json", DOMAIN
    )

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        data=update_message_attachment,
        headers={
            "X-Telegram-Bot-Api-Secret-Token": mock_generate_secret_token,
            "Content-Type": "application/json",
        },
    )
    assert response.status == 200
    assert (await response.read()).decode("utf-8") == ""

    # Make sure event has fired
    await hass.async_block_till_done()

    assert len(events) == 1
    loaded = json_util.json_loads(update_message_attachment)
    if attachment_type == "photo":
        expected_file_id = loaded["message"]["photo"][-1]["file_id"]
    else:
        expected_file_id = loaded["message"][attachment_type]["file_id"]

    assert events[0].data["file_id"] == expected_file_id
    assert isinstance(events[0].context, Context)


async def test_polling_platform_allowed_updates(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test polling asks for the updates the integration handles.

    Telegram keeps the setting per bot and reuses the last one it was given
    when it is omitted, so it has to be sent on every start.
    """
    with patch(
        "homeassistant.components.telegram_bot.polling.ApplicationBuilder"
    ) as application_builder_class:
        application = (
            application_builder_class.return_value.bot.return_value.build.return_value
        )
        application.updater.start_polling = AsyncMock()
        application.updater.stop = AsyncMock()
        application.initialize = AsyncMock()
        application.start = AsyncMock()
        application.stop = AsyncMock()
        application.shutdown = AsyncMock()

        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

    assert (
        application.updater.start_polling.call_args.kwargs["allowed_updates"]
        == ALLOWED_UPDATES
    )


async def test_polling_platform_message_text_update(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    update_message_text,
    mock_external_calls: None,
) -> None:
    """Test update_handler with an Update fires telegram_text event."""
    events = async_capture_events(hass, "telegram_text")

    with patch(
        "homeassistant.components.telegram_bot.polling.ApplicationBuilder"
    ) as application_builder_class:
        # Set up the integration with the polling platform inside
        # the patch context manager.
        application = (
            application_builder_class.return_value.bot.return_value.build.return_value
        )
        application.updater.start_polling = AsyncMock()
        application.updater.stop = AsyncMock()
        application.initialize = AsyncMock()
        application.start = AsyncMock()
        application.stop = AsyncMock()
        application.shutdown = AsyncMock()

        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

        # Then call the callback and assert events fired.
        handler = application.add_handler.call_args[0][0]
        handle_update_callback = handler.callback

        # Create Update object using library API.
        application.bot.defaults.tzinfo = None
        update = Update.de_json(update_message_text, application.bot)

        # handle_update_callback == BaseTelegramBot.update_handler
        await handle_update_callback(update, None)

    # Make sure event has fired
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["text"] == update_message_text["message"]["text"]
    assert (
        events[0].data["bot"]["config_entry_id"] == mock_polling_config_entry.entry_id
    )
    assert events[0].data["bot"]["id"] == 123456
    assert events[0].data["bot"]["first_name"] == "Testbot"
    assert events[0].data["bot"]["last_name"] == "mock last name"
    assert events[0].data["bot"]["username"] == "mock_bot"

    assert isinstance(events[0].context, Context)


@pytest.mark.parametrize(
    ("error", "log_message"),
    [
        (
            TelegramError("Telegram error"),
            'caused error: "Telegram error"',
        ),
        (NetworkError("Network error"), ""),
        (RetryAfter(42), ""),
        (TimedOut("TimedOut error"), ""),
    ],
)
async def test_polling_platform_add_error_handler(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    update_message_text: dict[str, Any],
    mock_external_calls: None,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    log_message: str,
) -> None:
    """Test polling add error handler."""
    with patch(
        "homeassistant.components.telegram_bot.polling.ApplicationBuilder"
    ) as application_builder_class:
        application = (
            application_builder_class.return_value.bot.return_value.build.return_value
        )
        application.updater.stop = AsyncMock()
        application.initialize = AsyncMock()
        application.updater.start_polling = AsyncMock()
        application.start = AsyncMock()
        application.stop = AsyncMock()
        application.shutdown = AsyncMock()
        application.bot.defaults.tzinfo = None

        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

        update = Update.de_json(update_message_text, application.bot)
        process_error = application.add_error_handler.call_args[0][0]
        await process_error(update, MagicMock(error=error))

        assert log_message in caplog.text


@pytest.mark.parametrize(
    ("error", "log_message"),
    [
        (
            TelegramError("Telegram error"),
            "TelegramError: Telegram error",
        ),
        (NetworkError("Network error"), ""),
        (RetryAfter(42), ""),
        (TimedOut("TimedOut error"), ""),
    ],
)
async def test_polling_platform_start_polling_error_callback(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    mock_external_calls: None,
    error: Exception,
    log_message: str,
) -> None:
    """Test polling add error handler."""
    with patch(
        "homeassistant.components.telegram_bot.polling.ApplicationBuilder"
    ) as application_builder_class:
        application = (
            application_builder_class.return_value.bot.return_value.build.return_value
        )
        application.initialize = AsyncMock()
        application.updater.start_polling = AsyncMock()
        application.start = AsyncMock()
        application.updater.stop = AsyncMock()
        application.stop = AsyncMock()
        application.shutdown = AsyncMock()

        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

        error_callback = application.updater.start_polling.call_args.kwargs[
            "error_callback"
        ]

        error_callback(error)

        assert log_message in caplog.text


@pytest.mark.usefixtures("mock_external_calls")
async def test_polling_invalid_token_starts_reauth(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an invalid token while polling starts reauth and the entry unloads."""
    with patch(
        "telegram.Bot.get_updates", side_effect=InvalidToken("Unauthorized")
    ) as mock_get_updates:
        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_polling_config_entry.state is ConfigEntryState.LOADED
        flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert len(flows) == 1
        assert flows[0]["context"]["source"] == SOURCE_REAUTH
        assert flows[0]["context"]["entry_id"] == mock_polling_config_entry.entry_id
        assert "Polling stopped because the API key is not valid" in caplog.text
        assert "Aborting retry loop" not in caplog.text
        assert "Traceback" not in caplog.text

        assert await hass.config_entries.async_unload(
            mock_polling_config_entry.entry_id
        )
        await hass.async_block_till_done()

    assert mock_polling_config_entry.state is ConfigEntryState.NOT_LOADED
    # The last call to confirm the offset on stop does not reach the API.
    mock_get_updates.assert_awaited_once()
    assert "Traceback" not in caplog.text


@pytest.mark.usefixtures("mock_external_calls")
async def test_reauth_after_invalid_token_while_polling_reloads_entry(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
) -> None:
    """Test a reauth after polling found an invalid token reloads the entry."""
    with patch("telegram.Bot.get_updates", side_effect=InvalidToken("Unauthorized")):
        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

        flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert len(flows) == 1

    with patch("telegram.Bot.get_updates", return_value=()) as mock_get_updates:
        result = await hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], {CONF_API_KEY: "new mock api key"}
        )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert mock_polling_config_entry.state is ConfigEntryState.LOADED
        # The reloaded entry polls again.
        mock_get_updates.assert_awaited()


@pytest.mark.usefixtures("mock_external_calls")
async def test_reauth_after_invalid_token_on_setup_reloads_entry(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
) -> None:
    """Test a reauth after setup failed on an invalid token sets up the entry."""
    mock_polling_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.get_me",
        side_effect=InvalidToken("Unauthorized"),
    ):
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_polling_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {CONF_API_KEY: "new mock api key"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_polling_config_entry.data[CONF_API_KEY] == "new mock api key"
    assert mock_polling_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_external_calls")
async def test_polling_invalid_token_found_on_stop(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an invalid token found by the last call on stop does not block unload."""
    calls = 0

    async def get_updates(*args: Any, **kwargs: Any) -> tuple[Update, ...]:
        nonlocal calls
        calls += 1
        if calls == 1:
            # The long poll is still open when polling stops.
            await asyncio.Event().wait()
        raise InvalidToken("Unauthorized")

    with patch("telegram.Bot.get_updates", side_effect=get_updates):
        mock_polling_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_polling_config_entry.state is ConfigEntryState.LOADED

        assert await hass.config_entries.async_unload(
            mock_polling_config_entry.entry_id
        )
        await hass.async_block_till_done()

    assert mock_polling_config_entry.state is ConfigEntryState.NOT_LOADED
    assert calls == 2
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert "Traceback" not in caplog.text


async def test_webhook_endpoint_unauthorized_update_doesnt_generate_telegram_text_event(
    hass: HomeAssistant,
    webhook_bot,
    hass_client: ClientSessionGenerator,
    unauthorized_update_message_text,
    mock_generate_secret_token,
) -> None:
    """Update with unauthorized user/chat should not trigger event."""
    client = await hass_client()
    events = async_capture_events(hass, "telegram_text")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=unauthorized_update_message_text,
        headers={"X-Telegram-Bot-Api-Secret-Token": mock_generate_secret_token},
    )
    assert response.status == 200
    assert (await response.read()).decode("utf-8") == ""

    # Make sure any events would have fired
    await hass.async_block_till_done()

    assert len(events) == 0


async def test_webhook_endpoint_without_secret_token_is_denied(
    hass: HomeAssistant,
    webhook_bot,
    hass_client: ClientSessionGenerator,
    update_message_text,
) -> None:
    """Request without a secret token header should be denied."""
    client = await hass_client()
    async_capture_events(hass, "telegram_text")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=update_message_text,
    )
    assert response.status == 401


async def test_webhook_endpoint_invalid_secret_token_is_denied(
    hass: HomeAssistant,
    webhook_bot,
    hass_client: ClientSessionGenerator,
    update_message_text,
    incorrect_secret_token,
) -> None:
    """Request with an invalid secret token header should be denied."""
    client = await hass_client()
    async_capture_events(hass, "telegram_text")

    response = await client.post(
        f"{TELEGRAM_WEBHOOK_URL}_123456",
        json=update_message_text,
        headers={"X-Telegram-Bot-Api-Secret-Token": incorrect_secret_token},
    )
    assert response.status == 401


async def test_multiple_config_entries_error(
    hass: HomeAssistant,
    mock_polling_config_entry: MockConfigEntry,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    mock_polling_calls: None,
) -> None:
    """Test multiple config entries error."""

    # setup the first entry
    mock_polling_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_polling_config_entry.entry_id)
    await hass.async_block_till_done()

    # setup the second entry, a different bot with its own token
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="mock api key 2",
        data={**mock_broadcast_config_entry.data, CONF_API_KEY: "mock api key 2"},
        options=mock_broadcast_config_entry.options,
        minor_version=mock_broadcast_config_entry.minor_version,
    )
    second_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(second_entry.entry_id)
    await hass.async_block_till_done()
    assert second_entry.state is ConfigEntryState.LOADED

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.MESSAGE: "mock message",
            },
            blocking=True,
            return_response=True,
        )

    await hass.async_block_till_done()
    assert err.value.translation_key == "missing_notify_entities"


async def test_send_message_with_config_entry(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test send message using config entry."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    # test: send message to invalid chat id

    with pytest.raises(HomeAssistantError) as err:
        response = await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: mock_broadcast_config_entry.entry_id,
                TelegramBotServiceArgument.MESSAGE: "mock message",
                TelegramBotServiceArgument.CHAT_ID: [123456, 1],
            },
            blocking=True,
            return_response=True,
        )
    await hass.async_block_till_done()

    assert err.value.translation_key == "invalid_chat_ids"
    assert err.value.translation_placeholders == {
        "chat_ids": "1",
        "bot_name": "Mock Title",
    }

    # test: send message to valid chat id

    response = await hass.services.async_call(
        DOMAIN,
        TelegramBotService.SEND_MESSAGE,
        {
            CommonServiceArgument.CONFIG_ENTRY_ID: mock_broadcast_config_entry.entry_id,
            TelegramBotServiceArgument.MESSAGE: "mock message",
            TelegramBotServiceArgument.CHAT_ID: 123456,
        },
        blocking=True,
        return_response=True,
    )

    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 123456,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_1",
            }
        ]
    }


async def test_send_message_no_chat_id_error(
    hass: HomeAssistant,
    mock_external_calls: None,
) -> None:
    """Test send message using config entry with no whitelisted chat id."""
    mock_config_entry = MockConfigEntry(
        unique_id="mock api key",
        domain=DOMAIN,
        data={
            CONF_PLATFORM: PLATFORM_BROADCAST,
            CONF_API_KEY: "mock api key",
            SECTION_ADDITIONAL_SETTINGS: {},
        },
        options={ATTR_PARSER: TelegramBotParseMode.PLAIN_TEXT},
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.MESSAGE: "mock message",
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "missing_allowed_chat_ids"
    assert err.value.translation_placeholders == {"bot_name": "Mock Title"}


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(CommonServiceArgument.CONFIG_ENTRY_ID, id="config_entry_id"),
        pytest.param(CommonServiceArgument.ENTITY_ID, id="entity_id"),
    ],
)
async def test_send_message_config_entry_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    target: str,
) -> None:
    """Test send message to a bot that is not loaded, by entry or notify entity."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    target_values = {
        CommonServiceArgument.CONFIG_ENTRY_ID: mock_broadcast_config_entry.entry_id,
        CommonServiceArgument.ENTITY_ID: "notify.mock_chat_2",
    }
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                target: target_values[target],
                TelegramBotServiceArgument.MESSAGE: "mock message",
            },
            blocking=True,
            return_response=True,
        )

    await hass.async_block_till_done()
    assert err.value.translation_key == "entry_not_loaded"
    assert err.value.translation_placeholders == {"telegram_bot": "Mock Title"}


async def test_send_message_config_entry_wrong_domain(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test send message with a config entry of another integration."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    other_entry = MockConfigEntry(domain="other", title="Other entry")
    other_entry.add_to_hass(hass)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                CommonServiceArgument.CONFIG_ENTRY_ID: other_entry.entry_id,
                TelegramBotServiceArgument.MESSAGE: "mock message",
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert err.value.translation_key == "service_config_entry_wrong_domain"
    assert err.value.translation_placeholders == {
        "domain": DOMAIN,
        "entry_title": "Other entry",
    }


async def test_delete_message(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test delete message."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    # test: delete message with invalid chat id

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.DELETE_MESSAGE,
            {
                TelegramBotServiceArgument.CHAT_ID: 1,
                TelegramBotServiceArgument.MESSAGE_ID: "last",
            },
            blocking=True,
        )
    await hass.async_block_till_done()

    assert err.value.translation_key == "invalid_chat_ids"
    assert err.value.translation_placeholders == {
        "chat_ids": "1",
        "bot_name": "Mock Title",
    }

    # test: delete message with valid chat id

    response = await hass.services.async_call(
        DOMAIN,
        TelegramBotService.SEND_MESSAGE,
        {TelegramBotServiceArgument.MESSAGE: "mock message"},
        blocking=True,
        return_response=True,
    )
    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 123456,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_1",
            }
        ]
    }

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.delete_message",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.DELETE_MESSAGE,
            {
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.MESSAGE_ID: "last",
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once()


@pytest.mark.parametrize(
    ("media_type", "expected_media_class"),
    [
        (
            InputMediaType.ANIMATION,
            "InputMediaAnimation",
        ),
        (
            InputMediaType.AUDIO,
            "InputMediaAudio",
        ),
        (
            InputMediaType.DOCUMENT,
            "InputMediaDocument",
        ),
        (
            InputMediaType.PHOTO,
            "InputMediaPhoto",
        ),
        (
            InputMediaType.VIDEO,
            "InputMediaVideo",
        ),
    ],
)
async def test_edit_message_media(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    media_type: str,
    expected_media_class: str,
) -> None:
    """Test edit message media."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    hass.config.allowlist_external_dirs.add("/tmp/")  # noqa: S108
    write_utf8_file("/tmp/mock", "mock file contents")  # noqa: S108

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.edit_message_media",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.EDIT_MESSAGE_MEDIA,
            {
                TelegramBotServiceArgument.CAPTION: "mock caption",
                TelegramBotServiceArgument.FILE: "/tmp/mock",  # noqa: S108
                TelegramBotServiceArgument.MEDIA_TYPE: media_type,
                TelegramBotServiceArgument.MESSAGE_ID: 12345,
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.INLINE_KEYBOARD: "/mock",
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.MARKDOWN,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once()
    assert mock.call_args[1]["media"].__class__.__name__ == expected_media_class
    assert mock.call_args[1]["media"].caption == "mock caption"
    assert mock.call_args[1]["media"].parse_mode == TelegramBotParseMode.MARKDOWN
    assert mock.call_args[1]["chat_id"] == 123456
    assert mock.call_args[1]["message_id"] == 12345
    assert mock.call_args[1]["reply_markup"] == InlineKeyboardMarkup(
        [[InlineKeyboardButton(callback_data="/mock", text="MOCK")]]
    )


async def test_edit_message(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test edit message."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.edit_message_text",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.EDIT_MESSAGE,
            {
                TelegramBotServiceArgument.MESSAGE: "mock message",
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.MESSAGE_ID: 12345,
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.PLAIN_TEXT,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once_with(
        "mock message",
        chat_id=123456,
        message_id=12345,
        inline_message_id=None,
        parse_mode=None,
        disable_web_page_preview=None,
        reply_markup=None,
    )

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.edit_message_caption",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.EDIT_CAPTION,
            {
                TelegramBotServiceArgument.CAPTION: "mock caption",
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.MESSAGE_ID: 12345,
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.MARKDOWN_V2,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once_with(
        chat_id=123456,
        message_id=12345,
        inline_message_id=None,
        caption="mock caption",
        reply_markup=None,
        parse_mode=TelegramBotParseMode.MARKDOWN_V2,
    )

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.edit_message_reply_markup",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.EDIT_REPLYMARKUP,
            {
                TelegramBotServiceArgument.INLINE_KEYBOARD: [],
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.MESSAGE_ID: 12345,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once()


async def test_async_setup_entry_failed(
    hass: HomeAssistant, mock_broadcast_config_entry: MockConfigEntry
) -> None:
    """Test setup entry failed."""
    mock_broadcast_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.get_me",
    ) as mock_bot:
        mock_bot.side_effect = InvalidToken("mock invalid token error")

        await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)

    await hass.async_block_till_done()
    assert mock_broadcast_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_broadcast_config_entry.error_reason_translation_key == "invalid_api_key"


async def test_answer_callback_query(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test answer callback query."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.answer_callback_query"
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.ANSWER_CALLBACK_QUERY,
            {
                TelegramBotServiceArgument.MESSAGE: "mock message",
                TelegramBotServiceArgument.CALLBACK_QUERY_ID: 123456,
                TelegramBotServiceArgument.SHOW_ALERT: True,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once()
    mock.assert_called_with(
        123456,
        text="mock message",
        show_alert=True,
    )


async def test_leave_chat(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test answer callback query."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.leave_chat",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.LEAVE_CHAT,
            {
                TelegramBotServiceArgument.CHAT_ID: 123456,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once()
    mock.assert_called_with(
        123456,
    )


async def test_send_video(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test answer callback query."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    # test: invalid file path

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_VIDEO,
            {
                TelegramBotServiceArgument.FILE: "/mock/file",
            },
            blocking=True,
        )

    await hass.async_block_till_done()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "allowlist_external_dirs_error"

    # test: missing username input

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_VIDEO,
            {
                TelegramBotServiceArgument.URL: "https://mock",
                TelegramBotServiceArgument.AUTHENTICATION: HTTP_DIGEST_AUTHENTICATION,
                TelegramBotServiceArgument.PASSWORD: "mock password",
            },
            blocking=True,
        )

    await hass.async_block_till_done()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "missing_input"
    assert err.value.translation_placeholders == {"field": "Username"}

    # test: missing password input

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_VIDEO,
            {
                TelegramBotServiceArgument.URL: "https://mock",
                TelegramBotServiceArgument.AUTHENTICATION: HTTP_BEARER_AUTHENTICATION,
            },
            blocking=True,
        )

    await hass.async_block_till_done()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "missing_input"
    assert err.value.translation_placeholders == {"field": "Password"}

    # test: no url/file input

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_VIDEO,
            {},
            blocking=True,
        )

    await hass.async_block_till_done()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "missing_input"
    assert err.value.translation_placeholders == {"field": "URL or File"}

    # test: load file error (e.g. not found, permissions error)

    hass.config.allowlist_external_dirs.add("/tmp/")  # noqa: S108

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_VIDEO,
            {
                TelegramBotServiceArgument.FILE: "/tmp/not-exists",  # noqa: S108
            },
            blocking=True,
        )

    await hass.async_block_till_done()

    assert err.value.translation_domain == "homeassistant"
    assert err.value.translation_key == "os_read_not_found"
    assert err.value.translation_placeholders == {
        "path": "/tmp/not-exists"  # noqa: S108
    }

    # test: success with file
    write_utf8_file("/tmp/mock", "mock file contents")  # noqa: S108

    response = await hass.services.async_call(
        DOMAIN,
        TelegramBotService.SEND_VIDEO,
        {
            TelegramBotServiceArgument.FILE: "/tmp/mock",  # noqa: S108
        },
        blocking=True,
        return_response=True,
    )

    await hass.async_block_till_done()
    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 123456,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_1",
            }
        ]
    }

    # test: success with url

    with patch(
        "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get"
    ) as mock_get:
        mock_get.return_value = AsyncMock(status_code=200, content=b"mock content")

        response = await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_VIDEO,
            {
                TelegramBotServiceArgument.URL: "https://mock",
                TelegramBotServiceArgument.AUTHENTICATION: HTTP_DIGEST_AUTHENTICATION,
                TelegramBotServiceArgument.USERNAME: "mock_bot",
                TelegramBotServiceArgument.PASSWORD: "mock password",
            },
            blocking=True,
            return_response=True,
        )

    await hass.async_block_till_done()
    assert mock_get.call_count > 0
    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 123456,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_1",
            }
        ]
    }


@pytest.mark.parametrize(
    (
        "service_data",
        "get_kwargs",
        "translation_key",
        "translation_placeholders",
        "retry_warnings",
    ),
    [
        pytest.param(
            {
                TelegramBotServiceArgument.URL: "http://10.0.0.1:10443/webhook/secret-token/takePicture"
            },
            {
                "side_effect": httpx2.RemoteProtocolError(
                    "Server disconnected without sending a response."
                )
            },
            "failed_to_load_url",
            {
                "url": "http://10.0.0.1:10443",
                "error": "Server disconnected without sending a response.",
            },
            [],
            id="server_disconnected",
        ),
        pytest.param(
            {
                TelegramBotServiceArgument.URL: "https://user:secret@mock:8443/path?token=secret",
                TelegramBotServiceArgument.AUTHENTICATION: HTTP_BASIC_AUTHENTICATION,
                TelegramBotServiceArgument.USERNAME: "mock_bot",
                TelegramBotServiceArgument.PASSWORD: "mock password",
            },
            {"return_value": AsyncMock(status_code=404, text="Success")},
            "failed_to_load_url_status",
            {"url": "https://mock:8443", "status_code": "404"},
            [
                f"Status code 404 (retry #{retry}) loading https://mock:8443"
                for retry in range(1, 6)
            ],
            id="status_code",
        ),
        pytest.param(
            {
                TelegramBotServiceArgument.URL: "https://user:secret@mock/secret-id/snap.jpg?token=secret"
            },
            {"return_value": AsyncMock(status_code=200, content=b"")},
            "failed_to_load_url_empty",
            {"url": "https://mock"},
            [f"Empty data (retry #{retry}) in https://mock" for retry in range(1, 6)],
            id="empty_response",
        ),
        pytest.param(
            {
                TelegramBotServiceArgument.URL: "invalid url",
                TelegramBotServiceArgument.VERIFY_SSL: True,
                TelegramBotServiceArgument.AUTHENTICATION: HTTP_BEARER_AUTHENTICATION,
                TelegramBotServiceArgument.PASSWORD: "mock password",
            },
            {
                "side_effect": httpx2.UnsupportedProtocol(
                    "Request URL is missing an 'http://' or 'https://' protocol."
                )
            },
            "failed_to_load_url",
            {
                "url": "URL",
                "error": "Request URL is missing an 'http://' or 'https://' protocol.",
            },
            [],
            id="invalid_url",
        ),
        pytest.param(
            {TelegramBotServiceArgument.URL: "mock/webhook/secret-token?token=secret"},
            {
                "side_effect": httpx2.UnsupportedProtocol(
                    "Request URL is missing an 'http://' or 'https://' protocol."
                )
            },
            "failed_to_load_url",
            {
                "url": "URL",
                "error": "Request URL is missing an 'http://' or 'https://' protocol.",
            },
            [],
            id="no_scheme_with_secret",
        ),
        pytest.param(
            {TelegramBotServiceArgument.URL: "https://user:secret@mock:port/p?token=x"},
            {"side_effect": httpx2.InvalidURL("Invalid port: 'port'")},
            "failed_to_load_url",
            {"url": "URL", "error": "Invalid port: 'port'"},
            [],
            id="invalid_port_with_credentials",
        ),
    ],
)
@pytest.mark.usefixtures("mock_external_calls")
async def test_send_video_url_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    service_data: dict[str, Any],
    get_kwargs: dict[str, Any],
    translation_key: str,
    translation_placeholders: dict[str, str],
    retry_warnings: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test loading a URL fails with only the origin of the URL in errors and logs."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.telegram_bot")
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            **get_kwargs,
        ),
        patch("homeassistant.components.telegram_bot.bot._RETRY_DELAY", 0),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN, TelegramBotService.SEND_VIDEO, service_data, blocking=True
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == translation_placeholders
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ] == retry_warnings
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    ("url", "file_name", "input_file_name", "mime_type"),
    [
        pytest.param(
            "https://user:secret@mock:8443/api/secret-id/snap.jpg?token=secret#secret",
            "snap.jpg",
            "snap.jpg",
            "image/jpeg",
            id="credentials_path_query",
        ),
        pytest.param(
            "https://mock/my%20snap.jpg",
            "my snap.jpg",
            "my snap.jpg",
            "image/jpeg",
            id="percent_encoded",
        ),
        pytest.param(
            "https://user:secret@mock/?token=secret",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="no_path",
        ),
        pytest.param(
            "https://mock/snap.jpg;jsessionid=secret",
            "snap.jpg",
            "snap.jpg",
            "image/jpeg",
            id="path_parameters",
        ),
        pytest.param(
            "https://mock/;jsessionid=secret",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="only_path_parameters",
        ),
        pytest.param(
            "https://mock/notes%3Bfinal.pdf",
            "notes;final.pdf",
            "notes;final.pdf",
            "application/pdf",
            id="encoded_semicolon",
        ),
        pytest.param(
            "https://mock/notes%3Bfinal.pdf;jsessionid=secret",
            "notes;final.pdf",
            "notes;final.pdf",
            "application/pdf",
            id="encoded_semicolon_and_path_parameters",
        ),
        pytest.param(
            "https://mock/a%3Bb.pdf;c%3Bd",
            "a;b.pdf",
            "a;b.pdf",
            "application/pdf",
            id="encoded_semicolon_in_path_parameters",
        ),
        pytest.param(
            "https://mock/a/snap.jpg/..",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="dot_dot_segment",
        ),
        pytest.param(
            "https://mock/a/snap.jpg/.",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="dot_segment",
        ),
        pytest.param(
            "https://mock/a/%2e%2e",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="encoded_dot_dot_segment",
        ),
        pytest.param(
            "https://mock/a/..;jsessionid=secret",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="dot_dot_segment_and_path_parameters",
        ),
        pytest.param(
            "https://mock/a%2F..",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="encoded_slash_dot_dot",
        ),
        pytest.param(
            "https://mock/snap%E9.jpg",
            "snap.jpg",
            "snap.jpg",
            "image/jpeg",
            id="invalid_utf8",
        ),
        pytest.param(
            "https://mock/dir%2Fsnap.jpg",
            "snap.jpg",
            "snap.jpg",
            "image/jpeg",
            id="encoded_slash",
        ),
        pytest.param(
            "https://mock/snap%0D%0A%00.jpg",
            "snap.jpg",
            "snap.jpg",
            "image/jpeg",
            id="control_characters",
        ),
        pytest.param(
            "https://mock/snap%E2%80%AEgpj.png",
            "snapgpj.png",
            "snapgpj.png",
            "image/png",
            id="bidi_override",
        ),
        # yarl can't parse this URL, so this covers the fallback when the file
        # name can't be parsed
        pytest.param(
            "https://user:secret@[mock/snap.jpg?token=secret",
            None,
            "application.octet-stream",
            "application/octet-stream",
            id="invalid_url",
        ),
    ],
)
@pytest.mark.usefixtures("mock_external_calls")
async def test_send_document_url_file_name(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    url: str,
    file_name: str | None,
    input_file_name: str,
    mime_type: str,
) -> None:
    """Test the file name sent to Telegram and the logs leave out URL secrets."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.telegram_bot")
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            return_value=AsyncMock(status_code=200, content=b"mock content"),
        ),
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.send_document",
            AsyncMock(
                return_value=Message(
                    message_id=12345,
                    date=dt_util.utcnow(),
                    chat=Chat(id=123456, type=ChatType.PRIVATE),
                )
            ),
        ) as mock_send_document,
    ):
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_DOCUMENT,
            {
                TelegramBotServiceArgument.URL: url,
                TelegramBotServiceArgument.VERIFY_SSL: True,
            },
            blocking=True,
        )

    document = mock_send_document.call_args.kwargs["document"]
    assert getattr(document, "name", None) == file_name
    input_file = InputFile(document)
    assert input_file.filename == input_file_name
    assert input_file.mimetype == mime_type
    assert "file downloaded: " in caplog.text
    assert "secret" not in caplog.text


URL_SERVICE_PARAMS = [
    pytest.param(TelegramBotService.SEND_PHOTO, {}, "send_photo", id="send_photo"),
    pytest.param(
        TelegramBotService.SEND_STICKER, {}, "send_sticker", id="send_sticker"
    ),
    pytest.param(
        TelegramBotService.SEND_ANIMATION, {}, "send_animation", id="send_animation"
    ),
    pytest.param(TelegramBotService.SEND_VIDEO, {}, "send_video", id="send_video"),
    pytest.param(TelegramBotService.SEND_VOICE, {}, "send_voice", id="send_voice"),
    pytest.param(
        TelegramBotService.SEND_DOCUMENT, {}, "send_document", id="send_document"
    ),
    pytest.param(
        TelegramBotService.EDIT_MESSAGE_MEDIA,
        {
            TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.PHOTO,
            TelegramBotServiceArgument.MESSAGE_ID: 12345,
            TelegramBotServiceArgument.CHAT_ID: 123456,
        },
        "edit_message_media",
        id="edit_message_media",
    ),
]
CERT_URL = "https://user:secret@self-signed.mock:8443/image.jpg?token=secret"
CERT_ORIGIN = "https://self-signed.mock:8443"
CERT_ISSUE_ID = f"deprecated_verify_ssl_default_{CERT_ORIGIN}"


def _cert_verify_error() -> httpx2.ConnectError:
    """Return a certificate failure with the exception chain that httpx2 raises."""
    ssl_err = ssl.SSLCertVerificationError(
        1,
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "self-signed certificate (_ssl.c:1081)",
    )
    core_err = httpcore2.ConnectError(str(ssl_err))
    core_err.__context__ = ssl_err
    err = httpx2.ConnectError(str(core_err))
    err.__cause__ = core_err
    return err


@pytest.mark.parametrize(("service", "service_data", "bot_method"), URL_SERVICE_PARAMS)
@pytest.mark.parametrize(
    ("verify_ssl_data", "expected_verify_ssl"),
    [
        pytest.param({}, True, id="verify_ssl_left_out"),
        pytest.param(
            {TelegramBotServiceArgument.VERIFY_SSL: True}, True, id="verify_ssl_true"
        ),
        pytest.param(
            {TelegramBotServiceArgument.VERIFY_SSL: False},
            False,
            id="verify_ssl_false",
        ),
    ],
)
@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    service: str,
    service_data: dict[str, Any],
    bot_method: str,
    verify_ssl_data: dict[str, Any],
    expected_verify_ssl: bool,
) -> None:
    """Test a URL download uses verify_ssl, and verifies when it is left out."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.get_async_client",
            wraps=get_async_client,
        ) as mock_client,
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            return_value=AsyncMock(status_code=200, content=b"mock content"),
        ) as mock_get,
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.edit_message_media",
            AsyncMock(return_value=True),
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {TelegramBotServiceArgument.URL: CERT_URL} | service_data | verify_ssl_data,
            blocking=True,
        )
        getattr(telegram_bot.Bot, bot_method).assert_called_once()

    assert [call.args[1] for call in mock_client.call_args_list] == [
        expected_verify_ssl
    ]
    mock_get.assert_called_once()
    assert not issue_registry.issues


@pytest.mark.parametrize(("service", "service_data", "bot_method"), URL_SERVICE_PARAMS)
@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl_left_out_cert_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
    service: str,
    service_data: dict[str, Any],
    bot_method: str,
) -> None:
    """Test a certificate failure retries without verification and creates an issue."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.get_async_client",
            wraps=get_async_client,
        ) as mock_client,
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            side_effect=[
                _cert_verify_error(),
                AsyncMock(status_code=200, content=b"mock content"),
                _cert_verify_error(),
                AsyncMock(status_code=200, content=b"mock content"),
            ],
        ) as mock_get,
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.edit_message_media",
            AsyncMock(return_value=True),
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {TelegramBotServiceArgument.URL: CERT_URL} | service_data,
            blocking=True,
        )
        assert (
            f"The SSL certificate of {CERT_ORIGIN} could not be verified" in caplog.text
        )
        caplog.clear()
        # The warning is logged only once per issue
        await hass.services.async_call(
            DOMAIN,
            service,
            {TelegramBotServiceArgument.URL: CERT_URL} | service_data,
            blocking=True,
        )
        assert getattr(telegram_bot.Bot, bot_method).call_count == 2

    assert "could not be verified" not in caplog.text
    assert [call.args[1] for call in mock_client.call_args_list] == [
        True,
        False,
        True,
        False,
    ]
    assert mock_get.call_count == 4
    assert len(issue_registry.issues) == 1
    issue = issue_registry.async_get_issue(DOMAIN, CERT_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_verify_ssl_default"
    assert issue.translation_placeholders == {"url": CERT_ORIGIN}
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert not issue.is_fixable
    assert not issue.is_persistent


@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl_left_out_cert_error_unverified_fails(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the error of the unverified download is raised after a certificate failure."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.get_async_client",
            wraps=get_async_client,
        ) as mock_client,
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            side_effect=[_cert_verify_error(), httpx2.ConnectError("Connection reset")],
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_PHOTO,
            {TelegramBotServiceArgument.URL: CERT_URL},
            blocking=True,
        )

    assert [call.args[1] for call in mock_client.call_args_list] == [True, False]
    assert err.value.translation_key == "failed_to_load_url"
    assert err.value.translation_placeholders == {
        "url": CERT_ORIGIN,
        "error": "Connection reset",
    }
    assert issue_registry.async_get_issue(DOMAIN, CERT_ISSUE_ID)


@pytest.mark.parametrize(
    ("verify_ssl_data", "get_kwargs", "translation_key"),
    [
        pytest.param(
            {},
            {"side_effect": httpx2.ConnectError("Connection refused")},
            "failed_to_load_url",
            id="left_out_connect_error",
        ),
        pytest.param(
            {},
            {"return_value": AsyncMock(status_code=404, content=b"")},
            "failed_to_load_url_status",
            id="left_out_status_code",
        ),
        pytest.param(
            {TelegramBotServiceArgument.VERIFY_SSL: True},
            {"side_effect": _cert_verify_error()},
            "failed_to_load_url",
            id="true_cert_error",
        ),
    ],
)
@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl_no_unverified_retry(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    verify_ssl_data: dict[str, Any],
    get_kwargs: dict[str, Any],
    translation_key: str,
) -> None:
    """Test other failures, or a set verify_ssl, do not retry without verification."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.get_async_client",
            wraps=get_async_client,
        ) as mock_client,
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            **get_kwargs,
        ),
        patch("homeassistant.components.telegram_bot.bot._RETRY_DELAY", 0),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_PHOTO,
            {TelegramBotServiceArgument.URL: CERT_URL} | verify_ssl_data,
            blocking=True,
        )

    assert [call.args[1] for call in mock_client.call_args_list] == [True]
    assert err.value.translation_key == translation_key
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl_left_out_caller_cert_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a certificate error the caller is handling is not taken as the cause."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.get_async_client",
            wraps=get_async_client,
        ) as mock_client,
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            return_value=AsyncMock(status_code=404, content=b""),
        ),
        patch("homeassistant.components.telegram_bot.bot._RETRY_DELAY", 0),
    ):
        try:
            raise _cert_verify_error()
        except httpx2.ConnectError:
            with pytest.raises(HomeAssistantError) as err:
                await hass.services.async_call(
                    DOMAIN,
                    TelegramBotService.SEND_PHOTO,
                    {TelegramBotServiceArgument.URL: CERT_URL},
                    blocking=True,
                )

    assert err.value.translation_key == "failed_to_load_url_status"
    assert [call.args[1] for call in mock_client.call_args_list] == [True]
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl_left_out_cert_error_restored_issue(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the warning is logged again for an issue restored inactive after a restart."""
    hass_storage[ir.STORAGE_KEY] = {
        "version": ir.STORAGE_VERSION_MAJOR,
        "minor_version": ir.STORAGE_VERSION_MINOR,
        "data": {
            "issues": [
                {
                    "config_entry_id": None,
                    "config_subentry_id": None,
                    "created": "2026-01-01T00:00:00+00:00",
                    "dismissed_version": None,
                    "domain": DOMAIN,
                    "is_persistent": False,
                    "issue_id": CERT_ISSUE_ID,
                }
            ]
        },
    }
    await issue_registry.async_load()
    issue = issue_registry.async_get_issue(DOMAIN, CERT_ISSUE_ID)
    assert issue is not None
    assert not issue.active

    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
        side_effect=[
            _cert_verify_error(),
            AsyncMock(status_code=200, content=b"mock content"),
        ],
    ):
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_PHOTO,
            {TelegramBotServiceArgument.URL: CERT_URL},
            blocking=True,
        )

    assert f"The SSL certificate of {CERT_ORIGIN} could not be verified" in caplog.text
    issue = issue_registry.async_get_issue(DOMAIN, CERT_ISSUE_ID)
    assert issue is not None
    assert issue.active


@pytest.fixture
async def self_signed_server(
    hass: HomeAssistant,
    aiohttp_server: Callable[[], TestServer],
    tmp_path: Path,
    socket_enabled: None,
) -> AsyncGenerator[str]:
    """Serve a file over loopback TLS with a self-signed certificate."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Telegram bot test")])
    now = dt_util.utcnow()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "server.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path = tmp_path / "server.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)

    async def handle(request: web.Request) -> web.Response:
        return web.Response(body=b"mock content")

    app = web.Application()
    app.router.add_get("/photo.jpg", handle)
    server = await aiohttp_server(app, ssl=server_context)

    loop = asyncio.get_running_loop()
    original_handler = loop.get_exception_handler()

    def exception_handler(
        loop: asyncio.AbstractEventLoop, context: dict[str, Any]
    ) -> None:
        # A client rejecting the certificate can reset the server's TLS handshake
        if context.get(
            "message"
        ) == "Error on transport creation for incoming connection" and isinstance(
            context.get("exception"), (ConnectionResetError, ssl.SSLError)
        ):
            return
        assert original_handler is not None
        original_handler(loop, context)

    loop.set_exception_handler(exception_handler)
    try:
        yield f"https://127.0.0.1:{server.port}/photo.jpg"
    finally:
        await hass.async_block_till_done()
        loop.set_exception_handler(original_handler)


@pytest.mark.usefixtures("mock_external_calls")
async def test_url_verify_ssl_left_out_self_signed_server(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    self_signed_server: str,
) -> None:
    """Test the unverified retry with the exception chain of a real TLS connection."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_PHOTO,
            {
                TelegramBotServiceArgument.URL: self_signed_server,
                TelegramBotServiceArgument.VERIFY_SSL: True,
            },
            blocking=True,
        )
    assert err.value.translation_key == "failed_to_load_url"
    assert not issue_registry.issues

    await hass.services.async_call(
        DOMAIN,
        TelegramBotService.SEND_PHOTO,
        {TelegramBotServiceArgument.URL: self_signed_server},
        blocking=True,
    )

    telegram_bot.Bot.send_photo.assert_called_once()
    origin = self_signed_server.removesuffix("/photo.jpg")
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_verify_ssl_default_{origin}"
    )
    assert issue is not None
    assert issue.translation_placeholders == {"url": origin}


@pytest.mark.usefixtures("mock_external_calls")
async def test_send_media_group_cert_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test send_media_group verifies by default without an unverified retry."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.get_async_client",
            wraps=get_async_client,
        ) as mock_client,
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get",
            side_effect=_cert_verify_error(),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MEDIA_GROUP,
            {
                TelegramBotServiceArgument.MEDIA: [
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.PHOTO,
                        TelegramBotServiceArgument.URL: CERT_URL,
                    },
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.PHOTO,
                        TelegramBotServiceArgument.URL: CERT_URL,
                    },
                ],
            },
            blocking=True,
        )

    assert [call.args[1] for call in mock_client.call_args_list] == [True]
    assert err.value.translation_key == "failed_to_load_url"
    assert not issue_registry.issues


async def test_set_message_reaction(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test set message reaction."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.set_message_reaction",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            "set_message_reaction",
            {
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.MESSAGE_ID: 54321,
                "reaction": "👍",
                "is_big": True,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once_with(
        123456,
        54321,
        reaction="👍",
        is_big=True,
    )


@pytest.mark.parametrize(
    "target_data",
    [
        pytest.param({TelegramBotServiceArgument.CHAT_ID: 123456}, id="chat_id_scalar"),
        pytest.param(
            {TelegramBotServiceArgument.CHAT_ID: ["123456"]}, id="chat_id_list"
        ),
        pytest.param(
            {CommonServiceArgument.ENTITY_ID: "notify.mock_chat_1"}, id="entity_id"
        ),
    ],
)
async def test_remove_message_reaction(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    target_data: dict[str, Any],
) -> None:
    """Test removing a message reaction."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.set_message_reaction",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.REMOVE_MESSAGE_REACTION,
            {
                **target_data,
                TelegramBotServiceArgument.MESSAGE_ID: 54321,
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once_with(
        123456,
        54321,
        reaction=[],
    )


async def test_send_message_draft(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test send message draft."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.Bot.send_message_draft",
        AsyncMock(return_value=True),
    ) as mock:
        await hass.services.async_call(
            DOMAIN,
            "send_message_draft",
            {
                TelegramBotServiceArgument.CHAT_ID: 123456,
                TelegramBotServiceArgument.MESSAGE: "_Thinking..._",
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.MARKDOWN_V2,
                "draft_id": "3456",
            },
            blocking=True,
        )

    await hass.async_block_till_done()
    mock.assert_called_once_with(
        chat_id=123456,
        draft_id=3456,
        text="_Thinking..._",
        message_thread_id=123,
        parse_mode=TelegramBotParseMode.MARKDOWN_V2,
    )


@pytest.mark.parametrize(
    ("service", "input"),
    [
        (
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.MESSAGE: "test_message",
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
            },
        ),
        (
            TelegramBotService.SEND_PHOTO,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.FILE: "/media/dummy",
            },
        ),
        (
            TelegramBotService.SEND_VIDEO,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.FILE: "/media/dummy",
            },
        ),
        (
            TelegramBotService.SEND_ANIMATION,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.FILE: "/media/dummy",
            },
        ),
        (
            TelegramBotService.SEND_DOCUMENT,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.FILE: "/media/dummy",
            },
        ),
        (
            TelegramBotService.SEND_VOICE,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.FILE: "/media/dummy",
            },
        ),
        (
            TelegramBotService.SEND_STICKER,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.STICKER_ID: "1",
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
            },
        ),
        (
            TelegramBotService.SEND_POLL,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.QUESTION: "Question",
                TelegramBotServiceArgument.OPTIONS: ["Yes", "No"],
            },
        ),
        (
            TelegramBotService.SEND_LOCATION,
            {
                TelegramBotServiceArgument.CHAT_ID: 654321,
                TelegramBotServiceArgument.MESSAGE_THREAD_ID: "123",
                TelegramBotServiceArgument.LONGITUDE: "1.123",
                TelegramBotServiceArgument.LATITUDE: "1.123",
            },
        ),
    ],
)
async def test_send_message_multi_target(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    service: str,
    input: dict[str, Any],
) -> None:
    """Test send message for entries with multiple chat_ids."""

    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    # we have 2 whitelisted chat ids in the config subentries: 123456 and 654321
    # 123456 is the default target since it is the first in the list
    # This test checks that the message is sent to the right target

    hass.config.allowlist_external_dirs.add("/media/")
    with patch(
        "homeassistant.components.telegram_bot.bot._read_file_as_bytesio",
        _read_file_as_bytesio_mock,
    ):
        response = await hass.services.async_call(
            DOMAIN,
            service,
            input,
            blocking=True,
            return_response=True,
        )

    await hass.async_block_till_done()
    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 654321,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_2",
            }
        ]
    }


async def test_notify_entity_send_message(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test send message using notify entity as target."""

    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        DOMAIN,
        TelegramBotService.SEND_MESSAGE,
        {
            CommonServiceArgument.ENTITY_ID: "notify.mock_chat_2",
            TelegramBotServiceArgument.MESSAGE: "test_message",
        },
        blocking=True,
        return_response=True,
    )

    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 654321,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_2",
            }
        ]
    }


@pytest.mark.parametrize(
    ("service_input", "expected_thread_id"),
    [
        pytest.param({}, 987, id="thread from notify entity subentry"),
        pytest.param(
            {TelegramBotServiceArgument.MESSAGE_THREAD_ID: 555},
            555,
            id="explicit thread id wins",
        ),
    ],
)
async def test_send_message_to_notify_entity_with_message_thread(
    hass: HomeAssistant,
    webhook_bot_with_message_thread: None,
    service_input: dict[str, Any],
    expected_thread_id: int,
) -> None:
    """Test send message to a thread notify entity applies its thread id."""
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
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                CommonServiceArgument.ENTITY_ID: "notify.mock_chat_987",
                TelegramBotServiceArgument.MESSAGE: "test_message",
                **service_input,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

        mock_send_message.assert_called_once_with(
            12345678,
            "test_message",
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=None,
            disable_notification=False,
            reply_to_message_id=None,
            reply_markup=None,
            message_thread_id=expected_thread_id,
        )


@pytest.mark.parametrize(
    (
        "broadcast_bot_with_message_threads",
        "service_input",
        "expected_entity_id",
        "expected_thread_id",
    ),
    [
        pytest.param(
            (987, None, 555),
            {},
            "notify.mock_chat",
            None,
            id="no thread requested takes the chat subentry",
        ),
        pytest.param(
            (987, None, 555),
            {TelegramBotServiceArgument.MESSAGE_THREAD_ID: 555},
            "notify.mock_chat_555",
            555,
            id="thread takes the matching thread subentry",
        ),
        pytest.param(
            (987, None, 555),
            {TelegramBotServiceArgument.MESSAGE_THREAD_ID: 42},
            "notify.mock_chat",
            42,
            id="unknown thread takes the chat subentry",
        ),
        pytest.param(
            (987, 555),
            {},
            "notify.mock_chat_987",
            None,
            id="no thread requested sends to the General topic",
        ),
        pytest.param(
            (987, 555),
            {TelegramBotServiceArgument.MESSAGE_THREAD_ID: 555},
            "notify.mock_chat_555",
            555,
            id="thread takes the matching thread-only subentry",
        ),
        pytest.param(
            (987, 555),
            {TelegramBotServiceArgument.MESSAGE_THREAD_ID: 42},
            "notify.mock_chat_987",
            42,
            id="unknown thread takes the first thread subentry",
        ),
    ],
    indirect=["broadcast_bot_with_message_threads"],
)
async def test_send_message_to_chat_with_message_threads(
    hass: HomeAssistant,
    broadcast_bot_with_message_threads: None,
    service_input: dict[str, Any],
    expected_entity_id: str,
    expected_thread_id: int | None,
) -> None:
    """Test send message to a chat with message thread subentries."""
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
        response = await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                TelegramBotServiceArgument.CHAT_ID: 12345678,
                TelegramBotServiceArgument.MESSAGE: "test_message",
                **service_input,
            },
            blocking=True,
            return_response=True,
        )

    mock_send_message.assert_called_once_with(
        12345678,
        "test_message",
        parse_mode=ParseMode.MARKDOWN,
        disable_web_page_preview=None,
        disable_notification=False,
        reply_to_message_id=None,
        reply_markup=None,
        message_thread_id=expected_thread_id,
    )
    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 12345678,
                TelegramBotServiceResponse.MESSAGE_ID: 12345,
                TelegramBotServiceResponse.ENTITY_ID: expected_entity_id,
            }
        ]
    }


async def test_notify_entity_not_found(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test send message using notify entity as target."""

    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                CommonServiceArgument.ENTITY_ID: "notify.non_existent_entity",
                TelegramBotServiceArgument.MESSAGE: "test_message",
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "invalid_notify_entity"
    assert err.value.translation_placeholders == {
        ATTR_ENTITY_ID: "notify.non_existent_entity"
    }


async def test_notify_entity_other_integration(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test send message to a notify entity of another integration."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "notify",
        "other",
        "unique_id",
        config_entry=other_entry,
        suggested_object_id="other",
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MESSAGE,
            {
                CommonServiceArgument.ENTITY_ID: "notify.other",
                TelegramBotServiceArgument.MESSAGE: "test_message",
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "invalid_notify_entity"
    assert err.value.translation_placeholders == {ATTR_ENTITY_ID: "notify.other"}


@pytest.mark.parametrize(
    (
        "telegram_file_name",
        "schema_request",
        "expected_download_path",
    ),
    [
        pytest.param(
            "file_name1.jpg",
            {TelegramBotServiceArgument.FILE_ID: "some-file-id-1"},
            lambda hass: f"{hass.config.path(DOMAIN)}/file_name1.jpg",
            id="no_custom_name",
        ),
        pytest.param(
            "file_name2.jpg",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id-2",
                TelegramBotServiceArgument.FILE_NAME: "custom_name2.jpg",
            },
            lambda hass: f"{hass.config.path(DOMAIN)}/custom_name2.jpg",
            id="custom_name",
        ),
    ],
)
async def test_download_file_no_custom_dir(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    telegram_file_name: str,
    schema_request: dict[str, Any],
    expected_download_path: Any,
) -> None:
    """Test download file."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    download_dir = hass.config.path(DOMAIN)
    expected_path = expected_download_path(hass)
    # verify dir exists, if not create it
    await hass.async_add_executor_job(os.makedirs, download_dir, 0o777, True)

    file_id = schema_request[TelegramBotServiceArgument.FILE_ID]
    telegram_file = File(
        file_id=file_id,
        file_unique_id="file_unique_id",
        file_path=f"file/path/{telegram_file_name}",
    )
    file_content = f"This is the file content of {telegram_file_name}".encode()
    (
        get_file_mock,
        download_as_bytearray_mock,
        write_called,
        response,
    ) = await _run_download_file_service_with_mocks(
        hass,
        schema_request,
        telegram_file,
        file_content,
    )

    _assert_download_file_mocks_calls(
        file_content,
        expected_path,
        file_id,
        get_file_mock,
        download_as_bytearray_mock,
        write_called,
    )
    _assert_download_file_response(response, expected_path)


@pytest.mark.parametrize(
    (
        "telegram_file_name",
        "schema_request",
        "expected_download_path",
    ),
    [
        pytest.param(
            "file_name3.jpg",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id-3",
            },
            lambda path: f"{path}/file_name3.jpg",
            id="no_custom_name_custom_dir",
        ),
        pytest.param(
            "file_name4.jpg",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id-4",
                TelegramBotServiceArgument.FILE_NAME: "custom_name4.jpg",
            },
            lambda path: f"{path}/custom_name4.jpg",
            id="custom_name_custom_dir",
        ),
    ],
)
@pytest.mark.usefixtures("allowlist_tmp_path")
async def test_download_file_custom_dir(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    telegram_file_name: str,
    schema_request: dict[str, Any],
    expected_download_path: Any,
) -> None:
    """Test download file."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    schema_request[TelegramBotServiceArgument.DIRECTORY_PATH] = tmp_path.as_posix()
    expected_path = expected_download_path(tmp_path.as_posix())

    file_id = schema_request[TelegramBotServiceArgument.FILE_ID]
    telegram_file = File(
        file_id=file_id,
        file_unique_id="file_unique_id",
        file_path=f"file/path/{telegram_file_name}",
    )
    file_content = f"This is the file content of {telegram_file_name}".encode()
    (
        get_file_mock,
        download_as_bytearray_mock,
        write_called,
        response,
    ) = await _run_download_file_service_with_mocks(
        hass,
        schema_request,
        telegram_file,
        file_content,
    )

    _assert_download_file_mocks_calls(
        file_content,
        expected_path,
        file_id,
        get_file_mock,
        download_as_bytearray_mock,
        write_called,
    )
    _assert_download_file_response(response, expected_path)


@pytest.mark.usefixtures("allowlist_tmp_path")
async def test_download_file_directory_created_successfully(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test on non exists temporary directory."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    download_path = os.path.join(tmp_path.as_posix(), "download_dir")

    schema_request = {
        TelegramBotServiceArgument.FILE_ID: "file-id-for-new-dir",
        TelegramBotServiceArgument.DIRECTORY_PATH: download_path,
        TelegramBotServiceArgument.FILE_NAME: "dont_care.jpg",
    }

    expected_path = os.path.join(
        download_path, schema_request[TelegramBotServiceArgument.FILE_NAME]
    )

    telegram_file = File(
        file_id=schema_request[TelegramBotServiceArgument.FILE_ID],
        file_unique_id="file_unique_id",
        file_path=f"file/path/{schema_request[TelegramBotServiceArgument.FILE_NAME]}",
    )
    file_content = "file content for new dir"
    (
        get_file_mock,
        download_as_bytearray_mock,
        write_called,
        response,
    ) = await _run_download_file_service_with_mocks(
        hass, schema_request, telegram_file, file_content
    )

    _assert_download_file_mocks_calls(
        file_content,
        expected_path,
        schema_request[TelegramBotServiceArgument.FILE_ID],
        get_file_mock,
        download_as_bytearray_mock,
        write_called,
    )
    _assert_download_file_response(response, expected_path)


@pytest.mark.usefixtures("allowlist_tmp_path")
async def test_download_file_when_bot_failed_to_get_file(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test download file when bot failed to get file."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    schema_request = {
        TelegramBotServiceArgument.FILE_ID: "some-file-id",
        TelegramBotServiceArgument.DIRECTORY_PATH: tmp_path.as_posix(),
        TelegramBotServiceArgument.FILE_NAME: "custom_name.jpg",
    }

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
            AsyncMock(side_effect=TelegramError("failed to get file")),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            schema_request,
            blocking=True,
        )
    await hass.async_block_till_done()

    assert err.typename == "HomeAssistantError"
    assert err.value.translation_key == "action_failed"
    assert "failed to get file" in str(err.value)


@pytest.mark.usefixtures("allowlist_tmp_path")
async def test_download_file_when_empty_file_path(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test download file when bot failed to get file."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    schema_request = {
        TelegramBotServiceArgument.FILE_ID: "some-file-id",
        TelegramBotServiceArgument.DIRECTORY_PATH: tmp_path.as_posix(),
        TelegramBotServiceArgument.FILE_NAME: "custom_name.jpg",
    }
    telegram_file = File(
        file_id=schema_request[TelegramBotServiceArgument.FILE_ID],
        file_unique_id="file_unique_id",
    )

    with pytest.raises(HomeAssistantError) as err:
        await _run_download_file_service_with_mocks(
            hass, schema_request, telegram_file, "file_content"
        )
    await hass.async_block_till_done()
    assert err.value.translation_key == "no_file_path"


@pytest.mark.parametrize(
    "exception_class",
    [
        RuntimeError,
        OSError,
        TelegramError,
    ],
)
@pytest.mark.usefixtures("allowlist_tmp_path")
async def test_download_file_when_error_when_downloading(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    exception_class: type[Exception],
) -> None:
    """Test download file when bot failed to get file."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    schema_request = {
        TelegramBotServiceArgument.FILE_ID: "some-file-id",
        TelegramBotServiceArgument.DIRECTORY_PATH: tmp_path.as_posix(),
        TelegramBotServiceArgument.FILE_NAME: "custom_name.jpg",
    }

    telegram_file = File(
        file_id=schema_request[TelegramBotServiceArgument.FILE_ID],
        file_unique_id="file_unique_id",
        file_path=f"file/path/{schema_request[TelegramBotServiceArgument.FILE_NAME]}",
    )

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
            AsyncMock(return_value=telegram_file),
        ),
        patch(
            "telegram.File.download_as_bytearray",
            AsyncMock(side_effect=exception_class("failed to download file")),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            schema_request,
            blocking=True,
            return_response=True,
        )
    await hass.async_block_till_done()
    assert err.value.translation_placeholders is not None
    assert "error" in err.value.translation_placeholders
    assert err.value.translation_placeholders["error"] == "failed to download file"


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(
            errno.EACCES, "os_write_permission_denied", id="permission_denied"
        ),
        pytest.param(errno.ENOSPC, "os_write_no_space", id="no_space"),
        pytest.param(errno.EROFS, "os_write_read_only", id="read_only"),
        pytest.param(errno.ENOENT, "os_write_dir_not_found", id="dir_not_found"),
        pytest.param(errno.EIO, "os_write_error", id="other"),
    ],
)
@pytest.mark.usefixtures("mock_external_calls")
async def test_download_file_write_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    allowlist_tmp_path: Path,
    error: int,
    translation_key: str,
) -> None:
    """Test download file when the file can't be written."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    directory_path = (allowlist_tmp_path / "downloads").as_posix()
    telegram_file = File(
        file_id="some-file-id",
        file_unique_id="file_unique_id",
        file_path="file/path/custom_name.jpg",
    )

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
            AsyncMock(return_value=telegram_file),
        ),
        patch(
            "telegram.File.download_as_bytearray",
            AsyncMock(return_value=bytearray(b"file_content")),
        ) as download_mock,
        patch("pathlib.Path.write_bytes", side_effect=OSError(error, "Error")),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id",
                TelegramBotServiceArgument.DIRECTORY_PATH: directory_path,
                TelegramBotServiceArgument.FILE_NAME: "custom_name.jpg",
            },
            blocking=True,
            return_response=True,
        )

    download_mock.assert_awaited_once()
    assert err.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == {
        "path": f"{directory_path}/custom_name.jpg"
    }


@pytest.mark.usefixtures("mock_external_calls")
async def test_download_file_create_directory_error(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    allowlist_tmp_path: Path,
) -> None:
    """Test download file when the download directory can't be created."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    directory_path = (allowlist_tmp_path / "downloads").as_posix()
    telegram_file = File(
        file_id="some-file-id",
        file_unique_id="file_unique_id",
        file_path="file/path/custom_name.jpg",
    )

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
            AsyncMock(return_value=telegram_file),
        ),
        patch("telegram.File.download_as_bytearray") as download_mock,
        patch(
            "homeassistant.components.telegram_bot.bot.os.makedirs",
            side_effect=OSError(errno.EACCES, "Error"),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id",
                TelegramBotServiceArgument.DIRECTORY_PATH: directory_path,
                TelegramBotServiceArgument.FILE_NAME: "custom_name.jpg",
            },
            blocking=True,
            return_response=True,
        )

    download_mock.assert_not_called()
    assert err.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert err.value.translation_key == "os_write_permission_denied"
    assert err.value.translation_placeholders == {"path": directory_path}


@pytest.mark.parametrize(
    "directory_path",
    [
        "../etc",
        "/config/..",
        "~/secrets",
        "/home/~evil",
    ],
)
async def test_download_file_rejects_invalid_directory_path(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    directory_path: str,
) -> None:
    """Test download_file rejects directory_path containing `..` or `~`."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
        ) as get_file_mock,
        patch("pathlib.Path.write_bytes") as write_bytes_mock,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id",
                TelegramBotServiceArgument.DIRECTORY_PATH: directory_path,
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "invalid_directory_path"
    assert err.value.translation_placeholders == {"directory_path": directory_path}
    get_file_mock.assert_not_called()
    write_bytes_mock.assert_not_called()


@pytest.mark.parametrize(
    "file_name",
    [
        "../etc/passwd",
        "../../etc/cron.d/pwn",
        "~/malicious",
        "/root/.ssh/authorized_keys",
        "subdir/inside.txt",
        "windows\\style.txt",
    ],
)
@pytest.mark.usefixtures("allowlist_tmp_path")
async def test_download_file_rejects_invalid_file_name(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    file_name: str,
) -> None:
    """Test download_file rejects file_name containing path separators or traversal."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
        ) as get_file_mock,
        patch("pathlib.Path.write_bytes") as write_bytes_mock,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id",
                TelegramBotServiceArgument.DIRECTORY_PATH: tmp_path.as_posix(),
                TelegramBotServiceArgument.FILE_NAME: file_name,
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "invalid_file_name"
    assert err.value.translation_placeholders == {"file_name": file_name}
    get_file_mock.assert_not_called()
    write_bytes_mock.assert_not_called()


async def test_send_media_group(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the send_media_group service with multiple media types."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.telegram_bot")
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get"
    ) as mock_get:
        mock_get.return_value = AsyncMock(status_code=200, content=b"mock content")

        response = await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MEDIA_GROUP,
            {
                TelegramBotServiceArgument.MEDIA: [
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.PHOTO,
                        TelegramBotServiceArgument.URL: "https://user:secret@mock/secret-id/photo.jpg?token=secret",
                        TelegramBotServiceArgument.CAPTION: "mock photo",
                    },
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.VIDEO,
                        TelegramBotServiceArgument.URL: "https://mock/video.mp4",
                        TelegramBotServiceArgument.CAPTION: "mock video",
                    },
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.AUDIO,
                        TelegramBotServiceArgument.URL: "https://mock/audio.mp3",
                        TelegramBotServiceArgument.CAPTION: "mock url",
                    },
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.DOCUMENT,
                        TelegramBotServiceArgument.URL: "https://mock/doc.pdf",
                        TelegramBotServiceArgument.CAPTION: "mock document",
                    },
                ],
            },
            blocking=True,
            return_response=True,
        )

    assert response == {
        TelegramBotServiceResponse.CHATS: [
            {
                TelegramBotServiceResponse.CHAT_ID: 123456,
                TelegramBotServiceResponse.ENTITY_ID: "notify.mock_chat_1",
                TelegramBotServiceResponse.MESSAGE_ID: [12345, 12346, 12347, 12348],
            }
        ]
    }
    assert "downloaded: https://mock" in [
        record.getMessage() for record in caplog.records
    ]
    assert "secret" not in caplog.text


async def test_send_media_group_caption_parse_mode(
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test the parse mode applies to the captions of the media items."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.httpx2.AsyncClient.get"
        ) as mock_get,
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.send_media_group",
            AsyncMock(
                return_value=[
                    Message(
                        message_id=12345,
                        date=dt_util.utcnow(),
                        chat=Chat(id=123456, type=ChatType.PRIVATE),
                    )
                ]
            ),
        ) as mock_send_media_group,
    ):
        mock_get.return_value = AsyncMock(status_code=200, content=b"mock content")

        await hass.services.async_call(
            DOMAIN,
            TelegramBotService.SEND_MEDIA_GROUP,
            {
                TelegramBotServiceArgument.PARSE_MODE: TelegramBotParseMode.MARKDOWN,
                TelegramBotServiceArgument.MEDIA: [
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.PHOTO,
                        TelegramBotServiceArgument.URL: "https://mock/photo.jpg",
                        TelegramBotServiceArgument.CAPTION: "*bold*",
                    },
                    {
                        TelegramBotServiceArgument.MEDIA_TYPE: InputMediaType.PHOTO,
                        TelegramBotServiceArgument.URL: "https://mock/photo2.jpg?token=secret",
                    },
                ],
            },
            blocking=True,
            return_response=True,
        )

    media = mock_send_media_group.call_args.kwargs["media"]
    assert media[0].caption == "*bold*"
    assert media[0].parse_mode == TelegramBotParseMode.MARKDOWN
    assert [item.media.filename for item in media] == ["photo.jpg", "photo2.jpg"]


@pytest.mark.parametrize(
    "subdirectory",
    ["outside", "nested/deeper"],
)
async def test_download_file_rejects_directory_outside_allowlist(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
    subdirectory: str,
) -> None:
    """Test download_file rejects an absolute path outside the allowlist."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    # tmp_path is deliberately not allowlisted here.
    directory = tmp_path / subdirectory
    target = directory / "payload.jpg"

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
        ) as get_file_mock,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id",
                TelegramBotServiceArgument.DIRECTORY_PATH: directory.as_posix(),
                TelegramBotServiceArgument.FILE_NAME: "payload.jpg",
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "allowlist_external_dirs_error"
    get_file_mock.assert_not_called()
    # Nothing reached the disk and no directory was created on the way.
    assert not target.exists()
    assert not directory.exists()


async def test_download_file_rejects_symlink_out_of_allowlist(
    tmp_path: Path,
    hass: HomeAssistant,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Test download_file rejects a symlink leaving the allowlist."""
    mock_broadcast_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_broadcast_config_entry.entry_id)
    await hass.async_block_till_done()

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    hass.config.allowlist_external_dirs = {allowed.resolve().as_posix()}

    # A path that passes a plain string check but resolves out of the allowlist.
    escape = allowed / "escape"
    escape.symlink_to(outside, target_is_directory=True)
    target = outside / "payload.jpg"

    with (
        patch(
            "homeassistant.components.telegram_bot.bot.Bot.get_file",
        ) as get_file_mock,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "download_file",
            {
                TelegramBotServiceArgument.FILE_ID: "some-file-id",
                TelegramBotServiceArgument.DIRECTORY_PATH: escape.as_posix(),
                TelegramBotServiceArgument.FILE_NAME: "payload.jpg",
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "allowlist_external_dirs_error"
    get_file_mock.assert_not_called()
    assert not target.exists()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (OSError(errno.ENOENT, "No such file"), "os_read_not_found"),
        (OSError(errno.EACCES, "Permission denied"), "os_read_permission_denied"),
        (OSError(errno.EPERM, "Operation not permitted"), "os_read_permission_denied"),
        (OSError(errno.EISDIR, "Is a directory"), "os_read_is_directory"),
        (OSError(errno.EIO, "Input/output error"), "os_read_error"),
    ],
)
def test_read_file_errors(error: OSError, translation_key: str) -> None:
    """Test reading a file maps OS errors to translated messages."""
    with (
        patch("builtins.open", side_effect=error),
        pytest.raises(HomeAssistantError) as err,
    ):
        _read_file_as_bytesio("/some/file.jpg")

    assert err.value.translation_domain == "homeassistant"
    assert err.value.translation_key == translation_key
    assert err.value.translation_placeholders == {"path": "/some/file.jpg"}
