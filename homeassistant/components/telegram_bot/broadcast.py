"""Support for Telegram bot to send messages only."""

from homeassistant.core import HomeAssistant

from .bot import BaseTelegramBot, GuardedBot, TelegramBotConfigEntry


async def async_setup_bot_platform(
    hass: HomeAssistant, bot: GuardedBot, config: TelegramBotConfigEntry
) -> BaseTelegramBot | None:
    """Set up the Telegram broadcast platform."""
    return None
