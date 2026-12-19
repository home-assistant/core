"""Support for Telegram bot using polling."""

import logging
from typing import override

from telegram import Bot, Update
from telegram.error import NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import ApplicationBuilder, CallbackContext, TypeHandler

from homeassistant.core import HomeAssistant, callback

from .bot import ALLOWED_UPDATES, BaseTelegramBot, GuardedBot, TelegramBotConfigEntry
from .helpers import get_base_url

_LOGGER = logging.getLogger(__name__)


async def async_setup_bot_platform(
    hass: HomeAssistant, bot: GuardedBot, config: TelegramBotConfigEntry
) -> BaseTelegramBot | None:
    """Set up the Telegram polling platform."""
    pollbot = PollBot(hass, bot, config)

    await pollbot.start_polling()

    return pollbot


async def process_error(bot: Bot, update: object, context: CallbackContext) -> None:
    """Telegram bot error handler."""
    if context.error:
        error_callback(bot, context.error, update)


def error_callback(bot: Bot, error: Exception, update: object | None = None) -> None:
    """Log the error."""
    try:
        raise error
    except TimedOut, NetworkError, RetryAfter:
        # Long polling timeout or connection problem. Nothing serious.
        pass
    except TelegramError:
        if update is not None:
            _LOGGER.error(
                '[%s %s] Update "%s" caused error: "%s"',
                bot.username,
                bot.id,
                update,
                error,
            )
        else:
            _LOGGER.error(
                "[%s %s] %s: %s", bot.username, bot.id, error.__class__.__name__, error
            )


class PollBot(BaseTelegramBot):
    """Controls the Application object that holds the bot and an updater.

    The application is set up to pass telegram updates to `self.handle_update`
    """

    def __init__(
        self, hass: HomeAssistant, bot: GuardedBot, config: TelegramBotConfigEntry
    ) -> None:
        """Create Application to poll for updates."""
        super().__init__(hass, config, bot)
        self.bot = bot
        bot.set_invalid_token_callback(self._handle_invalid_token)
        self.application = ApplicationBuilder().bot(self.bot).build()
        self.application.add_handler(TypeHandler(Update, self.handle_update))
        self.application.add_error_handler(
            lambda update, context: process_error(self.bot, update, context)
        )

    @override
    async def shutdown(self) -> None:
        """Shutdown the app."""
        await self.stop_polling()

    @callback
    def _handle_invalid_token(self) -> None:
        """Log the invalid token and start reauth."""
        _LOGGER.error(
            "[%s %s] Polling stopped because the API key is not valid",
            self.bot.username,
            self.bot.id,
        )
        self.config.async_start_reauth(self.hass)

    async def start_polling(self) -> None:
        """Start the polling task."""
        await self.application.initialize()
        if self.application.updater:
            await self.application.updater.start_polling(
                allowed_updates=ALLOWED_UPDATES,
                error_callback=lambda error: error_callback(self.bot, error, None),
            )
        await self.application.start()
        _LOGGER.info(
            "[%s %s] Started polling at %s",
            self.bot.username,
            self.bot.id,
            get_base_url(self.bot),
        )

    async def stop_polling(self) -> None:
        """Stop the polling task."""
        self.bot.set_polling_stopping()
        if self.application.updater:
            await self.application.updater.stop()
        await self.application.stop()
        await self.application.shutdown()
        _LOGGER.info("[%s %s] Stopped polling", self.bot.username, self.bot.id)
