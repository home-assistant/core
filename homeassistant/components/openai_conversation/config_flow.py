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
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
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
from homeassistant.helpers.httpx_client import get_async_client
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

from . import OpenAIConfigEntry
from .chatgpt import (
    async_authorization_request,
    async_chatgpt_client,
    async_chatgpt_models,
    async_sign_in,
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
    RECOMMENDED_REASONING_EFFORT,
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
    SUPPORTED_FLEX_SERVICE_TIERS_MODELS,
    ULTRAFAST_SERVICE_TIERS_MODELS,
    UNSUPPORTED_CODE_INTERPRETER_MODELS,
    UNSUPPORTED_IMAGE_MODELS,
    UNSUPPORTED_MODELS,
    UNSUPPORTED_PRIORITY_SERVICE_TIERS_MODELS,
    UNSUPPORTED_WEB_SEARCH_MODELS,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
    }
)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> None:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.
    """
    client = openai.AsyncOpenAI(
        api_key=data[CONF_API_KEY],
        http_client=get_async_client(hass),
    )
    await client.models.list(timeout=10.0)


def _llm_subentries(model: str | None = None) -> list[ConfigSubentryData]:
    """Create the conversation and data task with the chosen model."""
    defaults = {CONF_CHAT_MODEL: model} if model else {}
    return [
        ConfigSubentryData(
            subentry_type="conversation",
            data={**RECOMMENDED_CONVERSATION_OPTIONS, **defaults},
            title=DEFAULT_CONVERSATION_NAME,
            unique_id=None,
        ),
        ConfigSubentryData(
            subentry_type="ai_task_data",
            data={**RECOMMENDED_AI_TASK_OPTIONS, **defaults},
            title=DEFAULT_AI_TASK_NAME,
            unique_id=None,
        ),
    ]


def _model_selector(models: list[SelectOptionDict]) -> SelectSelector:
    """Offer only models available to this account."""
    return SelectSelector(
        SelectSelectorConfig(options=models, mode=SelectSelectorMode.DROPDOWN)
    )


class OpenAIConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenAI Conversation."""

    VERSION = 2
    MINOR_VERSION = 8

    _chatgpt_entry: OpenAIConfigEntry | None = None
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
        return await self._async_step_api_key(user_input, "api_key")

    async def async_step_chatgpt(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in using the callback from the device running the browser."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                credentials = await async_sign_in(
                    self.hass, self._authorization, user_input[CONF_URL]
                )
            except ChatGPTPlanAuthFatalError:
                errors["base"] = "invalid_auth"
            except ChatGPTPlanAuthError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(credentials.unique_id)
                if self._chatgpt_entry is not None:
                    self._abort_if_unique_id_mismatch()
                    return self._update_credentials(
                        self._chatgpt_entry, credentials.as_entry_data()
                    )
                self._abort_if_unique_id_configured()
                self._credentials = credentials
                return await self.async_step_chatgpt_model()

        self._authorization = await async_authorization_request(
            self.hass, self._chatgpt_entry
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
            errors=errors,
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
                subentries=_llm_subentries(user_input[CONF_CHAT_MODEL]),
            )

        client, auth = async_chatgpt_client(self.hass, self._credentials)
        try:
            models = await async_chatgpt_models(client)
        except openai.AuthenticationError, ChatGPTPlanAuthFatalError:
            return self.async_abort(reason="invalid_auth")
        except openai.OpenAIError, ChatGPTPlanAuthError:
            return self.async_abort(reason="catalog_unavailable")
        self._credentials = auth.credentials
        return self.async_show_form(
            step_id="chatgpt_model",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_CHAT_MODEL, default=models[0]["value"]
                    ): _model_selector(models),
                }
            ),
        )

    async def _async_step_api_key(
        self, user_input: dict[str, Any] | None, step_id: str
    ) -> ConfigFlowResult:
        """Handle an API key form."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._async_abort_entries_match(user_input)
            try:
                await validate_input(self.hass, user_input)
            except openai.APIConnectionError:
                errors["base"] = "cannot_connect"
            except openai.AuthenticationError:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                if self.source in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
                    entry = (
                        self._get_reauth_entry()
                        if self.source == SOURCE_REAUTH
                        else self._get_reconfigure_entry()
                    )
                    return self._update_credentials(entry, entry.data | user_input)
                return self.async_create_entry(
                    title="ChatGPT",
                    data=user_input,
                    subentries=[
                        *_llm_subentries(),
                        {
                            "subentry_type": "ai_task_evaluate",
                            "data": RECOMMENDED_EVALUATION_OPTIONS,
                            "title": DEFAULT_EVALUATION_NAME,
                            "unique_id": None,
                        },
                        {
                            "subentry_type": "stt",
                            "data": RECOMMENDED_STT_OPTIONS,
                            "title": DEFAULT_STT_NAME,
                            "unique_id": None,
                        },
                        {
                            "subentry_type": "tts",
                            "data": RECOMMENDED_TTS_OPTIONS,
                            "title": DEFAULT_TTS_NAME,
                            "unique_id": None,
                        },
                    ],
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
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
        if uses_chatgpt(entry := self._get_reauth_entry()):
            self._chatgpt_entry = entry
            return await self.async_step_chatgpt()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        return await self._async_step_api_key(user_input, "reauth_confirm")

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure credentials without changing the billing method."""
        if uses_chatgpt(entry := self._get_reconfigure_entry()):
            self._chatgpt_entry = entry
            return await self.async_step_chatgpt()
        return await self._async_step_api_key(user_input, "reconfigure")

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: OpenAIConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        types: dict[str, type[ConfigSubentryFlow]] = {
            "conversation": OpenAISubentryFlowHandler,
            "ai_task_data": OpenAISubentryFlowHandler,
        }
        if not uses_chatgpt(config_entry):
            types.update(
                {
                    "ai_task_evaluate": OpenAISubentryEvaluationFlowHandler,
                    "stt": OpenAISubentrySTTFlowHandler,
                    "tts": OpenAISubentryTTSFlowHandler,
                }
            )
        return types


