"""Config flow for OpenAI Conversation integration."""

from collections.abc import Mapping
import json
import logging
from typing import Any, override

from chatgpt_plan_auth import (
    AuthorizationRequest,
    ChatGPTCredentials,
    ChatGPTPlanAuthError,
    ChatGPTPlanAuthFatalError,
)
import openai
import probatio

from homeassistant import data_entry_flow
from homeassistant.components.zone import ENTITY_ID_HOME
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LLM_HASS_API,
    CONF_NAME,
    CONF_PROMPT,
    CONF_URL,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.helpers.field_visibility import FieldCondition
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.typing import VolDictType

from . import OpenAIConfigEntry, async_api_key_client
from .chatgpt import (
    async_authorization_request,
    async_chatgpt_client,
    async_chatgpt_models,
    async_sign_in,
    is_auth_error,
    uses_chatgpt,
)
from .const import (
    CONF_CHAT_MODEL,
    CONF_CODE_INTERPRETER,
    CONF_IMAGE_MODEL,
    CONF_MAX_TOKENS,
    CONF_PRO_MODE,
    CONF_REASONING_EFFORT,
    CONF_REASONING_SUMMARY,
    CONF_RECOMMENDED,
    CONF_SERVICE_TIER,
    CONF_STORE_RESPONSES,
    CONF_TEMPERATURE,
    CONF_TOP_P,
    CONF_TTS_SPEED,
    CONF_VERBOSITY,
    CONF_WEB_SEARCH,
    CONF_WEB_SEARCH_CITY,
    CONF_WEB_SEARCH_CONTEXT_SIZE,
    CONF_WEB_SEARCH_COUNTRY,
    CONF_WEB_SEARCH_INLINE_CITATIONS,
    CONF_WEB_SEARCH_REGION,
    CONF_WEB_SEARCH_TIMEZONE,
    CONF_WEB_SEARCH_USER_LOCATION,
    DEFAULT_AI_TASK_NAME,
    DEFAULT_CONVERSATION_NAME,
    DEFAULT_EVALUATION_NAME,
    DEFAULT_STT_NAME,
    DEFAULT_STT_PROMPT,
    DEFAULT_TTS_NAME,
    DOMAIN,
    RECOMMENDED_AI_TASK_OPTIONS,
    RECOMMENDED_CHAT_MODEL,
    RECOMMENDED_CODE_INTERPRETER,
    RECOMMENDED_CONVERSATION_OPTIONS,
    RECOMMENDED_DECISION_MODEL,
    RECOMMENDED_EVALUATION_OPTIONS,
    RECOMMENDED_IMAGE_MODEL,
    RECOMMENDED_MAX_TOKENS,
    RECOMMENDED_PRO_MODE,
    RECOMMENDED_REASONING_SUMMARY,
    RECOMMENDED_SERVICE_TIER,
    RECOMMENDED_STORE_RESPONSES,
    RECOMMENDED_STT_MODEL,
    RECOMMENDED_STT_OPTIONS,
    RECOMMENDED_TEMPERATURE,
    RECOMMENDED_TOP_P,
    RECOMMENDED_TTS_OPTIONS,
    RECOMMENDED_TTS_SPEED,
    RECOMMENDED_VERBOSITY,
    RECOMMENDED_WEB_SEARCH,
    RECOMMENDED_WEB_SEARCH_CONTEXT_SIZE,
    RECOMMENDED_WEB_SEARCH_INLINE_CITATIONS,
    RECOMMENDED_WEB_SEARCH_USER_LOCATION,
    UNSUPPORTED_MODELS,
)
from .model_options import ModelCapabilities

_LOGGER = logging.getLogger(__name__)

STEP_API_KEY_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
    }
)


_LLM_SUBENTRIES: dict[str, tuple[str, dict[str, Any]]] = {
    "conversation": (DEFAULT_CONVERSATION_NAME, RECOMMENDED_CONVERSATION_OPTIONS),
    "ai_task_data": (DEFAULT_AI_TASK_NAME, RECOMMENDED_AI_TASK_OPTIONS),
}
_API_KEY_SUBENTRIES: dict[str, tuple[str, dict[str, Any]]] = {
    **_LLM_SUBENTRIES,
    "ai_task_evaluate": (DEFAULT_EVALUATION_NAME, RECOMMENDED_EVALUATION_OPTIONS),
    "stt": (DEFAULT_STT_NAME, RECOMMENDED_STT_OPTIONS),
    "tts": (DEFAULT_TTS_NAME, RECOMMENDED_TTS_OPTIONS),
}


