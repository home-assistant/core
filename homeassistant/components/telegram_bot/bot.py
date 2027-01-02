"""Telegram bot classes and utilities."""

from abc import abstractmethod
import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import timedelta
import io
import logging
import os
from pathlib import Path
import ssl
import sys
from types import MappingProxyType
from typing import Any, cast, override
from urllib.parse import unquote

import httpx2
from telegram import (
    Bot,
    CallbackQuery,
    File,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMedia,
    InputMediaAnimation,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    InputPollOption,
    Message,
    PhotoSize,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
    User,
)
from telegram.constants import ChatAction, InputMediaType, ParseMode
from telegram.error import InvalidToken, TelegramError
from telegram.ext import CallbackContext, filters
from telegram.request import HTTPXRequest
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_KEY,
    HTTP_BASIC_AUTHENTICATION,
    HTTP_BEARER_AUTHENTICATION,
    HTTP_DIGEST_AUTHENTICATION,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.os_error import os_read_error, os_write_error
from homeassistant.util import raise_if_invalid_filename, raise_if_invalid_path
from homeassistant.util.json import JsonValueType

from .const import (
    ATTR_DISABLE_NOTIF,
    ATTR_DISABLE_WEB_PREV,
    ATTR_INLINE_MESSAGE_ID,
    ATTR_MESSAGE_TAG,
    ATTR_MESSAGE_THREAD_ID,
    ATTR_PARSER,
    ATTR_REPLY_TO_MSGID,
    ATTR_REPLYMARKUP,
    CONF_API_ENDPOINT,
    CONF_CHAT_ID,
    CONF_PROXY_URL,
    DEFAULT_TIMEOUT_SECONDS,
    DOMAIN,
    TelegramBotChatAction,
    TelegramBotEvent,
    TelegramBotEventData,
    TelegramBotParseMode,
    TelegramBotService,
    TelegramBotServiceArgument,
    TelegramBotServiceResponse,
)
from .helpers import signal

_FILE_TYPES = ("animation", "document", "photo", "sticker", "video", "voice")
_LOGGER = logging.getLogger(__name__)

_CHAT_ACTIONS: dict[str, ChatAction] = {
    TelegramBotChatAction.TYPING: ChatAction.TYPING,
    TelegramBotChatAction.UPLOAD_PHOTO: ChatAction.UPLOAD_PHOTO,
    TelegramBotChatAction.RECORD_VIDEO: ChatAction.RECORD_VIDEO,
    TelegramBotChatAction.UPLOAD_VIDEO: ChatAction.UPLOAD_VIDEO,
    TelegramBotChatAction.RECORD_VOICE: ChatAction.RECORD_VOICE,
    TelegramBotChatAction.UPLOAD_VOICE: ChatAction.UPLOAD_VOICE,
    TelegramBotChatAction.UPLOAD_DOCUMENT: ChatAction.UPLOAD_DOCUMENT,
    TelegramBotChatAction.CHOOSE_STICKER: ChatAction.CHOOSE_STICKER,
    TelegramBotChatAction.FIND_LOCATION: ChatAction.FIND_LOCATION,
    TelegramBotChatAction.RECORD_VIDEO_NOTE: ChatAction.RECORD_VIDEO_NOTE,
    TelegramBotChatAction.UPLOAD_VIDEO_NOTE: ChatAction.UPLOAD_VIDEO_NOTE,
}

# Telegram keeps this per bot, server side, and keeps whatever it was told last
# when the setting is omitted, so a bot narrowed by an earlier consumer of the
# token silently drops the rest. Ask for what `handle_update` turns into events:
# a callback query, and the updates `Update.effective_message` is drawn from.
ALLOWED_UPDATES = [
    Update.CALLBACK_QUERY,
    Update.MESSAGE,
    Update.EDITED_MESSAGE,
    Update.CHANNEL_POST,
    Update.EDITED_CHANNEL_POST,
    Update.BUSINESS_MESSAGE,
    Update.EDITED_BUSINESS_MESSAGE,
]

type TelegramBotConfigEntry = ConfigEntry[TelegramNotificationService]

_RETRY_DELAY = 1  # 1 second delay between retries
_VERIFY_SSL_DEFAULT_BREAKS_IN = "2027.7.0"


def _get_bot_info(bot: Bot, config_entry: TelegramBotConfigEntry) -> dict[str, Any]:
    return {
        "config_entry_id": config_entry.entry_id,
        "id": bot.id,
        "first_name": bot.first_name,
        "last_name": bot.last_name,
        "username": bot.username,
    }


