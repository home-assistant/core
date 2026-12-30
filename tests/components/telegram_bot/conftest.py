"""Tests for the telegram_bot integration."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from telegram import (
    AcceptedGiftTypes,
    Bot,
    Chat,
    ChatFullInfo,
    Message,
    Update,
    User,
    WebhookInfo,
)
from telegram.constants import ChatType

from homeassistant.components.telegram_bot.bot import GuardedBot
from homeassistant.components.telegram_bot.const import (
    ATTR_PARSER,
    CONF_API_ENDPOINT,
    CONF_CHAT_ID,
    CONF_MESSAGE_THREAD_ID,
    CONF_TRUSTED_NETWORKS,
    DEFAULT_API_ENDPOINT,
    DOMAIN,
    PLATFORM_BROADCAST,
    PLATFORM_POLLING,
    PLATFORM_WEBHOOKS,
    SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
    TelegramBotParseMode,
)
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_API_KEY, CONF_PLATFORM, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


@pytest.fixture
def mock_polling_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        unique_id="mock api key",
        domain=DOMAIN,
        data={
            CONF_PLATFORM: PLATFORM_POLLING,
            CONF_API_KEY: "mock api key",
            CONF_API_ENDPOINT: DEFAULT_API_ENDPOINT,
        },
        options={ATTR_PARSER: TelegramBotParseMode.MARKDOWN},
        subentries_data=[
            ConfigSubentryData(
                unique_id="1234567890",
                data={CONF_CHAT_ID: 12345678},
                subentry_type=SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
                title="mock chat 1",
            ),
            ConfigSubentryData(
                unique_id="1234567890",
                data={CONF_CHAT_ID: -123456789},
                subentry_type=SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
                title="mock chat 2",
            ),
        ],
        minor_version=4,
    )


@pytest.fixture
def mock_register_webhook() -> Generator[None]:
    """Mock calls made by telegram_bot when (de)registering webhook."""
    with (
        patch(
            "homeassistant.components.telegram_bot.webhooks.Bot.delete_webhook",
            AsyncMock(),
        ),
        patch(
            "homeassistant.components.telegram_bot.webhooks.Bot.get_webhook_info",
            AsyncMock(
                return_value=WebhookInfo(
                    url="mock url",
                    last_error_date=dt_util.utcnow(),
                    has_custom_certificate=False,
                    pending_update_count=0,
                )
            ),
        ),
        patch(
            "homeassistant.components.telegram_bot.webhooks.Bot.set_webhook",
            return_value=True,
        ),
    ):
        yield


@pytest.fixture
def mock_external_calls() -> Generator[None]:
    """Mock calls that make calls to the live Telegram API."""
    test_chat = ChatFullInfo(
        id=123456,
        title="mock title",
        first_name="mock first_name",
        type="PRIVATE",
        max_reaction_count=100,
        accent_color_id=0,
        accepted_gift_types=AcceptedGiftTypes(True, True, True, True, True),
    )
    test_user = User(123456, "Testbot", True, "mock last name", "mock_bot")
    message = Message(
        message_id=12345,
        date=dt_util.utcnow(),
        chat=Chat(id=123456, type=ChatType.PRIVATE),
    )

    class BotMock(GuardedBot):
        """Mock bot class."""

        __slots__ = ()

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            """Initialize BotMock instance."""
            super().__init__(*args, **kwargs)
            self._bot_user = test_user

    def mock_send_media_group(*args: Any, **kwargs: Any) -> list[Message]:
        chat_id: int = args[0]
        return [
            Message(
                message_id=12345 + idx,
                date=dt_util.utcnow(),
                chat=Chat(id=chat_id, type=ChatType.PRIVATE),
            )
            for idx, _ in enumerate(kwargs["media"])
        ]

    with (
        # Tests patch methods on bot.Bot, so it must be the mock class too.
        patch("homeassistant.components.telegram_bot.bot.Bot", BotMock),
        patch("homeassistant.components.telegram_bot.bot.GuardedBot", BotMock),
        patch.object(BotMock, "get_chat", return_value=test_chat),
        patch.object(BotMock, "get_me", return_value=test_user),
        patch.object(BotMock, "bot", test_user),
        patch.object(BotMock, "send_message", return_value=message),
        patch.object(BotMock, "send_message_draft", return_value=True),
        patch.object(BotMock, "send_photo", return_value=message),
        patch.object(BotMock, "send_media_group", side_effect=mock_send_media_group),
        patch.object(BotMock, "send_sticker", return_value=message),
        patch.object(BotMock, "send_video", return_value=message),
        patch.object(BotMock, "send_document", return_value=message),
        patch.object(BotMock, "send_voice", return_value=message),
        patch.object(BotMock, "send_animation", return_value=message),
        patch.object(BotMock, "send_location", return_value=message),
        patch.object(BotMock, "send_poll", return_value=message),
        # Patched on Bot, so that the GuardedBot override stays in use.
        patch.object(
            Bot,
            "get_updates",
            return_value=(
                Update(
                    1,
                    Message(
                        1,
                        dt_util.utcnow(),
                        Chat(
                            id=123456,
                            type=ChatType.PRIVATE,
                            first_name="mock first_name",
                        ),
                    ),
                ),
            ),
        ),
        patch.object(BotMock, "log_out", return_value=True),
        patch("telegram.ext.Updater._bootstrap"),
    ):
        yield


@pytest.fixture
def mock_generate_secret_token() -> Generator[str]:
    """Mock secret token generated for webhook."""
    mock_secret_token = "DEADBEEF12345678DEADBEEF87654321"
    with patch(
        "homeassistant.components.telegram_bot.webhooks.secrets.choice",
        side_effect=mock_secret_token,
    ):
        yield mock_secret_token


@pytest.fixture
def incorrect_secret_token():
    """Mock incorrect secret token."""
    return "AAAABBBBCCCCDDDDEEEEFFFF00009999"


@pytest.fixture
def update_message_command():
    """Fixture for mocking an incoming update of type message/command."""
    return {
        "update_id": 1,
        "message": {
            "message_id": 1,
            "from": {
                "id": 12345678,
                "is_bot": False,
                "first_name": "Firstname",
                "username": "some_username",
                "language_code": "en",
            },
            "chat": {
                "id": -123456789,
                "title": "SomeChat",
                "type": "group",
                "all_members_are_administrators": True,
            },
            "date": 1644518189,
            "text": "/command",
            "entities": [
                {
                    "type": "bot_command",
                    "offset": 0,
                    "length": 7,
                }
            ],
        },
    }


@pytest.fixture
def update_message_text():
    """Fixture for mocking an incoming update of type message/text."""
    return {
        "update_id": 1,
        "message": {
            "message_id": 1,
            "date": 1441645532,
            "from": {
                "id": 12345678,
                "is_bot": False,
                "last_name": "Test Lastname",
                "first_name": "Test Firstname",
                "username": "Testusername",
            },
            "chat": {
                "last_name": "Test Lastname",
                "id": 1111111,
                "type": "private",
                "first_name": "Test Firstname",
                "username": "Testusername",
            },
            "text": "HELLO",
        },
    }


@pytest.fixture
def unauthorized_update_message_text(update_message_text):
    """Fixture for mocking an incoming unauthorized message/text."""
    update_message_text["message"]["from"]["id"] = 1234
    update_message_text["message"]["chat"]["id"] = 1234
    return update_message_text


@pytest.fixture
def update_callback_query():
    """Fixture for mocking an incoming update of type callback_query."""
    return {
        "update_id": 1,
        "callback_query": {
            "id": "4382bfdwdsb323b2d9",
            "from": {
                "id": 12345678,
                "type": "private",
                "is_bot": False,
                "last_name": "Test Lastname",
                "first_name": "Test Firstname",
                "username": "Testusername",
            },
            "chat_instance": "aaa111",
            "data": "Data from button callback",
            "inline_message_id": "1234csdbsk4839",
        },
    }


@pytest.fixture
def update_callback_inline_keyboard():
    """Fixture for mocking a callback_query from inline keyboard."""
    return {
        "update_id": 1,
        "callback_query": {
            "id": "4382bfdwdsb323b2d9",
            "from": {
                "id": 12345678,
                "type": "private",
                "is_bot": False,
                "last_name": "Test Lastname",
                "first_name": "Test Firstname",
                "username": "Testusername",
            },
            "message": {
                "message_id": 101,
                "chat": {"id": 987654321, "type": "private"},
                "date": 1708181000,
                "text": "command",
            },
            "chat_instance": "aaa111",
            "data": "/command arg1 arg2",
        },
    }


@pytest.fixture
def mock_broadcast_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        unique_id="mock api key",
        domain=DOMAIN,
        data={
            CONF_PLATFORM: PLATFORM_BROADCAST,
            CONF_API_ENDPOINT: DEFAULT_API_ENDPOINT,
            CONF_API_KEY: "mock api key",
        },
        options={ATTR_PARSER: TelegramBotParseMode.MARKDOWN},
        subentries_data=[
            ConfigSubentryData(
                unique_id="123456",
                data={CONF_CHAT_ID: 123456},
                subentry_type=SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
                title="mock chat 1",
            ),
            ConfigSubentryData(
                unique_id="654321",
                data={CONF_CHAT_ID: 654321},
                subentry_type=SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
                title="mock chat 2",
            ),
        ],
        minor_version=4,
    )


@pytest.fixture
def mock_webhooks_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return _mock_webhooks_config_entry()


@pytest.fixture
def mock_webhooks_config_entry_with_message_thread() -> MockConfigEntry:
    """Return the default mocked config entry with a message thread."""
    return _mock_webhooks_config_entry(message_thread_id=987)


def _mock_chat_subentry(message_thread_id: int | None = None) -> ConfigSubentryData:
    """Return an allowed chat subentry of the default chat."""
    data = {CONF_CHAT_ID: 12345678}
    unique_id = "12345678"
    title = "mock chat"
    if message_thread_id is not None:
        data[CONF_MESSAGE_THREAD_ID] = message_thread_id
        unique_id = f"12345678:{message_thread_id}"
        title = f"mock chat #{message_thread_id}"
    return ConfigSubentryData(
        unique_id=unique_id,
        data=data,
        subentry_type=SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
        title=title,
    )


def _mock_webhooks_config_entry(
    message_thread_id: int | None = None,
) -> MockConfigEntry:
    """Return a mocked webhooks config entry."""
    return MockConfigEntry(
        unique_id="mock api key",
        domain=DOMAIN,
        data={
            CONF_PLATFORM: PLATFORM_WEBHOOKS,
            CONF_API_KEY: "mock api key",
            CONF_URL: "https://test",
            CONF_API_ENDPOINT: "http://mock/bot",
            CONF_TRUSTED_NETWORKS: ["127.0.0.1"],
        },
        options={ATTR_PARSER: TelegramBotParseMode.MARKDOWN},
        subentries_data=[_mock_chat_subentry(message_thread_id)],
        minor_version=4,
    )


@pytest.fixture
async def webhook_bot(
    hass: HomeAssistant,
    mock_webhooks_config_entry: MockConfigEntry,
    mock_register_webhook: None,
    mock_external_calls: None,
    mock_generate_secret_token: str,
) -> None:
    """Fixture for setting up a webhook telegram bot."""
    mock_webhooks_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_webhooks_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def webhook_bot_with_message_thread(
    hass: HomeAssistant,
    mock_webhooks_config_entry_with_message_thread: MockConfigEntry,
    mock_register_webhook: None,
    mock_external_calls: None,
    mock_generate_secret_token: str,
) -> None:
    """Fixture for setting up a webhook telegram bot with a message thread."""
    mock_webhooks_config_entry_with_message_thread.add_to_hass(hass)
    await hass.config_entries.async_setup(
        mock_webhooks_config_entry_with_message_thread.entry_id
    )
    await hass.async_block_till_done()


@pytest.fixture
async def broadcast_bot_with_message_threads(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    mock_broadcast_config_entry: MockConfigEntry,
    mock_external_calls: None,
) -> None:
    """Set up a broadcast bot with one subentry per requested message thread.

    `request.param` holds the message thread IDs of the subentries of the
    default chat, `None` for a subentry without a message thread.
    """
    mock_config_entry = MockConfigEntry(
        unique_id="mock api key",
        domain=DOMAIN,
        data=mock_broadcast_config_entry.data,
        options=mock_broadcast_config_entry.options,
        subentries_data=[
            _mock_chat_subentry(message_thread_id)
            for message_thread_id in request.param
        ],
        minor_version=mock_broadcast_config_entry.minor_version,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def mock_polling_calls() -> Generator[None]:
    """Fixture for setting up the polling platform with config and mocks."""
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

        yield
