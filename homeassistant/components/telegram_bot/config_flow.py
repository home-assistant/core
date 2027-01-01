"""Config flow for Telegram Bot."""

from collections.abc import Mapping
from ipaddress import AddressValueError, IPv4Network
import logging
from types import MappingProxyType
from typing import Any, override

import probatio
from telegram import ChatFullInfo
from telegram.error import BadRequest, InvalidToken, TelegramError

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY, CONF_PLATFORM, CONF_URL
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .bot import (
    GuardedBot,
    TelegramBotConfigEntry,
    TelegramNotificationService,
    initialize_bot,
)
from .const import (
    ATTR_PARSER,
    CONF_API_ENDPOINT,
    CONF_CHAT_ID,
    CONF_MESSAGE_THREAD_ID,
    CONF_PROXY_URL,
    CONF_TRUSTED_NETWORKS,
    DEFAULT_API_ENDPOINT,
    DEFAULT_TRUSTED_NETWORKS,
    DOMAIN,
    ERROR_MESSAGE,
    PLATFORM_BROADCAST,
    PLATFORM_POLLING,
    PLATFORM_WEBHOOKS,
    SECTION_ADDITIONAL_SETTINGS,
    SUBENTRY_TYPE_ALLOWED_CHAT_IDS,
    TelegramBotParseMode,
)

_LOGGER = logging.getLogger(__name__)

DESCRIPTION_PLACEHOLDERS: dict[str, str] = {
    "botfather_username": "@BotFather",
    "botfather_url": "https://t.me/botfather",
    "socks_url": "socks5://username:password@proxy_ip:proxy_port",
    # used in additional settings section
    "default_api_endpoint": DEFAULT_API_ENDPOINT,
}

SUBENTRY_DESCRIPTION_PLACEHOLDERS: dict[str, str] = {
    "id_bot_username": "@id_bot",
    "id_bot_url": "https://t.me/id_bot",
}

STEP_USER_DATA_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Required(CONF_PLATFORM): SelectSelector(
            SelectSelectorConfig(
                options=[
                    PLATFORM_BROADCAST,
                    PLATFORM_POLLING,
                    PLATFORM_WEBHOOKS,
                ],
                translation_key="platforms",
            )
        ),
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD,
                autocomplete="current-password",
            )
        ),
        probatio.Required(SECTION_ADDITIONAL_SETTINGS): section(
            probatio.Schema(
                {
                    probatio.Required(
                        CONF_API_ENDPOINT,
                        default=DEFAULT_API_ENDPOINT,
                    ): TextSelector(
                        config=TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                    probatio.Optional(CONF_PROXY_URL): TextSelector(
                        config=TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                },
            ),
            {"collapsed": True},
        ),
    }
)
STEP_RECONFIGURE_USER_DATA_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Required(CONF_PLATFORM): SelectSelector(
            SelectSelectorConfig(
                options=[
                    PLATFORM_BROADCAST,
                    PLATFORM_POLLING,
                    PLATFORM_WEBHOOKS,
                ],
                translation_key="platforms",
            )
        ),
        probatio.Required(SECTION_ADDITIONAL_SETTINGS): section(
            probatio.Schema(
                {
                    probatio.Required(
                        CONF_API_ENDPOINT,
                        default=DEFAULT_API_ENDPOINT,
                    ): TextSelector(
                        config=TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                    probatio.Optional(CONF_PROXY_URL): TextSelector(
                        config=TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                },
            ),
            {"collapsed": True},
        ),
    }
)
STEP_REAUTH_DATA_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD,
                autocomplete="current-password",
            )
        )
    }
)
STEP_WEBHOOKS_DATA_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Optional(CONF_URL): TextSelector(
            config=TextSelectorConfig(type=TextSelectorType.URL)
        ),
        probatio.Required(CONF_TRUSTED_NETWORKS): probatio.Coerce(str),
    }
)
SUBENTRY_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Required(CONF_CHAT_ID): probatio.Coerce(int),
        probatio.Optional(CONF_MESSAGE_THREAD_ID): probatio.Any(
            None, probatio.All(probatio.Coerce(int), probatio.Range(min=1))
        ),
    }
)
OPTIONS_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Required(
            ATTR_PARSER,
        ): SelectSelector(
            SelectSelectorConfig(
                options=[
                    TelegramBotParseMode.MARKDOWN,
                    TelegramBotParseMode.MARKDOWN_V2,
                    TelegramBotParseMode.HTML,
                    TelegramBotParseMode.PLAIN_TEXT,
                ],
                translation_key="parse_mode",
            )
        ),
    }
)


