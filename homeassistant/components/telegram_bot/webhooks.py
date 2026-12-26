"""Support for Telegram bots using webhooks."""

from http import HTTPStatus
from ipaddress import IPv4Network, ip_address
import logging
import secrets
import string
from typing import override

from aiohttp.web_response import Response
from telegram import Bot, Update
from telegram.error import TelegramError
from telegram.ext import Application, ApplicationBuilder, TypeHandler

from homeassistant.components.http import HomeAssistantRequest, HomeAssistantView
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import get_url

from .bot import ALLOWED_UPDATES, BaseTelegramBot, GuardedBot, TelegramBotConfigEntry
from .const import CONF_TRUSTED_NETWORKS
from .helpers import get_base_url

_LOGGER = logging.getLogger(__name__)

TELEGRAM_WEBHOOK_URL = "/api/telegram_webhooks"
SECRET_TOKEN_LENGTH = 32


async def async_setup_bot_platform(
    hass: HomeAssistant, bot: GuardedBot, config: TelegramBotConfigEntry
) -> BaseTelegramBot | None:
    """Set up the Telegram webhooks platform."""

    # Generate an ephemeral secret token
    alphabet = string.ascii_letters + string.digits + "-_"
    secret_token = "".join(secrets.choice(alphabet) for _ in range(SECRET_TOKEN_LENGTH))

    pushbot = PushBot(hass, bot, config, secret_token)

    webhook_registered = await pushbot.register_webhook()
    if not webhook_registered:
        raise RuntimeError("Failed to register webhook with Telegram")
    _LOGGER.info(
        "[%s %s] Webhook registered with %s",
        bot.username,
        bot.id,
        get_base_url(bot),
    )

    await pushbot.start_application()

    hass.http.register_view(
        PushBotView(
            hass,
            bot,
            pushbot.application,
            _get_trusted_networks(config),
            secret_token,
        )
    )

    _LOGGER.info("[%s %s] Webhook bot ready", bot.username, bot.id)
    return pushbot


def _get_trusted_networks(config: TelegramBotConfigEntry) -> list[IPv4Network]:
    trusted_networks_str: list[str] = config.data[CONF_TRUSTED_NETWORKS]
    return [IPv4Network(trusted_network) for trusted_network in trusted_networks_str]


class PushBot(BaseTelegramBot):
    """Handles push/webhook logic, passes updates to `self.handle_update`."""

    def __init__(
        self,
        hass: HomeAssistant,
        bot: GuardedBot,
        config: TelegramBotConfigEntry,
        secret_token: str,
    ) -> None:
        """Create Application before calling super()."""
        self.bot = bot
        self.trusted_networks = _get_trusted_networks(config)
        self.secret_token = secret_token
        # Application that gets our updates to our handler
        # callback (self.handle_update)
        self.application = ApplicationBuilder().bot(bot).updater(None).build()
        self.application.add_handler(TypeHandler(Update, self.handle_update))
        super().__init__(hass, config, bot)

        self.base_url = config.data.get(CONF_URL) or get_url(
            hass, require_ssl=True, allow_internal=False
        )
        self.webhook_url = self.base_url + _get_webhook_url(bot)

    @override
    async def shutdown(self) -> None:
        """Shutdown the app."""
        await self.stop_application()
        _LOGGER.info("[%s %s] Webhook bot shutdown", self.bot.username, self.bot.id)

    async def _try_to_set_webhook(self) -> bool:
        _LOGGER.debug("Registering webhook URL: %s", self.webhook_url)
        retry_num = 0
        while retry_num < 3:
            try:
                return await self.bot.set_webhook(
                    self.webhook_url,
                    allowed_updates=ALLOWED_UPDATES,
                    api_kwargs={"secret_token": self.secret_token},
                    connect_timeout=5,
                )
            except TelegramError as err:
                retry_num += 1
                _LOGGER.warning(
                    "Error trying to set webhook (retry #%d)", retry_num, exc_info=err
                )

        return False

    async def start_application(self) -> None:
        """Handle starting the Application object."""
        await self.application.initialize()
        await self.application.start()

    async def register_webhook(self) -> bool:
        """Query telegram and register the URL for our webhook."""
        current_status = await self.bot.get_webhook_info()
        # Some logging of Bot current status:
        _LOGGER.debug("telegram webhook status: %s", current_status)

        return await self._try_to_set_webhook()

    async def stop_application(self) -> None:
        """Handle gracefully stopping the Application object."""
        await self.deregister_webhook()
        await self.application.stop()
        await self.application.shutdown()

    async def deregister_webhook(self) -> None:
        """Query telegram and deregister the URL for our webhook."""
        _LOGGER.debug("Deregistering webhook URL")
        try:
            await self.bot.delete_webhook()
        except TelegramError:
            _LOGGER.error("Failed to deregister webhook URL")


class PushBotView(HomeAssistantView):
    """View for handling webhook calls from Telegram."""

    requires_auth = False
    name = "telegram_webhooks"

    def __init__(
        self,
        hass: HomeAssistant,
        bot: GuardedBot,
        application: Application,
        trusted_networks: list[IPv4Network],
        secret_token: str,
    ) -> None:
        """Initialize by storing stuff needed for setting up our webhook endpoint."""
        self.hass = hass
        self.bot = bot
        self.application = application
        self.trusted_networks = trusted_networks
        self.secret_token = secret_token
        self.url = _get_webhook_url(bot)

    async def post(self, request: HomeAssistantRequest) -> Response | None:
        """Accept the POST from telegram."""
        if not request.remote or not any(
            ip_address(request.remote) in net for net in self.trusted_networks
        ):
            _LOGGER.warning("Access denied from %s", request.remote)
            return self.json_message("Access denied", HTTPStatus.UNAUTHORIZED)
        secret_token_header = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
        if secret_token_header is None or self.secret_token != secret_token_header:
            _LOGGER.warning("Invalid secret token from %s", request.remote)
            return self.json_message("Access denied", HTTPStatus.UNAUTHORIZED)

        try:
            update_data = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON", HTTPStatus.BAD_REQUEST)

        update = Update.de_json(update_data, self.bot)
        _LOGGER.debug("Received Update on %s: %s", self.url, update)
        await self.application.process_update(update)

        return None


def _get_webhook_url(bot: Bot) -> str:
    return f"{TELEGRAM_WEBHOOK_URL}_{bot.id}"
