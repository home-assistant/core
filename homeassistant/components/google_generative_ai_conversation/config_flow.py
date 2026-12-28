"""Config flow for Google Generative AI Conversation integration."""

from collections.abc import Mapping
from functools import partial
import logging
from typing import Any, cast, override

import aiohttp
from google import genai
from google.genai import types
from google.genai.errors import APIError, ClientError
import probatio

from homeassistant import data_entry_flow
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY, CONF_LLM_HASS_API, CONF_NAME, CONF_PROMPT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.helpers.field_visibility import FieldCondition
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,
)

from . import GoogleGenerativeAIConfigEntry
from .const import (
    CONF_CHAT_MODEL,
    CONF_DANGEROUS_BLOCK_THRESHOLD,
    CONF_HARASSMENT_BLOCK_THRESHOLD,
    CONF_HATE_BLOCK_THRESHOLD,
    CONF_MAX_TOKENS,
    CONF_RECOMMENDED,
    CONF_SEXUAL_BLOCK_THRESHOLD,
    CONF_TEMPERATURE,
    CONF_THINKING_BUDGET,
    CONF_THINKING_LEVEL,
    CONF_TOP_K,
    CONF_TOP_P,
    CONF_USE_GOOGLE_SEARCH_TOOL,
    CONF_VOICE,
    DEFAULT_AI_TASK_NAME,
    DEFAULT_CONVERSATION_NAME,
    DEFAULT_EVALUATION_NAME,
    DEFAULT_LIVE_NAME,
    DEFAULT_STT_NAME,
    DEFAULT_STT_PROMPT,
    DEFAULT_TITLE,
    DEFAULT_TTS_NAME,
    DOMAIN,
    RECOMMENDED_AI_TASK_OPTIONS,
    RECOMMENDED_CHAT_MODEL,
    RECOMMENDED_CONVERSATION_OPTIONS,
    RECOMMENDED_EVALUATION_MODEL,
    RECOMMENDED_EVALUATION_OPTIONS,
    RECOMMENDED_HARM_BLOCK_THRESHOLD,
    RECOMMENDED_LIVE_OPTIONS,
    RECOMMENDED_MAX_TOKENS,
    RECOMMENDED_STT_MODEL,
    RECOMMENDED_STT_OPTIONS,
    RECOMMENDED_TEMPERATURE,
    RECOMMENDED_THINKING_BUDGET,
    RECOMMENDED_THINKING_LEVEL,
    RECOMMENDED_TOP_K,
    RECOMMENDED_TOP_P,
    RECOMMENDED_TTS_MODEL,
    RECOMMENDED_TTS_OPTIONS,
    RECOMMENDED_USE_GOOGLE_SEARCH_TOOL,
    RECOMMENDED_VOICE,
    TIMEOUT_MILLIS,
    VOICES,
)

_LOGGER = logging.getLogger(__name__)

STEP_API_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
    }
)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> None:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.
    """
    client = await hass.async_add_executor_job(
        partial(
            genai.Client,
            api_key=data[CONF_API_KEY],
            http_options=types.HttpOptions(api_version="v1beta"),
        )
    )
    try:
        await client.aio.models.list(
            config={
                "http_options": {
                    "timeout": TIMEOUT_MILLIS,
                },
                "query_base": True,
            }
        )
    finally:
        await client.aio.aclose()


class GoogleGenerativeAIConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Google Generative AI Conversation."""

    VERSION = 2
    MINOR_VERSION = 6

    async def async_step_api(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match(user_input)
            try:
                await validate_input(self.hass, user_input)
            except (APIError, TimeoutError, aiohttp.ClientError) as err:
                if isinstance(err, ClientError) and "API_KEY_INVALID" in str(err):
                    errors["base"] = "invalid_auth"
                else:
                    errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                if self.source == SOURCE_REAUTH:
                    entry = self._get_reauth_entry()
                    if entry.update_listeners:
                        return self.async_update_and_abort(entry, data=user_input)
                    return self.async_update_reload_and_abort(entry, data=user_input)
                return self.async_create_entry(
                    title=DEFAULT_TITLE,
                    data=user_input,
                    subentries=[
                        {
                            "subentry_type": "conversation",
                            "data": RECOMMENDED_CONVERSATION_OPTIONS,
                            "title": DEFAULT_CONVERSATION_NAME,
                            "unique_id": None,
                        },
                        {
                            "subentry_type": "tts",
                            "data": RECOMMENDED_TTS_OPTIONS,
                            "title": DEFAULT_TTS_NAME,
                            "unique_id": None,
                        },
                        {
                            "subentry_type": "ai_task_data",
                            "data": RECOMMENDED_AI_TASK_OPTIONS,
                            "title": DEFAULT_AI_TASK_NAME,
                            "unique_id": None,
                        },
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
                            "subentry_type": "live",
                            "data": RECOMMENDED_LIVE_OPTIONS,
                            "title": DEFAULT_LIVE_NAME,
                            "unique_id": None,
                        },
                    ],
                )
        return self.async_show_form(
            step_id="api",
            data_schema=STEP_API_DATA_SCHEMA,
            description_placeholders={
                "api_key_url": "https://aistudio.google.com/app/apikey"
            },
            errors=errors,
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        return await self.async_step_api()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle configuration by re-auth."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        if user_input is not None:
            return await self.async_step_api()

        reauth_entry = self._get_reauth_entry()
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={
                "name": reauth_entry.title,
                "api_key": reauth_entry.data.get(CONF_API_KEY, ""),
            },
        )

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: GoogleGenerativeAIConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {
            "conversation": LLMSubentryFlowHandler,
            "stt": LLMSubentryFlowHandler,
            "tts": LLMSubentryFlowHandler,
            "ai_task_data": LLMSubentryFlowHandler,
            "ai_task_evaluate": EvaluationSubentryFlowHandler,
            "live": LLMSubentryFlowHandler,
        }