class BaseTelegramBot:
    """The base class for the telegram bot."""

    def __init__(
        self, hass: HomeAssistant, config: TelegramBotConfigEntry, bot: GuardedBot
    ) -> None:
        """Initialize the bot base class."""
        self.hass = hass
        self.config = config
        self.most_recent_chat_id: int | None = None
        self._bot = bot

    @abstractmethod
    async def shutdown(self) -> None:
        """Shutdown the bot application."""

    async def handle_update(self, update: Update, context: CallbackContext) -> bool:
        """Handle updates from bot application set up by the respective platform."""
        _LOGGER.debug("Handling update %s", update)

        # establish event type: text, command or callback_query
        if update.callback_query:
            # NOTE: Check for callback query first since
            # effective message will be populated with the message
            # in .callback_query (python-telegram-bot docs are wrong)
            event_type, event_data = self._get_callback_query_event_data(
                update.callback_query
            )
        elif update.effective_message:
            event_type, event_data = self._get_message_event_data(
                update.effective_message
            )
        else:
            _LOGGER.warning("Unhandled update: %s", update)
            return True

        self.most_recent_chat_id = event_data[TelegramBotEventData.CHAT_ID]

        if not self.authorize_update(update):
            return False

        event_data[TelegramBotEventData.BOT] = _get_bot_info(self._bot, self.config)

        event_context = Context()

        _LOGGER.debug("Firing event %s: %s", event_type, event_data)
        self.hass.bus.async_fire(event_type, event_data, context=event_context)
        async_dispatcher_send(self.hass, signal(self._bot), event_type, event_data)
        return True

    @staticmethod
    def _get_command_event_data(command_text: str | None) -> dict[str, str | list]:
        if not command_text or not command_text.startswith("/"):
            return {}
        command_parts = command_text.split()
        command = command_parts[0]
        args = command_parts[1:]
        return {TelegramBotEventData.COMMAND: command, TelegramBotEventData.ARGS: args}

    def _get_message_event_data(self, message: Message) -> tuple[str, dict[str, Any]]:
        event_data: dict[str, Any] = {
            TelegramBotEventData.ID: message.message_id,
            TelegramBotEventData.CHAT_ID: message.chat.id,
            TelegramBotEventData.DATE: message.date,
            TelegramBotEventData.MESSAGE_THREAD_ID: message.message_thread_id,
        }
        if message.reply_to_message:
            event_data[TelegramBotEventData.REPLY_TO_MESSAGE_ID] = (
                message.reply_to_message.message_id
            )

        if filters.COMMAND.filter(message):
            # This is a command message - set event type
            # to command and split data into command and args
            event_type = TelegramBotEvent.COMMAND
            event_data.update(self._get_command_event_data(message.text))
        elif filters.ATTACHMENT.filter(message):
            event_type = TelegramBotEvent.ATTACHMENT
            event_data[TelegramBotEventData.TEXT] = message.caption
            event_data.update(self._get_file_id_event_data(message))
        else:
            event_type = TelegramBotEvent.TEXT
            event_data[TelegramBotEventData.TEXT] = message.text

        if message.from_user:
            event_data.update(self._get_user_event_data(message.from_user))

        return event_type, event_data

    def _get_file_id_event_data(self, message: Message) -> dict[str, Any]:
        """Extract file_id from a message attachment, if any."""
        if filters.PHOTO.filter(message):
            photos = cast(Sequence[PhotoSize], message.effective_attachment)
            return {
                TelegramBotEventData.FILE_ID: photos[-1].file_id,
                TelegramBotEventData.FILE_MIME_TYPE: "image/jpeg",
                TelegramBotEventData.FILE_SIZE: photos[-1].file_size,
            }
        return {
            k: getattr(message.effective_attachment, v)
            for k, v in (
                (TelegramBotEventData.FILE_ID, "file_id"),
                (TelegramBotEventData.FILE_NAME, "file_name"),
                (TelegramBotEventData.FILE_MIME_TYPE, "mime_type"),
                (TelegramBotEventData.FILE_SIZE, "file_size"),
            )
            if hasattr(message.effective_attachment, v)
        }

    def _get_user_event_data(self, user: User) -> dict[str, Any]:
        return {
            TelegramBotEventData.USER_ID: user.id,
            TelegramBotEventData.FROM_FIRST: user.first_name,
            TelegramBotEventData.FROM_LAST: user.last_name,
        }

    def _get_callback_query_event_data(
        self, callback_query: CallbackQuery
    ) -> tuple[str, dict[str, Any]]:
        event_type = TelegramBotEvent.CALLBACK
        event_data: dict[str, Any] = {
            TelegramBotEventData.ID: callback_query.id,
            TelegramBotEventData.CHAT_INSTANCE: callback_query.chat_instance,
            TelegramBotEventData.DATA: callback_query.data,
            TelegramBotEventData.MESSAGE: None,
            TelegramBotEventData.CHAT_ID: None,
        }
        if callback_query.message:
            event_data[TelegramBotEventData.MESSAGE] = callback_query.message.to_dict()
            event_data[TelegramBotEventData.CHAT_ID] = callback_query.message.chat.id

        event_data.update(self._get_user_event_data(callback_query.from_user))

        # Split data into command and args if possible
        event_data.update(self._get_command_event_data(callback_query.data))

        return event_type, event_data

    def authorize_update(self, update: Update) -> bool:
        """Make sure either user or chat is in allowed_chat_ids."""
        from_user = update.effective_user.id if update.effective_user else None
        from_chat = update.effective_chat.id if update.effective_chat else None
        allowed_chat_ids: list[int] = [
            subentry.data[CONF_CHAT_ID] for subentry in self.config.subentries.values()
        ]
        if from_user in allowed_chat_ids or from_chat in allowed_chat_ids:
            return True
        _LOGGER.error(
            (
                "Unauthorized update - neither user id %s nor chat id %s is in allowed"
                " chats: %s"
            ),
            from_user,
            from_chat,
            allowed_chat_ids,
        )
        return False