class OpenAISubentryFlowHandler(ConfigSubentryFlow):
    """Flow for managing OpenAI subentries."""

    options: dict[str, Any]

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == "user"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a subentry."""
        if self._subentry_type == "ai_task_data":
            self.options = RECOMMENDED_AI_TASK_OPTIONS.copy()
        else:
            self.options = RECOMMENDED_CONVERSATION_OPTIONS.copy()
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
        # abort if entry is not loaded
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        options = self.options
        errors: dict[str, str] = {}

        hass_apis: list[SelectOptionDict] = [
            SelectOptionDict(
                label=api.name,
                value=api.id,
            )
            for api in llm.async_get_apis(self.hass)
        ]
        if suggested_llm_apis := options.get(CONF_LLM_HASS_API):
            if isinstance(suggested_llm_apis, str):
                suggested_llm_apis = [suggested_llm_apis]
            valid_apis = {api.id for api in llm.async_get_apis(self.hass)}
            options[CONF_LLM_HASS_API] = [
                api for api in suggested_llm_apis if api in valid_apis
            ]

        step_schema: VolDictType = {}

        if self._is_new:
            if self._subentry_type == "ai_task_data":
                default_name = DEFAULT_AI_TASK_NAME
            else:
                default_name = DEFAULT_CONVERSATION_NAME
            step_schema[probatio.Required(CONF_NAME, default=default_name)] = str

        if self._subentry_type == "conversation":
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_PROMPT,
                        description={
                            "suggested_value": options.get(
                                CONF_PROMPT, llm.DEFAULT_INSTRUCTIONS_PROMPT
                            )
                        },
                    ): TemplateSelector(),
                    probatio.Optional(CONF_LLM_HASS_API): SelectSelector(
                        SelectSelectorConfig(
                            options=hass_apis,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                }
            )

        entry = self._get_entry()
        if uses_chatgpt(entry):
            if user_input is None:
                try:
                    models = await async_chatgpt_models(entry.runtime_data)
                except openai.AuthenticationError, ChatGPTPlanAuthFatalError:
                    entry.async_start_reauth(self.hass)
                    return self.async_abort(reason="invalid_auth")
                except openai.OpenAIError, ChatGPTPlanAuthError:
                    return self.async_abort(reason="catalog_unavailable")
                if options.get(CONF_CHAT_MODEL) not in {m["value"] for m in models}:
                    options[CONF_CHAT_MODEL] = models[0]["value"]
                step_schema[probatio.Required(CONF_CHAT_MODEL)] = _model_selector(
                    models
                )
        else:
            self._add_api_settings(step_schema)

        if user_input is not None:
            if user_input.get(CONF_LLM_HASS_API) is None:
                user_input.pop(CONF_LLM_HASS_API, None)

            if user_input.get(CONF_RECOMMENDED):
                if self._is_new:
                    return self.async_create_entry(
                        title=user_input.pop(CONF_NAME),
                        data=user_input,
                    )
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data=user_input,
                )

            if user_input.get(CONF_CHAT_MODEL) in UNSUPPORTED_MODELS:
                errors[CONF_CHAT_MODEL] = "model_not_supported"

            options.update(user_input)
            if CONF_LLM_HASS_API in options and CONF_LLM_HASS_API not in user_input:
                options.pop(CONF_LLM_HASS_API)
            if not errors:
                return await self.async_step_model()

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(step_schema), options
            ),
            errors=errors,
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
        """Manage model-specific options."""
        options = self.options
        errors: dict[str, str] = {}

        step_schema: VolDictType = {}

        model = options[CONF_CHAT_MODEL]
        plan = uses_chatgpt(self._get_entry())

        if not plan and not model.startswith(
            tuple(UNSUPPORTED_CODE_INTERPRETER_MODELS)
        ):
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_CODE_INTERPRETER,
                        default=RECOMMENDED_CODE_INTERPRETER,
                    ): bool,
                }
            )
        elif CONF_CODE_INTERPRETER in options:
            options.pop(CONF_CODE_INTERPRETER)

        reasoning_options = self._get_reasoning_options(model)
        if reasoning_options:
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_REASONING_EFFORT,
                        default=RECOMMENDED_REASONING_EFFORT,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=reasoning_options,
                            translation_key=CONF_REASONING_EFFORT,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            )
        if options.get(CONF_REASONING_EFFORT) not in reasoning_options:
            options.pop(CONF_REASONING_EFFORT, None)

        if (
            not plan
            and model.startswith(("gpt-5.6", "gpt-6"))
            and not model.startswith("gpt-6.3-astra")
        ):
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_PRO_MODE,
                        default=RECOMMENDED_PRO_MODE,
                    ): bool,
                }
            )
        elif CONF_PRO_MODE in options:
            options.pop(CONF_PRO_MODE)

        if model.startswith(("gpt-5", "gpt-6")):
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_VERBOSITY,
                        default=RECOMMENDED_VERBOSITY,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=["low", "medium", "high"],
                            translation_key=CONF_VERBOSITY,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            )
        elif CONF_VERBOSITY in options:
            options.pop(CONF_VERBOSITY)

        if model.startswith(("o", "gpt-5", "gpt-6")):
            reasoning_summary_options = ["off", "auto", "concise", "detailed"]
            if model.startswith("o"):
                reasoning_summary_options.remove("concise")
            stored_summary = options.get(
                CONF_REASONING_SUMMARY, RECOMMENDED_REASONING_SUMMARY
            )
            if stored_summary not in reasoning_summary_options:
                stored_summary = RECOMMENDED_REASONING_SUMMARY
                options[CONF_REASONING_SUMMARY] = stored_summary
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_REASONING_SUMMARY,
                        default=stored_summary,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=reasoning_summary_options,
                            translation_key=CONF_REASONING_SUMMARY,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            )
        elif CONF_REASONING_SUMMARY in options:
            options.pop(CONF_REASONING_SUMMARY)

        service_tiers = self._get_service_tiers(model)
        if not plan and service_tiers != ["auto", "default"]:
            step_schema[
                probatio.Optional(
                    CONF_SERVICE_TIER,
                    default=RECOMMENDED_SERVICE_TIER,
                )
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=service_tiers,
                    translation_key=CONF_SERVICE_TIER,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        else:
            options.pop(CONF_SERVICE_TIER, None)
        if options.get(CONF_SERVICE_TIER) not in service_tiers:
            options.pop(CONF_SERVICE_TIER, None)

        if not model.startswith(tuple(UNSUPPORTED_WEB_SEARCH_MODELS)):
            step_schema.update(
                {
                    probatio.Optional(
                        CONF_WEB_SEARCH,
                        default=RECOMMENDED_WEB_SEARCH,
                    ): bool,
                    probatio.Optional(
                        CONF_WEB_SEARCH_CONTEXT_SIZE,
                        default=RECOMMENDED_WEB_SEARCH_CONTEXT_SIZE,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=["low", "medium", "high"],
                            translation_key=CONF_WEB_SEARCH_CONTEXT_SIZE,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    probatio.Optional(
                        CONF_WEB_SEARCH_USER_LOCATION,
                        default=RECOMMENDED_WEB_SEARCH_USER_LOCATION,
                    ): bool,
                    probatio.Optional(
                        CONF_WEB_SEARCH_INLINE_CITATIONS,
                        default=RECOMMENDED_WEB_SEARCH_INLINE_CITATIONS,
                    ): bool,
                }
            )
        elif CONF_WEB_SEARCH in options:
            options = {
                k: v
                for k, v in options.items()
                if k
                not in (
                    CONF_WEB_SEARCH,
                    CONF_WEB_SEARCH_CONTEXT_SIZE,
                    CONF_WEB_SEARCH_USER_LOCATION,
                    CONF_WEB_SEARCH_CITY,
                    CONF_WEB_SEARCH_REGION,
                    CONF_WEB_SEARCH_COUNTRY,
                    CONF_WEB_SEARCH_TIMEZONE,
                    CONF_WEB_SEARCH_INLINE_CITATIONS,
                )
            }

        if (
            not plan
            and self._subentry_type == "ai_task_data"
            and not model.startswith(tuple(UNSUPPORTED_IMAGE_MODELS))
        ):
            step_schema[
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

        if user_input is not None:
            if user_input.get(CONF_WEB_SEARCH):
                if user_input.get(CONF_REASONING_EFFORT) == "minimal":
                    errors[CONF_WEB_SEARCH] = "web_search_minimal_reasoning"
                if user_input.get(CONF_WEB_SEARCH_USER_LOCATION) and not errors:
                    user_input.update(await self._get_location_data())
                else:
                    options.pop(CONF_WEB_SEARCH_CITY, None)
                    options.pop(CONF_WEB_SEARCH_REGION, None)
                    options.pop(CONF_WEB_SEARCH_COUNTRY, None)
                    options.pop(CONF_WEB_SEARCH_TIMEZONE, None)
            if (
                user_input.get(CONF_CODE_INTERPRETER)
                and user_input.get(CONF_REASONING_EFFORT) == "minimal"
            ):
                errors[CONF_CODE_INTERPRETER] = "code_interpreter_minimal_reasoning"

            options.update(user_input)
            if not errors:
                if self._is_new:
                    return self.async_create_entry(
                        title=options.pop(CONF_NAME),
                        data=options,
                    )
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data=options,
                )

        return self.async_show_form(
            step_id="model",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(step_schema), options
            ),
            errors=errors,
        )

    def _get_reasoning_options(self, model: str) -> list[str]:
        """Get reasoning effort options based on model."""
        if not model.startswith(("o", "gpt-5", "gpt-6")) or model.startswith(
            "gpt-5-pro"
        ):
            return []

        models_reasoning_map: dict[str | tuple[str, ...], list[str]] = {
            ("gpt-6-luna", "gpt-6.1-terra"): [
                "none",
                "low",
                "medium",
                "high",
                "xhigh",
                "max",
            ],
            "gpt-6": ["low", "medium", "high", "xhigh", "max"],
            "gpt-5.6": ["none", "low", "medium", "high", "xhigh", "max"],
            ("gpt-5.2-pro", "gpt-5.4-pro", "gpt-5.5-pro"): ["medium", "high", "xhigh"],
            ("gpt-5.2", "gpt-5.3", "gpt-5.4", "gpt-5.5"): [
                "none",
                "low",
                "medium",
                "high",
                "xhigh",
            ],
            "gpt-5.1": ["none", "low", "medium", "high"],
            "gpt-5": ["minimal", "low", "medium", "high"],
            "": ["low", "medium", "high"],  # The default case
        }

        for prefix, options in models_reasoning_map.items():
            if model.startswith(prefix):
                return options
        return []  # pragma: no cover

    def _get_service_tiers(self, model: str) -> list[str]:
        """Get service tier options based on model."""
        service_tiers = ["auto"]

        if model in SUPPORTED_FLEX_SERVICE_TIERS_MODELS:
            service_tiers.append("flex")

        service_tiers.append("default")

        if not model.startswith(tuple(UNSUPPORTED_PRIORITY_SERVICE_TIERS_MODELS)):
            service_tiers.append("priority")

        if model.startswith(tuple(ULTRAFAST_SERVICE_TIERS_MODELS)):
            service_tiers.append("ultrafast")

        return service_tiers

    async def _get_location_data(self) -> dict[str, str]:
        """Get approximate location data of the user."""
        location_data: dict[str, str] = {}
        zone_home = self.hass.states.get(ENTITY_ID_HOME)
        if zone_home is not None and not uses_chatgpt(self._get_entry()):
            client = openai.AsyncOpenAI(
                api_key=self._get_entry().data[CONF_API_KEY],
                http_client=get_async_client(self.hass),
            )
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


class OpenAISubentrySTTFlowHandler(ConfigSubentryFlow):
    """Flow for managing OpenAI STT subentries."""

    options: dict[str, Any]

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == "user"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a subentry."""
        self.options = RECOMMENDED_STT_OPTIONS.copy()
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
        # abort if entry is not loaded
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        options = self.options
        errors: dict[str, str] = {}

        step_schema: VolDictType = {}

        if self._is_new:
            step_schema[probatio.Required(CONF_NAME, default=DEFAULT_STT_NAME)] = str

        step_schema.update(
            {
                probatio.Optional(
                    CONF_PROMPT,
                    description={
                        "suggested_value": options.get(CONF_PROMPT, DEFAULT_STT_PROMPT)
                    },
                ): TextSelector(
                    TextSelectorConfig(multiline=True, type=TextSelectorType.TEXT)
                ),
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
        )

        if user_input is not None:
            options.update(user_input)
            if not errors:
                if self._is_new:
                    return self.async_create_entry(
                        title=options.pop(CONF_NAME),
                        data=options,
                    )
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data=options,
                )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(step_schema), options
            ),
            errors=errors,
        )