class OptionsFlowHandler(OptionsFlow):
    """Options flow."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""

        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA,
                self.config_entry.options,
            ),
        )


class TelegramBotConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Telegram."""

    VERSION = 1
    MINOR_VERSION = 4

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: TelegramBotConfigEntry,
    ) -> OptionsFlowHandler:
        """Create the options flow."""
        return OptionsFlowHandler()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: TelegramBotConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {SUBENTRY_TYPE_ALLOWED_CHAT_IDS: AllowedChatIdsSubEntryFlowHandler}

    def __init__(self) -> None:
        """Create instance of the config flow."""
        super().__init__()
        self._bot: GuardedBot | None = None
        self._bot_name = "Unknown bot"

        # for passing data between steps
        self._step_user_data: dict[str, Any] = {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow to create a new config entry for a Telegram bot."""

        description_placeholders: dict[str, str] = DESCRIPTION_PLACEHOLDERS.copy()
        if not user_input:
            return self.async_show_form(
                step_id="user",
                data_schema=STEP_USER_DATA_SCHEMA,
                description_placeholders=description_placeholders,
            )

        # prevent duplicates
        await self.async_set_unique_id(user_input[CONF_API_KEY])
        self._abort_if_unique_id_configured()

        # validate connection to Telegram API
        errors: dict[str, str] = {}
        user_input[CONF_API_ENDPOINT] = user_input[SECTION_ADDITIONAL_SETTINGS][
            CONF_API_ENDPOINT
        ]
        user_input[CONF_PROXY_URL] = user_input[SECTION_ADDITIONAL_SETTINGS].get(
            CONF_PROXY_URL
        )
        bot_name = await self._validate_bot(
            user_input, errors, description_placeholders
        )

        if errors:
            return self.async_show_form(
                step_id="user",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_USER_DATA_SCHEMA, user_input
                ),
                errors=errors,
                description_placeholders=description_placeholders,
            )

        if user_input[CONF_PLATFORM] != PLATFORM_WEBHOOKS:
            await self._shutdown_bot()

            return self.async_create_entry(
                title=bot_name,
                data={
                    CONF_PLATFORM: user_input[CONF_PLATFORM],
                    CONF_API_ENDPOINT: user_input[CONF_API_ENDPOINT],
                    CONF_API_KEY: user_input[CONF_API_KEY],
                    CONF_PROXY_URL: user_input[CONF_PROXY_URL],
                },
                options={ATTR_PARSER: TelegramBotParseMode.MARKDOWN},
                description_placeholders=description_placeholders,
            )

        self._bot_name = bot_name
        self._step_user_data.update(user_input)

        return await self.async_step_webhooks()

    async def _shutdown_bot(self) -> None:
        """Shutdown the bot if it exists."""
        if self._bot:
            await self._bot.shutdown()

    async def _validate_bot(
        self,
        user_input: dict[str, Any],
        errors: dict[str, str],
        placeholders: dict[str, str],
    ) -> str:
        try:
            bot = await self.hass.async_add_executor_job(
                initialize_bot, self.hass, MappingProxyType(user_input)
            )
            self._bot = bot

            user = await bot.get_me()
        except InvalidToken as err:
            _LOGGER.warning("Invalid API token")
            errors["base"] = "invalid_api_key"
            placeholders[ERROR_MESSAGE] = str(err)
            return "Unknown bot"
        except ValueError as err:
            _LOGGER.warning("Invalid proxy")
            errors["base"] = "invalid_proxy_url"
            placeholders["proxy_url_error"] = str(err)
            placeholders[ERROR_MESSAGE] = str(err)
            return "Unknown bot"
        except TelegramError as err:
            errors["base"] = "telegram_error"
            placeholders[ERROR_MESSAGE] = str(err)
            return "Unknown bot"
        else:
            return user.full_name

    async def async_step_webhooks(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle config flow for webhook Telegram bot."""

        if not user_input:
            default_trusted_networks = ",".join(
                [str(network) for network in DEFAULT_TRUSTED_NETWORKS]
            )

            if self.source == SOURCE_RECONFIGURE:
                suggested_values = dict(self._get_reconfigure_entry().data)
                if CONF_TRUSTED_NETWORKS not in self._get_reconfigure_entry().data:
                    suggested_values[CONF_TRUSTED_NETWORKS] = default_trusted_networks

                return self.async_show_form(
                    step_id="webhooks",
                    data_schema=self.add_suggested_values_to_schema(
                        STEP_WEBHOOKS_DATA_SCHEMA,
                        suggested_values,
                    ),
                )

            return self.async_show_form(
                step_id="webhooks",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_WEBHOOKS_DATA_SCHEMA,
                    {
                        CONF_TRUSTED_NETWORKS: default_trusted_networks,
                    },
                ),
            )

        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {}
        self._validate_webhooks(user_input, errors, description_placeholders)
        if errors:
            return self.async_show_form(
                step_id="webhooks",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_WEBHOOKS_DATA_SCHEMA,
                    user_input,
                ),
                errors=errors,
                description_placeholders=description_placeholders,
            )

        await self._shutdown_bot()

        if self.source == SOURCE_RECONFIGURE:
            user_input.update(self._step_user_data)
            return self.async_update_and_abort(
                self._get_reconfigure_entry(),
                unique_id=self.unique_id,
                title=self._bot_name,
                data_updates=user_input,
            )

        return self.async_create_entry(
            title=self._bot_name,
            data={
                CONF_PLATFORM: self._step_user_data[CONF_PLATFORM],
                CONF_API_KEY: self._step_user_data[CONF_API_KEY],
                CONF_API_ENDPOINT: self._step_user_data[SECTION_ADDITIONAL_SETTINGS][
                    CONF_API_ENDPOINT
                ],
                CONF_PROXY_URL: self._step_user_data[SECTION_ADDITIONAL_SETTINGS].get(
                    CONF_PROXY_URL
                ),
                CONF_URL: user_input.get(CONF_URL),
                CONF_TRUSTED_NETWORKS: user_input[CONF_TRUSTED_NETWORKS],
            },
            options={
                ATTR_PARSER: self._step_user_data.get(
                    ATTR_PARSER, TelegramBotParseMode.MARKDOWN
                )
            },
            description_placeholders=description_placeholders,
        )

    def _validate_webhooks(
        self,
        user_input: dict[str, Any],
        errors: dict[str, str],
        description_placeholders: dict[str, str],
    ) -> None:
        # validate URL
        url: str | None = user_input.get(CONF_URL)
        if url is None:
            try:
                get_url(self.hass, require_ssl=True, allow_internal=False)
            except NoURLAvailableError:
                errors["base"] = "no_url_available"
                description_placeholders[ERROR_MESSAGE] = (
                    "URL is required since you have not"
                    " configured an external URL"
                    " in Home Assistant"
                )
                return
        elif (
            not url.startswith("https")
            and self._step_user_data[CONF_API_ENDPOINT] == DEFAULT_API_ENDPOINT
        ):
            errors["base"] = "invalid_url"
            description_placeholders[ERROR_MESSAGE] = "URL must start with https"
            return

        # validate trusted networks
        csv_trusted_networks: list[str] = []
        formatted_trusted_networks: str = (
            user_input[CONF_TRUSTED_NETWORKS].lstrip("[").rstrip("]")
        )
        for trusted_network in cv.ensure_list_csv(formatted_trusted_networks):
            formatted_trusted_network: str = trusted_network.strip("'")
            try:
                IPv4Network(formatted_trusted_network)
            except (AddressValueError, ValueError) as err:
                errors["base"] = "invalid_trusted_networks"
                description_placeholders[ERROR_MESSAGE] = str(err)
                return
            else:
                csv_trusted_networks.append(formatted_trusted_network)
        user_input[CONF_TRUSTED_NETWORKS] = csv_trusted_networks

        return

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure Telegram bot."""

        api_key: str = self._get_reconfigure_entry().data[CONF_API_KEY]
        await self.async_set_unique_id(api_key)
        # Entries reauthenticated before the unique ID followed the API key still
        # have an outdated unique ID. It is corrected when the entry is updated.
        self._async_abort_entries_match({CONF_API_KEY: api_key})

        if not user_input:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_RECONFIGURE_USER_DATA_SCHEMA,
                    {
                        **self._get_reconfigure_entry().data,
                        SECTION_ADDITIONAL_SETTINGS: {
                            CONF_API_ENDPOINT: self._get_reconfigure_entry().data[
                                CONF_API_ENDPOINT
                            ],
                            CONF_PROXY_URL: self._get_reconfigure_entry().data.get(
                                CONF_PROXY_URL
                            ),
                        },
                    },
                ),
                description_placeholders=DESCRIPTION_PLACEHOLDERS,
            )
        user_input[CONF_PROXY_URL] = user_input[SECTION_ADDITIONAL_SETTINGS].get(
            CONF_PROXY_URL
        )

        user_input[CONF_API_ENDPOINT] = user_input[SECTION_ADDITIONAL_SETTINGS][
            CONF_API_ENDPOINT
        ]

        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = DESCRIPTION_PLACEHOLDERS.copy()

        user_input[CONF_API_KEY] = api_key
        bot_name = await self._validate_bot(
            user_input, errors, description_placeholders
        )
        self._bot_name = bot_name

        existing_api_endpoint: str = self._get_reconfigure_entry().data[
            CONF_API_ENDPOINT
        ]
        if (
            self._get_reconfigure_entry().state is ConfigEntryState.LOADED
            and user_input[CONF_API_ENDPOINT] != DEFAULT_API_ENDPOINT
            and existing_api_endpoint == DEFAULT_API_ENDPOINT
        ):
            # logout existing bot from the official Telegram bot API
            # logout is only used when changing the API
            # endpoint from official to a custom one
            # there is a 10-minute lockout period after
            # logout so we only logout if necessary
            service: TelegramNotificationService = (
                self._get_reconfigure_entry().runtime_data
            )
            try:
                is_logged_out = await service.bot.log_out()
            except TelegramError as err:
                errors["base"] = "telegram_error"
                description_placeholders[ERROR_MESSAGE] = str(err)
            else:
                _LOGGER.info(
                    "[%s %s] Logged out: %s",
                    service.bot.username,
                    service.bot.id,
                    is_logged_out,
                )
                if not is_logged_out:
                    errors["base"] = "bot_logout_failed"

        if errors:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_RECONFIGURE_USER_DATA_SCHEMA,
                    {
                        **user_input,
                        SECTION_ADDITIONAL_SETTINGS: {
                            CONF_API_ENDPOINT: user_input[CONF_API_ENDPOINT],
                            CONF_PROXY_URL: user_input.get(CONF_PROXY_URL),
                        },
                    },
                ),
                errors=errors,
                description_placeholders=description_placeholders,
            )

        if user_input[CONF_PLATFORM] != PLATFORM_WEBHOOKS:
            await self._shutdown_bot()

            return self.async_update_and_abort(
                self._get_reconfigure_entry(),
                unique_id=self.unique_id,
                title=bot_name,
                data_updates=user_input,
            )

        self._step_user_data.update(user_input)
        return await self.async_step_webhooks()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Reauth step."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reauth confirm step."""
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_REAUTH_DATA_SCHEMA, self._get_reauth_entry().data
                ),
            )

        self._async_abort_entries_match({CONF_API_KEY: user_input[CONF_API_KEY]})

        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {}

        updated_data = {**self._get_reauth_entry().data}
        updated_data[CONF_API_KEY] = user_input[CONF_API_KEY]
        bot_name = await self._validate_bot(
            updated_data, errors, description_placeholders
        )
        await self._shutdown_bot()

        if errors:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=self.add_suggested_values_to_schema(
                    STEP_REAUTH_DATA_SCHEMA, self._get_reauth_entry().data
                ),
                errors=errors,
                description_placeholders=description_placeholders,
            )

        reauth_entry = self._get_reauth_entry()
        # The update listener reloads a loaded entry whose data changed. An entry
        # that failed to set up has no update listener.
        reload = reauth_entry.state is not ConfigEntryState.LOADED
        result = self.async_update_and_abort(
            reauth_entry,
            unique_id=updated_data[CONF_API_KEY],
            title=bot_name,
            data_updates=updated_data,
        )
        # The reload starts right away, so it must follow the update.
        if reload:
            self.hass.config_entries.async_schedule_reload(reauth_entry.entry_id)
        return result