class TelegramNotificationService:
    """Implement the notification services for the Telegram Bot domain."""

    def __init__(
        self,
        hass: HomeAssistant,
        app: BaseTelegramBot | None,
        bot: GuardedBot,
        config: TelegramBotConfigEntry,
        parser: str,
    ) -> None:
        """Initialize the service."""
        self.app = app
        self.config = config
        self.old_config_data = config.data.copy()
        self._parsers: dict[str, str | None] = {
            TelegramBotParseMode.HTML: ParseMode.HTML,
            TelegramBotParseMode.MARKDOWN: ParseMode.MARKDOWN,
            TelegramBotParseMode.MARKDOWN_V2: ParseMode.MARKDOWN_V2,
            TelegramBotParseMode.PLAIN_TEXT: None,
        }
        self.parse_mode = self._parsers[parser]
        self.bot = bot
        self.hass = hass
        self._last_message_id: dict[int, int] = {}

    def _get_msg_ids(
        self, msg_data: dict[str, Any], chat_id: int
    ) -> tuple[Any | None, int | None]:
        """Get the message id to edit.

        This can be one of (message_id, inline_message_id) from a msg dict,
        returning a tuple.
        **You can use 'last' as message_id** to edit
        the message last sent in the chat_id.
        """
        message_id: Any | None = None
        inline_message_id: int | None = None
        if TelegramBotServiceArgument.MESSAGE_ID in msg_data:
            message_id = msg_data[TelegramBotServiceArgument.MESSAGE_ID]
            if (
                isinstance(message_id, str)
                and (message_id == "last")
                and (chat_id in self._last_message_id)
            ):
                message_id = self._last_message_id[chat_id]
        else:
            inline_message_id = msg_data[ATTR_INLINE_MESSAGE_ID]
        return message_id, inline_message_id

    def _get_msg_kwargs(self, data: dict[str, Any]) -> dict[str, Any]:
        """Get parameters in message data kwargs."""

        def _make_row_inline_keyboard(row_keyboard: Any) -> list[InlineKeyboardButton]:
            """Make a list of InlineKeyboardButtons.

            It can accept:
              - a list of tuples like:
                `[(text_b1, data_callback_b1),
                (text_b2, data_callback_b2), ...]
              - a string like: `/cmd1, /cmd2, /cmd3`
              - or a string like: `text_b1:/cmd1, text_b2:/cmd2`
              - also supports urls instead of callback commands
            """
            buttons = []
            if isinstance(row_keyboard, str):
                for key in row_keyboard.split(","):
                    if ":/" in key:
                        # check if command or URL
                        if "https://" in key:
                            label = key.split(":")[0]
                            url = key[len(label) + 1 :]
                            buttons.append(InlineKeyboardButton(label, url=url))
                        else:
                            # commands like: 'Label:/cmd' become ('Label', '/cmd')
                            label = key.split(":/")[0]
                            command = key[len(label) + 1 :]
                            buttons.append(
                                InlineKeyboardButton(label, callback_data=command)
                            )
                    else:
                        # commands like: '/cmd' become ('CMD', '/cmd')
                        label = key.strip()[1:].upper()
                        buttons.append(InlineKeyboardButton(label, callback_data=key))
            elif isinstance(row_keyboard, list):
                for entry in row_keyboard:
                    text_btn, data_btn = entry
                    if data_btn.startswith("https://"):
                        buttons.append(InlineKeyboardButton(text_btn, url=data_btn))
                    else:
                        buttons.append(
                            InlineKeyboardButton(text_btn, callback_data=data_btn)
                        )
            else:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_inline_keyboard",
                )
            return buttons

        # Defaults
        params: dict[str, Any] = {
            ATTR_PARSER: self.parse_mode,
            ATTR_DISABLE_NOTIF: False,
            ATTR_DISABLE_WEB_PREV: None,
            ATTR_REPLY_TO_MSGID: None,
            ATTR_REPLYMARKUP: None,
            ATTR_MESSAGE_TAG: None,
            ATTR_MESSAGE_THREAD_ID: None,
        }
        if data is not None:
            if TelegramBotServiceArgument.PARSE_MODE in data:
                params[ATTR_PARSER] = data[TelegramBotServiceArgument.PARSE_MODE]
            if TelegramBotServiceArgument.DISABLE_NOTIFICATION in data:
                params[ATTR_DISABLE_NOTIF] = data[
                    TelegramBotServiceArgument.DISABLE_NOTIFICATION
                ]
            if TelegramBotServiceArgument.DISABLE_WEB_PAGE_PREVIEW in data:
                params[ATTR_DISABLE_WEB_PREV] = data[
                    TelegramBotServiceArgument.DISABLE_WEB_PAGE_PREVIEW
                ]
            if TelegramBotServiceArgument.REPLY_TO_MESSAGE_ID in data:
                params[ATTR_REPLY_TO_MSGID] = data[
                    TelegramBotServiceArgument.REPLY_TO_MESSAGE_ID
                ]
            if TelegramBotServiceArgument.MESSAGE_TAG in data:
                params[ATTR_MESSAGE_TAG] = data[TelegramBotServiceArgument.MESSAGE_TAG]
            if TelegramBotServiceArgument.MESSAGE_THREAD_ID in data:
                params[ATTR_MESSAGE_THREAD_ID] = data[
                    TelegramBotServiceArgument.MESSAGE_THREAD_ID
                ]
            # Keyboards:
            if TelegramBotServiceArgument.KEYBOARD in data:
                keys = data[TelegramBotServiceArgument.KEYBOARD]
                keys = keys if isinstance(keys, list) else [keys]
                if keys:
                    params[ATTR_REPLYMARKUP] = ReplyKeyboardMarkup(
                        [[key.strip() for key in row.split(",")] for row in keys],
                        resize_keyboard=data.get(
                            TelegramBotServiceArgument.RESIZE_KEYBOARD, False
                        ),
                        one_time_keyboard=data.get(
                            TelegramBotServiceArgument.ONE_TIME_KEYBOARD, False
                        ),
                    )
                else:
                    params[ATTR_REPLYMARKUP] = ReplyKeyboardRemove(True)

            elif TelegramBotServiceArgument.INLINE_KEYBOARD in data:
                keys = data.get(TelegramBotServiceArgument.INLINE_KEYBOARD)
                keys = keys if isinstance(keys, list) else [keys]
                params[ATTR_REPLYMARKUP] = InlineKeyboardMarkup(
                    [_make_row_inline_keyboard(row) for row in keys]
                )
        if params[ATTR_PARSER] == TelegramBotParseMode.PLAIN_TEXT:
            params[ATTR_PARSER] = None
        return params

    async def _send_msg_formatted(
        self,
        func_send: Callable[..., Awaitable[Message | tuple[Message, ...]]],
        message_tag: str | None,
        *args_msg: Any,
        context: Context | None = None,
        **kwargs_msg: Any,
    ) -> dict[str, JsonValueType]:
        """Sends a message and formats the response.

        :return: dict with chat_id keys and message_id values for successful sends
        """
        chat_id: int = kwargs_msg.pop(TelegramBotServiceArgument.CHAT_ID)
        _LOGGER.debug("%s to chat ID %s", func_send.__name__, chat_id)

        response: Message | tuple[Message, ...] = await self._send_msg(
            func_send,
            message_tag,
            chat_id,
            *args_msg,
            context=context,
            **kwargs_msg,
        )

        if isinstance(response, Iterable):
            return {str(chat_id): [message.id for message in response]}

        return {str(chat_id): response.id}

    async def _send_msg(
        self,
        func_send: Callable[..., Awaitable[Any]],
        message_tag: str | None,
        *args_msg: Any,
        context: Context | None = None,
        **kwargs_msg: Any,
    ) -> Any:
        """Send one message."""
        try:
            out = await func_send(*args_msg, **kwargs_msg)
        except InvalidToken as err:
            # Unlike polling, the webhooks and broadcast platforms make no
            # regular request that would find a revoked token.
            self.config.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_api_key",
            ) from err

        message = out
        if isinstance(message, Iterable):
            message = out[-1]

        if isinstance(message, Message):
            chat_id = message.chat_id
            message_id = message.message_id
            self._last_message_id[chat_id] = message_id
            _LOGGER.debug(
                "Last message ID: %s (from chat_id %s)",
                self._last_message_id,
                chat_id,
            )

            event_data: dict[str, Any] = {
                TelegramBotEventData.CHAT_ID: chat_id,
                TelegramBotEventData.MESSAGE_ID: message_id,
            }
            if message_tag is not None:
                event_data[TelegramBotEventData.MESSAGE_TAG] = message_tag
            if kwargs_msg.get(TelegramBotServiceArgument.MESSAGE_THREAD_ID) is not None:
                event_data[TelegramBotEventData.MESSAGE_THREAD_ID] = kwargs_msg[
                    TelegramBotServiceArgument.MESSAGE_THREAD_ID
                ]

            event_data[TelegramBotEventData.BOT] = _get_bot_info(self.bot, self.config)

            self.hass.bus.async_fire(TelegramBotEvent.SENT, event_data, context=context)
            async_dispatcher_send(
                self.hass, signal(self.bot), TelegramBotEvent.SENT, event_data
            )

        return out

    async def send_message(
        self,
        message: str,
        chat_id: int,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> dict[str, JsonValueType]:
        """Send a message to one or multiple pre-allowed chat IDs."""
        title = kwargs.get(TelegramBotServiceArgument.TITLE)
        text = f"{title}\n{message}" if title else message
        params = self._get_msg_kwargs(kwargs)
        return await self._send_msg_formatted(
            self.bot.send_message,
            params[ATTR_MESSAGE_TAG],
            text,
            chat_id=chat_id,
            parse_mode=params[ATTR_PARSER],
            disable_web_page_preview=params[ATTR_DISABLE_WEB_PREV],
            disable_notification=params[ATTR_DISABLE_NOTIF],
            reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
            reply_markup=params[ATTR_REPLYMARKUP],
            message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
            context=context,
        )

    async def send_media_group(
        self,
        chat_id: int,
        context: Context | None = None,
        **kwargs: Any,
    ) -> dict[str, JsonValueType]:
        """Send media group to a chat ID.

        Returns a dict mapping each chat_id to message_ids.
        """
        params = self._get_msg_kwargs(kwargs)

        media: list[
            InputMediaAudio | InputMediaDocument | InputMediaPhoto | InputMediaVideo
        ] = []
        input_media: list[dict[str, Any]] = kwargs[TelegramBotServiceArgument.MEDIA]
        for entry in input_media:
            url = entry.get(TelegramBotServiceArgument.URL)
            file_content = await load_data(
                self.hass,
                url=url,
                filepath=entry.get(TelegramBotServiceArgument.FILE),
                username=entry.get(TelegramBotServiceArgument.USERNAME, ""),
                password=entry.get(TelegramBotServiceArgument.PASSWORD, ""),
                authentication=entry.get(TelegramBotServiceArgument.AUTHENTICATION),
                verify_ssl=entry[TelegramBotServiceArgument.VERIFY_SSL],
            )
            _LOGGER.debug(
                "downloaded: %s",
                _url_origin(url)
                if url is not None
                else entry.get(TelegramBotServiceArgument.FILE),
            )

            # The parse mode of the media group itself only applies to a caption
            # of the whole group, so each caption needs its own
            caption_kwargs: dict[str, Any] = {
                "caption": entry.get(TelegramBotServiceArgument.CAPTION),
                "parse_mode": params[ATTR_PARSER],
            }
            if entry[TelegramBotServiceArgument.MEDIA_TYPE] == InputMediaType.AUDIO:
                media.append(InputMediaAudio(file_content, **caption_kwargs))
            elif (
                entry[TelegramBotServiceArgument.MEDIA_TYPE] == InputMediaType.DOCUMENT
            ):
                media.append(InputMediaDocument(file_content, **caption_kwargs))
            elif entry[TelegramBotServiceArgument.MEDIA_TYPE] == InputMediaType.PHOTO:
                media.append(InputMediaPhoto(file_content, **caption_kwargs))
            else:
                media.append(InputMediaVideo(file_content, **caption_kwargs))

        return await self._send_msg_formatted(
            self.bot.send_media_group,
            params[ATTR_MESSAGE_TAG],
            chat_id=chat_id,
            media=media,
            disable_notification=params[ATTR_DISABLE_NOTIF],
            protect_content=kwargs.get(
                TelegramBotServiceArgument.PROTECT_CONTENT, False
            ),
            message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
            reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
            context=context,
        )

    async def delete_message(
        self,
        chat_id: int,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> bool:
        """Delete a previously sent message."""
        message_id, _ = self._get_msg_ids(kwargs, chat_id)
        _LOGGER.debug("Delete message %s in chat ID %s", message_id, chat_id)
        deleted: bool = await self._send_msg(
            self.bot.delete_message,
            None,
            chat_id,
            message_id,
            context=context,
        )
        # reduce message_id anyway:
        if chat_id in self._last_message_id:
            # change last msg_id for deque(n_msgs)?
            self._last_message_id[chat_id] -= 1
        return deleted

    async def edit_message_media(
        self,
        media_type: str,
        chat_id: int,
        context: Context | None = None,
        **kwargs: Any,
    ) -> Any:
        "Edit message media of a previously sent message."
        message_id, inline_message_id = self._get_msg_ids(kwargs, chat_id)
        params = self._get_msg_kwargs(kwargs)
        _LOGGER.debug(
            "Edit message media %s in chat ID %s with params: %s",
            message_id or inline_message_id,
            chat_id,
            params,
        )

        file_content = await load_data(
            self.hass,
            url=kwargs.get(TelegramBotServiceArgument.URL),
            filepath=kwargs.get(TelegramBotServiceArgument.FILE),
            username=kwargs.get(TelegramBotServiceArgument.USERNAME, ""),
            password=kwargs.get(TelegramBotServiceArgument.PASSWORD, ""),
            authentication=kwargs.get(TelegramBotServiceArgument.AUTHENTICATION),
            verify_ssl=kwargs.get(TelegramBotServiceArgument.VERIFY_SSL),
        )

        media: InputMedia
        if media_type == InputMediaType.ANIMATION:
            media = InputMediaAnimation(
                file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                parse_mode=params[ATTR_PARSER],
            )
        elif media_type == InputMediaType.AUDIO:
            media = InputMediaAudio(
                file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                parse_mode=params[ATTR_PARSER],
            )
        elif media_type == InputMediaType.DOCUMENT:
            media = InputMediaDocument(
                file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                parse_mode=params[ATTR_PARSER],
            )
        elif media_type == InputMediaType.PHOTO:
            media = InputMediaPhoto(
                file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                parse_mode=params[ATTR_PARSER],
            )
        else:
            media = InputMediaVideo(
                file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                parse_mode=params[ATTR_PARSER],
            )

        return await self._send_msg(
            self.bot.edit_message_media,
            params[ATTR_MESSAGE_TAG],
            media=media,
            chat_id=chat_id,
            message_id=message_id,
            inline_message_id=inline_message_id,
            reply_markup=params[ATTR_REPLYMARKUP],
            context=context,
        )

    async def edit_message(
        self,
        type_edit: str,
        chat_id: int,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> Any:
        """Edit a previously sent message."""
        message_id, inline_message_id = self._get_msg_ids(kwargs, chat_id)
        params = self._get_msg_kwargs(kwargs)
        _LOGGER.debug(
            "Edit message %s in chat ID %s with params: %s",
            message_id or inline_message_id,
            chat_id,
            params,
        )
        if type_edit == TelegramBotService.EDIT_MESSAGE:
            message = kwargs.get(TelegramBotServiceArgument.MESSAGE)
            title = kwargs.get(TelegramBotServiceArgument.TITLE)
            text = f"{title}\n{message}" if title else message
            _LOGGER.debug("Editing message with ID %s", message_id or inline_message_id)
            return await self._send_msg(
                self.bot.edit_message_text,
                params[ATTR_MESSAGE_TAG],
                text,
                chat_id=chat_id,
                message_id=message_id,
                inline_message_id=inline_message_id,
                parse_mode=params[ATTR_PARSER],
                disable_web_page_preview=params[ATTR_DISABLE_WEB_PREV],
                reply_markup=params[ATTR_REPLYMARKUP],
                context=context,
            )
        if type_edit == TelegramBotService.EDIT_CAPTION:
            return await self._send_msg(
                self.bot.edit_message_caption,
                params[ATTR_MESSAGE_TAG],
                chat_id=chat_id,
                message_id=message_id,
                inline_message_id=inline_message_id,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                reply_markup=params[ATTR_REPLYMARKUP],
                parse_mode=params[ATTR_PARSER],
                context=context,
            )

        return await self._send_msg(
            self.bot.edit_message_reply_markup,
            params[ATTR_MESSAGE_TAG],
            chat_id=chat_id,
            message_id=message_id,
            inline_message_id=inline_message_id,
            reply_markup=params[ATTR_REPLYMARKUP],
            context=context,
        )

    async def answer_callback_query(
        self,
        message: str | None,
        callback_query_id: str,
        show_alert: bool = False,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> None:
        """Answer a callback originated with a press in an inline keyboard."""
        params = self._get_msg_kwargs(kwargs)
        _LOGGER.debug(
            "Answer callback query with callback ID %s: %s, alert: %s",
            callback_query_id,
            message,
            show_alert,
        )
        await self._send_msg(
            self.bot.answer_callback_query,
            params[ATTR_MESSAGE_TAG],
            callback_query_id,
            text=message,
            show_alert=show_alert,
            context=context,
        )

    async def send_chat_action(
        self,
        chat_id: int,
        chat_action: str = "",
        context: Context | None = None,
        **kwargs: Any,
    ) -> dict[str, JsonValueType]:
        """Send a chat action to pre-allowed chat IDs."""
        result: dict[str, JsonValueType] = {}
        _LOGGER.debug("Send action %s in chat ID %s", chat_action, chat_id)
        is_successful = await self._send_msg(
            self.bot.send_chat_action,
            None,
            chat_id=chat_id,
            action=_CHAT_ACTIONS[chat_action],
            message_thread_id=kwargs.get(TelegramBotServiceArgument.MESSAGE_THREAD_ID),
            context=context,
        )
        result[str(chat_id)] = is_successful
        return result

    async def send_file(
        self,
        file_type: str,
        context: Context | None = None,
        **kwargs: Any,
    ) -> dict[str, JsonValueType]:
        """Send a photo, sticker, video, or document."""
        params = self._get_msg_kwargs(kwargs)
        file_content = await load_data(
            self.hass,
            url=kwargs.get(TelegramBotServiceArgument.URL),
            filepath=kwargs.get(TelegramBotServiceArgument.FILE),
            username=kwargs.get(TelegramBotServiceArgument.USERNAME, ""),
            password=kwargs.get(TelegramBotServiceArgument.PASSWORD, ""),
            authentication=kwargs.get(TelegramBotServiceArgument.AUTHENTICATION),
            verify_ssl=kwargs.get(TelegramBotServiceArgument.VERIFY_SSL),
        )

        if file_type == TelegramBotService.SEND_PHOTO:
            return await self._send_msg_formatted(
                self.bot.send_photo,
                params[ATTR_MESSAGE_TAG],
                chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
                photo=file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                disable_notification=params[ATTR_DISABLE_NOTIF],
                reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
                reply_markup=params[ATTR_REPLYMARKUP],
                parse_mode=params[ATTR_PARSER],
                message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
                context=context,
            )

        if file_type == TelegramBotService.SEND_STICKER:
            return await self._send_msg_formatted(
                self.bot.send_sticker,
                params[ATTR_MESSAGE_TAG],
                chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
                sticker=file_content,
                disable_notification=params[ATTR_DISABLE_NOTIF],
                reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
                reply_markup=params[ATTR_REPLYMARKUP],
                message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
                context=context,
            )

        if file_type == TelegramBotService.SEND_VIDEO:
            return await self._send_msg_formatted(
                self.bot.send_video,
                params[ATTR_MESSAGE_TAG],
                chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
                video=file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                disable_notification=params[ATTR_DISABLE_NOTIF],
                reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
                reply_markup=params[ATTR_REPLYMARKUP],
                parse_mode=params[ATTR_PARSER],
                message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
                context=context,
            )

        if file_type == TelegramBotService.SEND_DOCUMENT:
            return await self._send_msg_formatted(
                self.bot.send_document,
                params[ATTR_MESSAGE_TAG],
                chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
                document=file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                disable_notification=params[ATTR_DISABLE_NOTIF],
                reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
                reply_markup=params[ATTR_REPLYMARKUP],
                parse_mode=params[ATTR_PARSER],
                message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
                context=context,
            )

        if file_type == TelegramBotService.SEND_VOICE:
            return await self._send_msg_formatted(
                self.bot.send_voice,
                params[ATTR_MESSAGE_TAG],
                chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
                voice=file_content,
                caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
                disable_notification=params[ATTR_DISABLE_NOTIF],
                reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
                reply_markup=params[ATTR_REPLYMARKUP],
                message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
                context=context,
            )

        # TelegramBotService.SEND_ANIMATION
        return await self._send_msg_formatted(
            self.bot.send_animation,
            params[ATTR_MESSAGE_TAG],
            chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
            animation=file_content,
            caption=kwargs.get(TelegramBotServiceArgument.CAPTION),
            disable_notification=params[ATTR_DISABLE_NOTIF],
            reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
            reply_markup=params[ATTR_REPLYMARKUP],
            parse_mode=params[ATTR_PARSER],
            message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
            context=context,
        )

    async def send_sticker(
        self,
        context: Context | None = None,
        **kwargs: Any,
    ) -> dict[str, JsonValueType]:
        """Send a sticker from a telegram sticker pack."""
        params = self._get_msg_kwargs(kwargs)
        stickerid = kwargs.get(TelegramBotServiceArgument.STICKER_ID)

        if stickerid:
            return await self._send_msg_formatted(
                self.bot.send_sticker,
                params[ATTR_MESSAGE_TAG],
                chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
                sticker=stickerid,
                disable_notification=params[ATTR_DISABLE_NOTIF],
                reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
                reply_markup=params[ATTR_REPLYMARKUP],
                message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
                context=context,
            )
        return await self.send_file(TelegramBotService.SEND_STICKER, context, **kwargs)

    async def send_location(
        self,
        latitude: Any,
        longitude: Any,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> dict[str, JsonValueType]:
        """Send a location."""
        latitude = float(latitude)
        longitude = float(longitude)
        params = self._get_msg_kwargs(kwargs)
        return await self._send_msg_formatted(
            self.bot.send_location,
            params[ATTR_MESSAGE_TAG],
            chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
            latitude=latitude,
            longitude=longitude,
            disable_notification=params[ATTR_DISABLE_NOTIF],
            reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
            message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
            context=context,
        )

    async def send_poll(
        self,
        question: str,
        options: Sequence[str | InputPollOption],
        is_anonymous: bool | None,
        allows_multiple_answers: bool | None,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> dict[str, JsonValueType]:
        """Send a poll."""
        params = self._get_msg_kwargs(kwargs)
        openperiod = kwargs.get(TelegramBotServiceArgument.OPEN_PERIOD)
        return await self._send_msg_formatted(
            self.bot.send_poll,
            params[ATTR_MESSAGE_TAG],
            chat_id=kwargs[TelegramBotServiceArgument.CHAT_ID],
            question=question,
            options=options,
            is_anonymous=is_anonymous,
            allows_multiple_answers=allows_multiple_answers,
            open_period=openperiod,
            disable_notification=params[ATTR_DISABLE_NOTIF],
            reply_to_message_id=params[ATTR_REPLY_TO_MSGID],
            message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
            context=context,
        )

    async def leave_chat(
        self,
        chat_id: int,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> Any:
        """Remove bot from chat."""
        _LOGGER.debug("Leave from chat ID %s", chat_id)
        return await self._send_msg(self.bot.leave_chat, None, chat_id, context=context)

    async def set_message_reaction(
        self,
        reaction: str,
        chat_id: int,
        is_big: bool = False,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> None:
        """Set the bot's reaction for a given message."""
        message_id, _ = self._get_msg_ids(kwargs, chat_id)
        params = self._get_msg_kwargs(kwargs)

        _LOGGER.debug(
            "Set reaction to message %s in chat ID %s to %s with params: %s",
            message_id,
            chat_id,
            reaction,
            params,
        )

        await self._send_msg(
            self.bot.set_message_reaction,
            params[ATTR_MESSAGE_TAG],
            chat_id,
            message_id,
            reaction=reaction,
            is_big=is_big,
            context=context,
        )

    async def remove_message_reaction(
        self,
        chat_id: int,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> None:
        """Remove the bot's reaction from a given message."""
        message_id, _ = self._get_msg_ids(kwargs, chat_id)
        params = self._get_msg_kwargs(kwargs)

        _LOGGER.debug(
            "Remove reaction from message %s in chat ID %s with params: %s",
            message_id,
            chat_id,
            params,
        )

        await self._send_msg(
            self.bot.set_message_reaction,
            params[ATTR_MESSAGE_TAG],
            chat_id,
            message_id,
            reaction=[],
            context=context,
        )

    async def send_message_draft(
        self,
        message: str,
        chat_id: int,
        draft_id: int,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> None:
        """Stream a partial message to a user while the message is being generated."""
        params = self._get_msg_kwargs(kwargs)

        _LOGGER.debug(
            "Sending message draft %s in chat ID %s with params: %s",
            draft_id,
            chat_id,
            params,
        )

        await self._send_msg(
            self.bot.send_message_draft,
            None,
            chat_id=chat_id,
            draft_id=draft_id,
            text=message,
            message_thread_id=params[ATTR_MESSAGE_THREAD_ID],
            parse_mode=params[ATTR_PARSER],
            context=context,
        )

    async def download_file(
        self,
        file_id: str,
        directory_path: str | None = None,
        file_name: str | None = None,
        context: Context | None = None,
        **kwargs: dict[str, Any],
    ) -> dict[str, JsonValueType]:
        """Download a file from Telegram."""
        if directory_path:
            try:
                raise_if_invalid_path(directory_path)
            except ValueError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_directory_path",
                    translation_placeholders={"directory_path": directory_path},
                ) from err

            # A caller supplied destination has to sit inside
            # allowlist_external_dirs, the boundary load_data already applies to
            # reads. is_allowed_path resolves the path first, so a symlink inside
            # an allowed directory that points out of it is rejected too.
            if not await self.hass.async_add_executor_job(
                self.hass.config.is_allowed_path, directory_path
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="allowlist_external_dirs_error",
                )
        else:
            # The integration's own directory needs no allowlist entry.
            directory_path = self.hass.config.path(DOMAIN)

        if file_name:
            try:
                raise_if_invalid_filename(file_name)
            except ValueError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_file_name",
                    translation_placeholders={"file_name": file_name},
                ) from err

        file: File = await self._send_msg(
            self.bot.get_file,
            None,
            file_id=file_id,
            context=context,
        )
        if not file.file_path:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_file_path",
            )
        if not file_name:
            file_name = os.path.basename(file.file_path)

        custom_path = os.path.join(directory_path, file_name)
        try:
            await self.hass.async_add_executor_job(
                self._prepare_download_directory, directory_path
            )
        except OSError as err:
            raise os_write_error(err, directory_path) from err
        _LOGGER.debug("Download file %s to %s", file_id, custom_path)
        try:
            file_content = await file.download_as_bytearray()
        except (RuntimeError, OSError, TelegramError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_failed",
                translation_placeholders={"error": str(exc)},
            ) from exc
        try:
            await self.hass.async_add_executor_job(
                Path(custom_path).write_bytes, file_content
            )
        except OSError as err:
            raise os_write_error(err, custom_path) from err
        return {TelegramBotServiceResponse.FILE_PATH: custom_path}

    @staticmethod
    def _prepare_download_directory(directory_path: str) -> None:
        """Create download directory if it does not exist."""
        if not os.path.exists(directory_path):
            _LOGGER.debug("directory %s does not exist, creating it", directory_path)
            os.makedirs(directory_path, exist_ok=True)


class GuardedBot(Bot):
    """Telegram bot that reports an invalid token while polling.

    When the token is invalid, the library polling loop logs a traceback and
    stops without a call to its error callback. With a callback set, the call
    that finds the invalid token waits until the polling loop cancels it, so
    only the Updater polling loop must call get_updates on such a bot.
    """

    _invalid_token_callback: Callable[[], None] | None = None
    _polling_stopping = False
    _token_invalid = False

    def set_invalid_token_callback(self, callback: Callable[[], None]) -> None:
        """Set the callback to call when polling finds an invalid token."""
        self._invalid_token_callback = callback

    def set_polling_stopping(self) -> None:
        """Mark that polling stops, so that no call waits to be cancelled."""
        self._polling_stopping = True

    @override
    async def get_updates(
        self,
        offset: int | None = None,
        limit: int | None = None,
        timeout: int | timedelta | None = None,
        allowed_updates: Sequence[str] | None = None,
        **kwargs: Any,
    ) -> tuple[Update, ...]:
        """Get updates, and report an invalid token instead of raising it."""
        if self._token_invalid:
            # Polling stops with a last call to confirm the offset.
            return ()
        try:
            return await super().get_updates(
                offset, limit, timeout, allowed_updates, **kwargs
            )
        except InvalidToken:
            if self._invalid_token_callback is None:
                raise
            self._token_invalid = True
            if self._polling_stopping:
                # Nothing cancels the last call that polling makes on stop.
                return ()
            self._invalid_token_callback()
        # Wait until polling stops and cancels this call.
        never_done: asyncio.Future[tuple[Update, ...]] = (
            asyncio.get_running_loop().create_future()
        )
        return await never_done


def initialize_bot(
    hass: HomeAssistant, p_config: MappingProxyType[str, Any]
) -> GuardedBot:
    """Initialize telegram bot with proxy support."""

    api_key: str = p_config[CONF_API_KEY]

    # set up timeouts to handle large file downloads and uploads
    # server-side file size limit is 2GB
    read_timeout = DEFAULT_TIMEOUT_SECONDS
    media_write_timeout = DEFAULT_TIMEOUT_SECONDS

    proxy_url: str | None = p_config.get(CONF_PROXY_URL)
    if proxy_url is not None:
        proxy = httpx2.Proxy(proxy_url)
        request = HTTPXRequest(
            connection_pool_size=8,
            proxy=proxy,
            read_timeout=read_timeout,
            media_write_timeout=media_write_timeout,
        )
        get_updates_request = HTTPXRequest(proxy=proxy)
    else:
        request = HTTPXRequest(
            connection_pool_size=8,
            read_timeout=read_timeout,
            media_write_timeout=media_write_timeout,
        )
        get_updates_request = None

    base_url: str = p_config[CONF_API_ENDPOINT]

    return GuardedBot(
        token=api_key,
        base_url=f"{base_url}/bot",
        base_file_url=f"{base_url}/file/bot",
        request=request,
        get_updates_request=get_updates_request,
    )


def _url_origin(url: str) -> str:
    """Return scheme, host and port of a URL, without credentials, path or query."""
    try:
        return str(URL(url).origin())
    except ValueError:
        # Not an absolute URL, which may still contain secrets
        return "URL"


def _url_file_name(url: str) -> str | None:
    """Return the last path segment of a URL as a file name.

    The segment is percent-decoded, without query, fragment, path parameters
    and non-printable characters. Dot segments give no file name.
    """
    try:
        # Not normalized, so an encoded ";" in the name stays encoded
        raw_name = URL(url, encoded=True).raw_name
    except ValueError:
        return None
    # Invalid UTF-8 becomes lone surrogates, which are dropped as non-printable
    name = unquote(raw_name.partition(";")[0], errors="surrogateescape")
    # A decoded "%2F" can add a "/" to the segment
    name = name.rpartition("/")[2]
    name = "".join(char for char in name if char.isprintable())
    # Dot segments are not normalized away with encoded=True
    if name in ("", ".", ".."):
        return None
    return name


def _is_cert_verification_error(
    err: BaseException, caller_exc: BaseException | None
) -> bool:
    """Return whether the exception chain has an SSL certificate verification error.

    The chain stops at caller_exc, the exception the caller was handling, if any.
    """
    # httpcore sets __context__ but not __cause__ on the error it wraps
    exc: BaseException | None = err
    while exc is not None and exc is not caller_exc:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


async def _load_url_data(
    hass: HomeAssistant,
    url: str,
    headers: dict[str, str],
    params: dict[str, Any],
    verify_ssl: bool,
    num_retries: int,
) -> io.BytesIO:
    """Load data from a URL into a ByteIO/File container."""
    origin = _url_origin(url)
    retry_num = 0
    async with get_async_client(hass, verify_ssl) as client:
        while retry_num < num_retries:
            try:
                response = await client.get(
                    url, headers=headers, timeout=DEFAULT_TIMEOUT_SECONDS, **params
                )
            except (httpx2.HTTPError, httpx2.InvalidURL) as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="failed_to_load_url",
                    translation_placeholders={
                        "url": origin,
                        "error": str(err),
                    },
                ) from err

            if response.status_code != 200:
                _LOGGER.warning(
                    "Status code %s (retry #%s) loading %s",
                    response.status_code,
                    retry_num + 1,
                    origin,
                )
            else:
                data = io.BytesIO(response.content)
                if data.read():
                    data.seek(0)
                    if file_name := _url_file_name(url):
                        data.name = file_name
                    _LOGGER.debug("file downloaded: %s", origin)
                    return data
                _LOGGER.warning("Empty data (retry #%s) in %s", retry_num + 1, origin)
            retry_num += 1
            if retry_num < num_retries:
                # Add a sleep to allow other async operations to proceed
                await asyncio.sleep(_RETRY_DELAY)

        # A 200 with data returns early, so a final 200 means an empty body
        if response.status_code == 200:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_to_load_url_empty",
                translation_placeholders={"url": origin},
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="failed_to_load_url_status",
            translation_placeholders={
                "url": origin,
                "status_code": str(response.status_code),
            },
        )


async def load_data(
    hass: HomeAssistant,
    url: str | None,
    filepath: str | None,
    username: str,
    password: str,
    authentication: str | None,
    verify_ssl: bool | None,
    num_retries: int = 5,
) -> io.BytesIO:
    """Load data into ByteIO/File container from a source."""
    if url is not None:
        # Load data from URL
        params: dict[str, Any] = {}
        headers: dict[str, str] = {}
        _validate_credentials_input(authentication, username, password)
        if authentication == HTTP_BEARER_AUTHENTICATION:
            headers = {"Authorization": f"Bearer {password}"}
        elif authentication == HTTP_DIGEST_AUTHENTICATION:
            params["auth"] = httpx2.DigestAuth(username, password)
        elif authentication == HTTP_BASIC_AUTHENTICATION:
            params["auth"] = httpx2.BasicAuth(username, password)

        if verify_ssl is not None:
            return await _load_url_data(
                hass, url, headers, params, verify_ssl, num_retries
            )
        # Deprecated fallback to an unverified download when verify_ssl is not set
        caller_exc = sys.exception()
        try:
            return await _load_url_data(hass, url, headers, params, True, num_retries)
        except HomeAssistantError as err:
            if not _is_cert_verification_error(err, caller_exc):
                raise
        origin = _url_origin(url)
        issue_id = f"deprecated_verify_ssl_default_{origin}"
        # Non-persistent issues are restored inactive after a restart
        if (
            issue := ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        ) is None or not issue.active:
            _LOGGER.warning(
                "The SSL certificate of %s could not be verified, downloading "
                "without verification because verify_ssl is not set. This will "
                "fail from Home Assistant %s",
                origin,
                _VERIFY_SSL_DEFAULT_BREAKS_IN,
            )
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            breaks_in_ha_version=_VERIFY_SSL_DEFAULT_BREAKS_IN,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_verify_ssl_default",
            translation_placeholders={"url": origin},
        )
        return await _load_url_data(hass, url, headers, params, False, num_retries)
    if filepath is not None:
        if await hass.async_add_executor_job(hass.config.is_allowed_path, filepath):
            return await hass.async_add_executor_job(_read_file_as_bytesio, filepath)

        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="allowlist_external_dirs_error",
        )
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="missing_input",
        translation_placeholders={"field": "URL or File"},
    )


def _validate_credentials_input(
    authentication: str | None, username: str | None, password: str | None
) -> None:
    if (
        authentication in (HTTP_BASIC_AUTHENTICATION, HTTP_DIGEST_AUTHENTICATION)
        and not username
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="missing_input",
            translation_placeholders={"field": "Username"},
        )

    if (
        authentication
        in (
            HTTP_BASIC_AUTHENTICATION,
            HTTP_BEARER_AUTHENTICATION,
            HTTP_BEARER_AUTHENTICATION,
        )
        and not password
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="missing_input",
            translation_placeholders={"field": "Password"},
        )


def _read_file_as_bytesio(file_path: str) -> io.BytesIO:
    """Read a file and return it as a BytesIO object."""
    try:
        with open(file_path, "rb") as file:
            data = io.BytesIO(file.read())
            data.name = file_path
            return data
    except OSError as err:
        raise os_read_error(err, file_path) from err