class OpenAISubentryTTSFlowHandler(ConfigSubentryFlow):
    """Flow for managing OpenAI TTS subentries."""

    options: dict[str, Any]

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == "user"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a subentry."""
        self.options = RECOMMENDED_TTS_OPTIONS.copy()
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
        # abort if entry is not loaded
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        options = self.options
        errors: dict[str, str] = {}

        step_schema: VolDictType = {}

        if self._is_new:
            step_schema[probatio.Required(CONF_NAME, default=DEFAULT_TTS_NAME)] = str

        step_schema.update(
            {
                probatio.Optional(CONF_PROMPT): TextSelector(
                    TextSelectorConfig(multiline=True, type=TextSelectorType.TEXT)
                ),
                probatio.Optional(
                    CONF_TTS_SPEED, default=RECOMMENDED_TTS_SPEED
                ): NumberSelector(NumberSelectorConfig(min=0.25, max=4.0, step=0.01)),
            }
        )

        if user_input is not None:
            options.update(user_input)
            if not errors:
                if self._is_new:
                    return self.async_create_entry(
                        title=options.pop(CONF_NAME),
                        data=options,
                    )
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data=options,
                )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(step_schema), options
            ),
            errors=errors,
        )


class OpenAISubentryEvaluationFlowHandler(ConfigSubentryFlow):
    """Configure an OpenAI evaluation entity."""

    options: dict[str, Any]

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == "user"

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add an evaluation task entity."""
        self.options = {CONF_CHAT_MODEL: RECOMMENDED_DECISION_MODEL}
        return await self.async_step_init()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure an evaluation task entity."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init()

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure the decision model."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        if user_input is not None:
            self.options.update(user_input)
            if self._is_new:
                return self.async_create_entry(
                    title=self.options.pop(CONF_NAME), data=self.options
                )
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                data=self.options,
            )

        schema: VolDictType = {}
        if self._is_new:
            schema[probatio.Required(CONF_NAME, default=DEFAULT_EVALUATION_NAME)] = str
        schema[probatio.Required(CONF_CHAT_MODEL)] = SelectSelector(
            SelectSelectorConfig(
                options=[RECOMMENDED_DECISION_MODEL],
                mode=SelectSelectorMode.DROPDOWN,
                custom_value=True,
            )
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema), self.options
            ),
        )