class AllowedChatIdsSubEntryFlowHandler(ConfigSubentryFlow):
    """Handle a subentry flow for creating chat ID."""

    async def _async_validate_chat(
        self,
        user_input: dict[str, Any],
        errors: dict[str, str],
        description_placeholders: dict[str, str],
    ) -> ChatFullInfo | None:
        """Validate the chat ID and return chat information."""
        config_entry: TelegramBotConfigEntry = self._get_entry()
        bot = config_entry.runtime_data.bot

        chat_id: int = user_input[CONF_CHAT_ID]
        try:
            return await bot.get_chat(chat_id)
        except BadRequest:
            errors["base"] = "chat_not_found"
        except TelegramError as err:
            errors["base"] = "telegram_error"
            description_placeholders[ERROR_MESSAGE] = str(err)
        return None

    def _entry_data(self, user_input: dict[str, Any]) -> dict[str, int]:
        """Return subentry data."""
        data = {CONF_CHAT_ID: user_input[CONF_CHAT_ID]}
        if (message_thread_id := user_input.get(CONF_MESSAGE_THREAD_ID)) is not None:
            data[CONF_MESSAGE_THREAD_ID] = message_thread_id
        return data

    def _unique_id(self, user_input: dict[str, Any]) -> str:
        """Return subentry unique ID."""
        chat_id = user_input[CONF_CHAT_ID]
        if (message_thread_id := user_input.get(CONF_MESSAGE_THREAD_ID)) is None:
            return str(chat_id)
        return f"{chat_id}:{message_thread_id}"

    def _title(self, chat_info: ChatFullInfo, user_input: dict[str, Any]) -> str:
        """Return subentry title."""
        title = chat_info.effective_name or str(user_input[CONF_CHAT_ID])
        if (message_thread_id := user_input.get(CONF_MESSAGE_THREAD_ID)) is not None:
            return f"{title} #{message_thread_id}"
        return title

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Create allowed chat ID."""

        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(
                reason="entry_not_loaded",
                description_placeholders={"telegram_bot": self._get_entry().title},
            )

        errors: dict[str, str] = {}
        description_placeholders = SUBENTRY_DESCRIPTION_PLACEHOLDERS.copy()

        if user_input is not None:
            if (
                chat_info := await self._async_validate_chat(
                    user_input, errors, description_placeholders
                )
            ) is not None:
                return self.async_create_entry(
                    title=self._title(chat_info, user_input),
                    data=self._entry_data(user_input),
                    unique_id=self._unique_id(user_input),
                )

        service: TelegramNotificationService = self._get_entry().runtime_data
        description_placeholders["bot_username"] = f"@{service.bot.username}"
        description_placeholders["bot_url"] = f"https://t.me/{service.bot.username}"

        # suggest chat id based on the most recent chat
        suggested_values = {}
        description_placeholders["most_recent_chat"] = "Not available"
        try:
            most_recent_chat = await _get_most_recent_chat(service)
        except TelegramError as err:
            _LOGGER.warning("Error occurred while fetching recent chat: %s", err)
            most_recent_chat = None
        if most_recent_chat is not None:
            suggested_values[CONF_CHAT_ID] = most_recent_chat[0]

            description_placeholders["most_recent_chat"] = (
                f"{most_recent_chat[1]} ({most_recent_chat[0]})"
                if most_recent_chat[1]
                else str(most_recent_chat[0])
            )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                SUBENTRY_SCHEMA,
                suggested_values,
            ),
            description_placeholders=description_placeholders,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure allowed chat ID."""

        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(
                reason="entry_not_loaded",
                description_placeholders={"telegram_bot": self._get_entry().title},
            )

        errors: dict[str, str] = {}
        description_placeholders = SUBENTRY_DESCRIPTION_PLACEHOLDERS.copy()

        if user_input is not None:
            if (
                chat_info := await self._async_validate_chat(
                    user_input, errors, description_placeholders
                )
            ) is not None:
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    title=self._title(chat_info, user_input),
                    data=self._entry_data(user_input),
                    unique_id=self._unique_id(user_input),
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                SUBENTRY_SCHEMA,
                user_input or self._get_reconfigure_subentry().data,
            ),
            description_placeholders=description_placeholders,
            errors=errors,
        )


async def _get_most_recent_chat(
    service: TelegramNotificationService,
) -> tuple[int, str | None] | None:
    """Get the most recent chat ID and name.

    For broadcast bot, this is retrieved using
    get_updates() to find the most recent message received.
    For polling or webhook bot, this is retrieved from
    the runtime data which is updated whenever a
    message is received.
    """

    if service.app is not None:
        # this is either polling or webhook bot

        if service.app.most_recent_chat_id is None:
            return None

        chat = await service.bot.get_chat(service.app.most_recent_chat_id)
        return (service.app.most_recent_chat_id, chat.effective_name)

    # broadcast bot
    updates = await service.bot.get_updates(offset=0)
    if updates:
        last_update = updates[-1]
        if last_update.effective_chat:
            chat_name = last_update.effective_chat.effective_name
            return (
                last_update.effective_chat.id,
                chat_name,
            )

    return None