class _BaseSubentryFlowHandler(ConfigSubentryFlow):
    """Base flow for Google Generative AI subentries."""

    @property
    def _genai_client(self) -> genai.Client:
        """Return the Google Generative AI client."""
        return cast(genai.Client, self._get_entry().runtime_data)

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == "user"


class EvaluationSubentryFlowHandler(_BaseSubentryFlowHandler):
    """Flow for managing AI task evaluation subentries."""

    async def async_step_set_options(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Set evaluation options."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_CHAT_MODEL] = user_input[CONF_CHAT_MODEL].strip()
            if not user_input[CONF_CHAT_MODEL]:
                errors[CONF_CHAT_MODEL] = "empty_model"
            else:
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

        options = (
            user_input
            if user_input is not None
            else (
                RECOMMENDED_EVALUATION_OPTIONS
                if self._is_new
                else self._get_reconfigure_subentry().data
            )
        )
        try:
            model_names = await _async_list_model_names(
                self._genai_client, "createDecision"
            )
        except APIError, TimeoutError, aiohttp.ClientError:
            errors["base"] = "cannot_connect"
            model_names = []
        if RECOMMENDED_EVALUATION_MODEL not in model_names:
            model_names.append(RECOMMENDED_EVALUATION_MODEL)

        schema: dict[probatio.Required | probatio.Optional, Any] = {}
        if self._is_new:
            schema[probatio.Required(CONF_NAME, default=DEFAULT_EVALUATION_NAME)] = str
        schema[probatio.Required(CONF_CHAT_MODEL)] = SelectSelector(
            SelectSelectorConfig(
                mode=SelectSelectorMode.DROPDOWN,
                options=[
                    SelectOptionDict(label=name.removeprefix("models/"), value=name)
                    for name in model_names
                ],
                custom_value=True,
                sort=True,
            )
        )
        return self.async_show_form(
            step_id="set_options",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema), options
            ),
            errors=errors,
        )

    async_step_reconfigure = async_step_set_options
    async_step_user = async_step_set_options