def _default_subentries(plan_model: str | None = None) -> list[ConfigSubentryData]:
    """Create the services available with the selected credentials."""
    defaults = _LLM_SUBENTRIES if plan_model is not None else _API_KEY_SUBENTRIES
    overrides = {CONF_CHAT_MODEL: plan_model} if plan_model is not None else {}
    return [
        ConfigSubentryData(
            subentry_type=key, title=title, data=options | overrides, unique_id=None
        )
        for key, (title, options) in defaults.items()
    ]


async def _async_model_selector(
    hass: HomeAssistant,
    client: openai.AsyncOpenAI,
    *,
    entry: OpenAIConfigEntry | None = None,
    current: str | None = None,
) -> tuple[str, SelectSelector]:
    """Offer the current plan catalog and select an available model."""
    try:
        models = await async_chatgpt_models(client)
    except (openai.OpenAIError, ChatGPTPlanAuthError) as err:
        if not is_auth_error(err):
            raise data_entry_flow.AbortFlow("catalog_unavailable") from err
        if entry is not None:
            entry.async_start_reauth(hass)
        raise data_entry_flow.AbortFlow("invalid_auth") from err

    if current not in {model["value"] for model in models}:
        current = models[0]["value"]
    return current, SelectSelector(
        SelectSelectorConfig(options=models, mode=SelectSelectorMode.DROPDOWN)
    )


class OpenAIConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenAI Conversation."""

    VERSION = 2
    MINOR_VERSION = 8

    _existing_entry: OpenAIConfigEntry | None = None
    _authorization: AuthorizationRequest
    _credentials: ChatGPTCredentials

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        return self.async_show_menu(step_id="user", menu_options=["api_key", "chatgpt"])

    async def async_step_api_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a separately billed API key."""
        return await self._async_step_credentials(user_input, "api_key")

    async def async_step_chatgpt(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in using the callback from the device running the browser."""
        if user_input is None:
            return await self._async_show_chatgpt_form()

        try:
            credentials = await async_sign_in(
                self.hass, self._authorization, user_input[CONF_URL]
            )
        except ChatGPTPlanAuthFatalError:
            return await self._async_show_chatgpt_form("invalid_auth")
        except ChatGPTPlanAuthError:
            return await self._async_show_chatgpt_form("cannot_connect")

        await self.async_set_unique_id(credentials.unique_id)
        if self._existing_entry is not None:
            self._abort_if_unique_id_mismatch()
            return self._update_credentials(
                self._existing_entry, credentials.as_entry_data()
            )

        self._abort_if_unique_id_configured()
        self._credentials = credentials
        return await self.async_step_chatgpt_model()

    async def _async_show_chatgpt_form(
        self, error: str | None = None
    ) -> ConfigFlowResult:
        """Start a fresh authorization attempt, including after an invalid callback."""
        self._authorization = await async_authorization_request(
            self.hass, self._existing_entry
        )
        return self.async_show_form(
            step_id="chatgpt",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_URL)): str}
            ),
            description_placeholders={
                "authorization_url": self._authorization.url,
                "redirect_prefix": "http://127.0.0.1",
            },
            errors={"base": error} if error else {},
        )

    async def async_step_chatgpt_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose an initial model from the account's catalog."""
        if user_input is not None:
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title="ChatGPT plan",
                data=self._credentials.as_entry_data(),
                subentries=_default_subentries(user_input[CONF_CHAT_MODEL]),
            )

        client, auth = await async_chatgpt_client(self.hass, self._credentials)
        model, selector = await _async_model_selector(self.hass, client)
        self._credentials = auth.credentials
        return self.async_show_form(
            step_id="chatgpt_model",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_CHAT_MODEL, default=model): selector}
            ),
        )

    async def _async_step_credentials(
        self, user_input: dict[str, Any] | None, step_id: str
    ) -> ConfigFlowResult:
        """Keep reauthentication and reconfiguration on the original billing method."""
        entry = self._existing_entry
        if entry is not None and uses_chatgpt(entry):
            return await self.async_step_chatgpt()

        if user_input is None:
            return self._show_api_key_form(step_id)

        self._async_abort_entries_match(user_input)
        try:
            await async_api_key_client(self.hass, user_input[CONF_API_KEY])
        except openai.APIConnectionError:
            return self._show_api_key_form(step_id, user_input, "cannot_connect")
        except openai.AuthenticationError:
            return self._show_api_key_form(step_id, user_input, "invalid_auth")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self._show_api_key_form(step_id, user_input, "unknown")

        if entry is not None:
            return self._update_credentials(entry, entry.data | user_input)
        return self.async_create_entry(
            title="ChatGPT", data=user_input, subentries=_default_subentries()
        )

    def _show_api_key_form(
        self,
        step_id: str,
        user_input: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> ConfigFlowResult:
        """Show the API key form for the current step."""
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                STEP_API_KEY_SCHEMA, user_input
            ),
            errors={"base": error} if error else {},
            description_placeholders={
                "instructions_url": "https://www.home-assistant.io/integrations/openai_conversation/#prerequisites",
            },
        )

    def _update_credentials(
        self, entry: OpenAIConfigEntry, data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Let the loaded entry handle its reload after credentials change."""
        if entry.update_listeners:
            return self.async_update_and_abort(entry, data=data)
        return self.async_update_reload_and_abort(entry, data=data)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        self._existing_entry = self._get_reauth_entry()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        return await self._async_step_credentials(user_input, "reauth_confirm")

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure credentials without changing the billing method."""
        self._existing_entry = self._get_reconfigure_entry()
        return await self._async_step_credentials(user_input, "reconfigure")

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: OpenAIConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        services = (
            _LLM_SUBENTRIES if uses_chatgpt(config_entry) else _API_KEY_SUBENTRIES
        )
        return dict.fromkeys(services, OpenAISubentryFlowHandler)


class OpenAISubentryFlowHandler(ConfigSubentryFlow):
    """Flow for managing OpenAI subentries."""

    options: dict[str, Any]

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == SOURCE_USER

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a subentry."""
        _, defaults = _API_KEY_SUBENTRIES[self._subentry_type]
        self.options = defaults.copy()
        return await self.async_step_init()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of a subentry."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init()

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage initial options."""
        entry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        if user_input is None:
            return await self._async_show_init_form(entry)

        if self._subentry_type not in _LLM_SUBENTRIES:
            return self._save_subentry(self.options | user_input)

        if user_input.get(CONF_LLM_HASS_API) is None:
            user_input.pop(CONF_LLM_HASS_API, None)
            self.options.pop(CONF_LLM_HASS_API, None)

        if user_input.get(CONF_RECOMMENDED):
            return self._save_subentry(user_input)

        self.options.update(user_input)
        if user_input.get(CONF_CHAT_MODEL) in UNSUPPORTED_MODELS:
            return await self._async_show_init_form(
                entry, errors={CONF_CHAT_MODEL: "model_not_supported"}
            )

        return await self.async_step_model()

    async def _async_show_init_form(
        self, entry: OpenAIConfigEntry, *, errors: dict[str, str] | None = None
    ) -> SubentryFlowResult:
        """Show the settings available for this account."""
        options = self.options
        step_schema: VolDictType = {}

        if self._is_new:
            default_name, _ = _API_KEY_SUBENTRIES[self._subentry_type]
            step_schema[probatio.Required(CONF_NAME, default=default_name)] = str

        if self._subentry_type == "conversation":
            self._add_conversation_settings(step_schema)

        if self._subentry_type not in _LLM_SUBENTRIES:
            step_schema.update(self._service_settings())
        elif uses_chatgpt(entry):
            model, selector = await _async_model_selector(
                self.hass,
                entry.runtime_data,
                entry=entry,
                current=options.get(CONF_CHAT_MODEL),
            )
            options[CONF_CHAT_MODEL] = model
            step_schema[probatio.Required(CONF_CHAT_MODEL)] = selector
        else:
            self._add_api_settings(step_schema)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(step_schema), options
            ),
            errors=errors or {},
        )

    def _service_settings(self) -> VolDictType:
        """Return the single-step settings for evaluation and speech services."""
        if self._subentry_type == "ai_task_evaluate":
            return {
                probatio.Required(CONF_CHAT_MODEL): SelectSelector(
                    SelectSelectorConfig(
                        options=[RECOMMENDED_DECISION_MODEL],
                        mode=SelectSelectorMode.DROPDOWN,
                        custom_value=True,
                    )
                )
            }

        prompt = TextSelector(
            TextSelectorConfig(multiline=True, type=TextSelectorType.TEXT)
        )
        if self._subentry_type == "tts":
            return {
                probatio.Optional(CONF_PROMPT): prompt,
                probatio.Optional(
                    CONF_TTS_SPEED, default=RECOMMENDED_TTS_SPEED
                ): NumberSelector(NumberSelectorConfig(min=0.25, max=4.0, step=0.01)),
            }

        return {
            probatio.Optional(
                CONF_PROMPT,
                description={
                    "suggested_value": self.options.get(CONF_PROMPT, DEFAULT_STT_PROMPT)
                },
            ): prompt,
            probatio.Optional(
                CONF_CHAT_MODEL, default=RECOMMENDED_STT_MODEL
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        "gpt-transcribe",
                        "gpt-4o-transcribe",
                        "gpt-4o-mini-transcribe",
                        "whisper-1",
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=True,
                )
            ),
        }

    def _add_conversation_settings(self, step_schema: VolDictType) -> None:
        """Add the prompt and available Home Assistant tools."""
        apis = llm.async_get_apis(self.hass)
        suggested = self.options.get(CONF_LLM_HASS_API)
        if isinstance(suggested, str):
            suggested = [suggested]
        if suggested:
            valid_apis = {api.id for api in apis}
            self.options[CONF_LLM_HASS_API] = [
                api for api in suggested if api in valid_apis
            ]

        step_schema[
            probatio.Optional(
                CONF_PROMPT,
                description={
                    "suggested_value": self.options.get(
                        CONF_PROMPT, llm.DEFAULT_INSTRUCTIONS_PROMPT
                    )
                },
            )
        ] = TemplateSelector()
        step_schema[probatio.Optional(CONF_LLM_HASS_API)] = SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(label=api.name, value=api.id) for api in apis
                ],
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        )

    def _add_api_settings(self, step_schema: VolDictType) -> None:
        """Add the advanced settings available with API billing."""
        options = self.options
        step_schema[
            probatio.Required(
                CONF_RECOMMENDED, default=options.get(CONF_RECOMMENDED, False)
            )
        ] = bool

        not_recommended: FieldCondition = {
            "field": CONF_RECOMMENDED,
            "value": False,
        }
        step_schema.update(
            {
                data_entry_flow.Optional(
                    CONF_CHAT_MODEL,
                    default=RECOMMENDED_CHAT_MODEL,
                    visible=not_recommended,
                ): str,
                data_entry_flow.Optional(
                    CONF_MAX_TOKENS,
                    default=RECOMMENDED_MAX_TOKENS,
                    visible=not_recommended,
                ): int,
                data_entry_flow.Optional(
                    CONF_TOP_P,
                    default=RECOMMENDED_TOP_P,
                    visible=not_recommended,
                ): NumberSelector(NumberSelectorConfig(min=0, max=1, step=0.05)),
                data_entry_flow.Optional(
                    CONF_TEMPERATURE,
                    default=RECOMMENDED_TEMPERATURE,
                    visible=not_recommended,
                ): NumberSelector(NumberSelectorConfig(min=0, max=2, step=0.05)),
                data_entry_flow.Optional(
                    CONF_STORE_RESPONSES,
                    default=RECOMMENDED_STORE_RESPONSES,
                    visible=not_recommended,
                ): bool,
            }
        )

    async def async_step_model(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Validate the model options before looking up location or saving."""
        if user_input is None:
            return self._show_model_form()

        self.options.update(user_input)
        errors: dict[str, str] = {}
        minimal = user_input.get(CONF_REASONING_EFFORT) == "minimal"
        if minimal and user_input.get(CONF_WEB_SEARCH):
            errors[CONF_WEB_SEARCH] = "web_search_minimal_reasoning"
        if minimal and user_input.get(CONF_CODE_INTERPRETER):
            errors[CONF_CODE_INTERPRETER] = "code_interpreter_minimal_reasoning"
        if errors:
            return self._show_model_form(errors)

        for key in (
            CONF_WEB_SEARCH_CITY,
            CONF_WEB_SEARCH_REGION,
            CONF_WEB_SEARCH_COUNTRY,
            CONF_WEB_SEARCH_TIMEZONE,
        ):
            self.options.pop(key, None)
        if user_input.get(CONF_WEB_SEARCH) and user_input.get(
            CONF_WEB_SEARCH_USER_LOCATION
        ):
            self.options.update(await self._get_location_data())
        return self._save_subentry(self.options)

    def _show_model_form(
        self, errors: dict[str, str] | None = None
    ) -> SubentryFlowResult:
        """Show only settings supported by the selected model."""
        model = ModelCapabilities(
            self.options[CONF_CHAT_MODEL], chatgpt=uses_chatgpt(self._get_entry())
        )
        schema: VolDictType = {}

        def add_toggle(key: str, default: bool, supported: bool) -> None:
            if not supported:
                self.options.pop(key, None)
                return
            schema[probatio.Optional(key, default=default)] = bool

        def add_choice(key: str, default: str, choices: list[str]) -> None:
            if self.options.get(key) not in choices:
                self.options.pop(key, None)
            if not choices:
                return
            if key == CONF_REASONING_SUMMARY:
                default = self.options.get(key, default)
            schema[probatio.Optional(key, default=default)] = SelectSelector(
                SelectSelectorConfig(
                    options=choices,
                    translation_key=key,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )

        add_toggle(
            CONF_CODE_INTERPRETER,
            RECOMMENDED_CODE_INTERPRETER,
            model.supports_code_interpreter,
        )
        efforts = model.reasoning_efforts
        add_choice(
            CONF_REASONING_EFFORT,
            model.reasoning_effort(),
            efforts if len(efforts) > 1 else [],
        )
        add_toggle(CONF_PRO_MODE, RECOMMENDED_PRO_MODE, model.supports_pro_mode)
        add_choice(
            CONF_VERBOSITY,
            RECOMMENDED_VERBOSITY,
            ["low", "medium", "high"] if model.supports_verbosity else [],
        )
        add_choice(
            CONF_REASONING_SUMMARY,
            RECOMMENDED_REASONING_SUMMARY,
            model.reasoning_summaries,
        )
        add_choice(CONF_SERVICE_TIER, RECOMMENDED_SERVICE_TIER, model.service_tiers)
        web_search = model.supports_web_search
        add_toggle(CONF_WEB_SEARCH, RECOMMENDED_WEB_SEARCH, web_search)
        add_choice(
            CONF_WEB_SEARCH_CONTEXT_SIZE,
            RECOMMENDED_WEB_SEARCH_CONTEXT_SIZE,
            ["low", "medium", "high"] if web_search else [],
        )
        add_toggle(
            CONF_WEB_SEARCH_USER_LOCATION,
            RECOMMENDED_WEB_SEARCH_USER_LOCATION,
            web_search,
        )
        add_toggle(
            CONF_WEB_SEARCH_INLINE_CITATIONS,
            RECOMMENDED_WEB_SEARCH_INLINE_CITATIONS,
            web_search,
        )

        if self._subentry_type == "ai_task_data" and model.supports_images:
            schema[
                probatio.Optional(CONF_IMAGE_MODEL, default=RECOMMENDED_IMAGE_MODEL)
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=[
                        "gpt-image-2.6-sunburst",
                        "gpt-image-2.6-flare",
                        "gpt-image-2.5-sunburst",
                        "gpt-image-2.5-flare",
                        "gpt-image-2",
                        "gpt-image-1.5",
                        "gpt-image-1-mini",
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        else:
            self.options.pop(CONF_IMAGE_MODEL, None)

        return self.async_show_form(
            step_id="model",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema), self.options
            ),
            errors=errors or {},
        )

    def _save_subentry(self, data: dict[str, Any]) -> SubentryFlowResult:
        """Create or update a subentry with the selected settings."""
        if self._is_new:
            return self.async_create_entry(title=data.pop(CONF_NAME), data=data)
        return self.async_update_and_abort(
            self._get_entry(), self._get_reconfigure_subentry(), data=data
        )

    async def _get_location_data(self) -> dict[str, str]:
        """Get approximate location data of the user."""
        location_data: dict[str, str] = {}
        zone_home = self.hass.states.get(ENTITY_ID_HOME)
        entry = self._get_entry()
        if zone_home is not None and not uses_chatgpt(entry):
            client = entry.runtime_data
            location_schema = probatio.Schema(
                {
                    probatio.Optional(
                        CONF_WEB_SEARCH_CITY,
                        description=(
                            "Free text input for the city, e.g. `San Francisco`"
                        ),
                    ): str,
                    probatio.Optional(
                        CONF_WEB_SEARCH_REGION,
                        description="Free text input for the region, e.g. `California`",
                    ): str,
                }
            )
            response = await client.responses.create(
                model=RECOMMENDED_CHAT_MODEL,
                input=[
                    {
                        "role": "system",
                        "content": "Where are the following coordinates located: "
                        f"({zone_home.attributes[EntityStateAttribute.LATITUDE]},"
                        f" {zone_home.attributes[EntityStateAttribute.LONGITUDE]})?",
                    }
                ],
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "approximate_location",
                        "description": "Approximate location data of the user "
                        "for refined web search results",
                        "schema": probatio.to_openapi(
                            location_schema, openapi_version="3.1.0"
                        ),
                        "strict": False,
                    }
                },
                store=self.options.get(
                    CONF_STORE_RESPONSES, RECOMMENDED_STORE_RESPONSES
                ),
            )
            location_data = location_schema(json.loads(response.output_text) or {})

        if self.hass.config.country:
            location_data[CONF_WEB_SEARCH_COUNTRY] = self.hass.config.country
        location_data[CONF_WEB_SEARCH_TIMEZONE] = self.hass.config.time_zone

        _LOGGER.debug("Location data: %s", location_data)

        return location_data