class LLMSubentryFlowHandler(_BaseSubentryFlowHandler):
    """Flow for managing conversation subentries."""

    async def async_step_set_options(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Set conversation options."""
        # abort if entry is not loaded
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        errors: dict[str, str] = {}

        if user_input is None:
            if self._is_new:
                options: dict[str, Any]
                if self._subentry_type == "tts":
                    options = RECOMMENDED_TTS_OPTIONS.copy()
                elif self._subentry_type == "ai_task_data":
                    options = RECOMMENDED_AI_TASK_OPTIONS.copy()
                elif self._subentry_type == "stt":
                    options = RECOMMENDED_STT_OPTIONS.copy()
                elif self._subentry_type == "live":
                    options = RECOMMENDED_LIVE_OPTIONS.copy()
                else:
                    options = RECOMMENDED_CONVERSATION_OPTIONS.copy()
            else:
                # If this is a reconfiguration, we need to copy the existing options
                # so that we can show the current values in the form.
                options = self._get_reconfigure_subentry().data.copy()
        else:
            if user_input.get(CONF_LLM_HASS_API) is None:
                user_input.pop(CONF_LLM_HASS_API, None)
            # Don't allow to save options that enable the
            # Google Search tool with an Assist API
            if not (
                user_input.get(CONF_LLM_HASS_API)
                and user_input.get(CONF_USE_GOOGLE_SEARCH_TOOL, False) is True
            ):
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
            errors[CONF_USE_GOOGLE_SEARCH_TOOL] = "invalid_google_search_option"

            options = user_input

        schema = await google_generative_ai_config_option_schema(
            self.hass, self._is_new, self._subentry_type, options, self._genai_client
        )
        return self.async_show_form(
            step_id="set_options", data_schema=probatio.Schema(schema), errors=errors
        )

    async_step_reconfigure = async_step_set_options
    async_step_user = async_step_set_options


async def _async_list_model_names(genai_client: genai.Client, action: str) -> list[str]:
    """Return the names of the API models that support the given action."""
    api_models_pager = await genai_client.aio.models.list(
        config={"http_options": {"timeout": TIMEOUT_MILLIS}, "query_base": True}
    )
    return [
        api_model.name
        async for api_model in api_models_pager
        if api_model.name
        and api_model.supported_actions
        and action in api_model.supported_actions
    ]


async def google_generative_ai_config_option_schema(
    hass: HomeAssistant,
    is_new: bool,
    subentry_type: str,
    options: Mapping[str, Any],
    genai_client: genai.Client,
) -> dict:
    """Return a schema for Google Generative AI completion options."""
    hass_apis: list[SelectOptionDict] = [
        SelectOptionDict(
            label=api.name,
            value=api.id,
        )
        for api in llm.async_get_apis(hass)
    ]
    if suggested_llm_apis := options.get(CONF_LLM_HASS_API):
        if isinstance(suggested_llm_apis, str):
            suggested_llm_apis = [suggested_llm_apis]
        known_apis = {api.id for api in llm.async_get_apis(hass)}
        suggested_llm_apis = [api for api in suggested_llm_apis if api in known_apis]

    if is_new:
        if CONF_NAME in options:
            default_name = options[CONF_NAME]
        elif subentry_type == "tts":
            default_name = DEFAULT_TTS_NAME
        elif subentry_type == "ai_task_data":
            default_name = DEFAULT_AI_TASK_NAME
        elif subentry_type == "stt":
            default_name = DEFAULT_STT_NAME
        elif subentry_type == "live":
            default_name = DEFAULT_LIVE_NAME
        else:
            default_name = DEFAULT_CONVERSATION_NAME
        schema: dict[probatio.Required | probatio.Optional, Any] = {
            # Name field is no longer allowed in config flow schemas
            # pylint: disable-next=home-assistant-config-flow-name-field
            probatio.Required(CONF_NAME, default=default_name): str,
        }
    else:
        schema = {}

    if subentry_type in ("conversation", "live"):
        schema.update(
            {
                probatio.Optional(
                    CONF_PROMPT,
                    description={
                        "suggested_value": options.get(
                            CONF_PROMPT, llm.DEFAULT_INSTRUCTIONS_PROMPT
                        )
                    },
                ): TemplateSelector(),
                probatio.Optional(
                    CONF_LLM_HASS_API,
                    description={"suggested_value": suggested_llm_apis},
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=hass_apis, multiple=True, mode=SelectSelectorMode.LIST
                    )
                ),
            }
        )
    elif subentry_type == "stt":
        schema.update(
            {
                probatio.Optional(
                    CONF_PROMPT,
                    description={
                        "suggested_value": options.get(CONF_PROMPT, DEFAULT_STT_PROMPT)
                    },
                ): TemplateSelector(),
            }
        )

    if subentry_type == "live":
        schema[
            probatio.Required(
                CONF_VOICE, default=options.get(CONF_VOICE, RECOMMENDED_VOICE)
            )
        ] = SelectSelector(
            SelectSelectorConfig(
                mode=SelectSelectorMode.DROPDOWN,
                options=[
                    SelectOptionDict(label=voice, value=voice.split(" ", 1)[0].lower())
                    for voice in VOICES
                ],
            )
        )
        return schema

    schema.update(
        {
            probatio.Required(
                CONF_RECOMMENDED, default=options.get(CONF_RECOMMENDED, False)
            ): bool,
        }
    )

    model_names = await _async_list_model_names(genai_client, "generateContent")
    models = [
        SelectOptionDict(label=name.removeprefix("models/"), value=name)
        for name in sorted(model_names, key=lambda name: name.removeprefix("models/"))
        if ("tts" in name) == (subentry_type == "tts") and "vision" not in name
    ]

    harm_block_thresholds: list[SelectOptionDict] = [
        SelectOptionDict(
            label="Block none",
            value="BLOCK_NONE",
        ),
        SelectOptionDict(
            label="Block few",
            value="BLOCK_ONLY_HIGH",
        ),
        SelectOptionDict(
            label="Block some",
            value="BLOCK_MEDIUM_AND_ABOVE",
        ),
        SelectOptionDict(
            label="Block most",
            value="BLOCK_LOW_AND_ABOVE",
        ),
    ]
    harm_block_thresholds_selector = SelectSelector(
        SelectSelectorConfig(
            mode=SelectSelectorMode.DROPDOWN, options=harm_block_thresholds
        )
    )

    if subentry_type == "tts":
        default_model = RECOMMENDED_TTS_MODEL
    elif subentry_type == "stt":
        default_model = RECOMMENDED_STT_MODEL
    else:
        default_model = RECOMMENDED_CHAT_MODEL

    not_recommended: FieldCondition = {
        "field": CONF_RECOMMENDED,
        "value": False,
    }
    schema.update(
        {
            data_entry_flow.Optional(
                CONF_CHAT_MODEL,
                description={"suggested_value": options.get(CONF_CHAT_MODEL)},
                default=default_model,
                visible=not_recommended,
            ): SelectSelector(
                SelectSelectorConfig(mode=SelectSelectorMode.DROPDOWN, options=models)
            ),
            data_entry_flow.Optional(
                CONF_TEMPERATURE,
                description={"suggested_value": options.get(CONF_TEMPERATURE)},
                default=RECOMMENDED_TEMPERATURE,
                visible=not_recommended,
            ): NumberSelector(NumberSelectorConfig(min=0, max=2, step=0.05)),
        }
    )

    if subentry_type != "tts":
        schema.update(
            {
                data_entry_flow.Optional(
                    CONF_TOP_P,
                    description={"suggested_value": options.get(CONF_TOP_P)},
                    default=RECOMMENDED_TOP_P,
                    visible=not_recommended,
                ): NumberSelector(NumberSelectorConfig(min=0, max=1, step=0.05)),
                data_entry_flow.Optional(
                    CONF_TOP_K,
                    description={"suggested_value": options.get(CONF_TOP_K)},
                    default=RECOMMENDED_TOP_K,
                    visible=not_recommended,
                ): int,
                data_entry_flow.Optional(
                    CONF_MAX_TOKENS,
                    description={"suggested_value": options.get(CONF_MAX_TOKENS)},
                    default=RECOMMENDED_MAX_TOKENS,
                    visible=not_recommended,
                ): int,
                data_entry_flow.Optional(
                    CONF_THINKING_BUDGET,
                    description={"suggested_value": options.get(CONF_THINKING_BUDGET)},
                    default=RECOMMENDED_THINKING_BUDGET,
                    visible=not_recommended,
                ): probatio.All(
                    NumberSelector(
                        NumberSelectorConfig(
                            min=-1, max=24576, step=1, mode=NumberSelectorMode.BOX
                        )
                    ),
                    probatio.Coerce(int),
                ),
                data_entry_flow.Optional(
                    CONF_THINKING_LEVEL,
                    description={"suggested_value": options.get(CONF_THINKING_LEVEL)},
                    default=RECOMMENDED_THINKING_LEVEL,
                    visible=not_recommended,
                ): SelectSelector(
                    SelectSelectorConfig(
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key=CONF_THINKING_LEVEL,
                        options=[
                            "auto",
                            "minimal",
                            "low",
                            "medium",
                            "high",
                        ],
                    )
                ),
                data_entry_flow.Optional(
                    CONF_HARASSMENT_BLOCK_THRESHOLD,
                    description={
                        "suggested_value": options.get(CONF_HARASSMENT_BLOCK_THRESHOLD)
                    },
                    default=RECOMMENDED_HARM_BLOCK_THRESHOLD,
                    visible=not_recommended,
                ): harm_block_thresholds_selector,
                data_entry_flow.Optional(
                    CONF_HATE_BLOCK_THRESHOLD,
                    description={
                        "suggested_value": options.get(CONF_HATE_BLOCK_THRESHOLD)
                    },
                    default=RECOMMENDED_HARM_BLOCK_THRESHOLD,
                    visible=not_recommended,
                ): harm_block_thresholds_selector,
                data_entry_flow.Optional(
                    CONF_SEXUAL_BLOCK_THRESHOLD,
                    description={
                        "suggested_value": options.get(CONF_SEXUAL_BLOCK_THRESHOLD)
                    },
                    default=RECOMMENDED_HARM_BLOCK_THRESHOLD,
                    visible=not_recommended,
                ): harm_block_thresholds_selector,
                data_entry_flow.Optional(
                    CONF_DANGEROUS_BLOCK_THRESHOLD,
                    description={
                        "suggested_value": options.get(CONF_DANGEROUS_BLOCK_THRESHOLD)
                    },
                    default=RECOMMENDED_HARM_BLOCK_THRESHOLD,
                    visible=not_recommended,
                ): harm_block_thresholds_selector,
            }
        )
    if subentry_type == "conversation":
        schema.update(
            {
                data_entry_flow.Optional(
                    CONF_USE_GOOGLE_SEARCH_TOOL,
                    description={
                        "suggested_value": options.get(CONF_USE_GOOGLE_SEARCH_TOOL),
                    },
                    default=RECOMMENDED_USE_GOOGLE_SEARCH_TOOL,
                    visible=not_recommended,
                ): bool,
            }
        )

    return schema
