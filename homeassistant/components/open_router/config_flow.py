"""Config flow for OpenRouter integration."""

import logging
from typing import Any, override

from openai import OpenAIError
import probatio
from python_open_router import (
    Model,
    OpenRouterClient,
    OpenRouterError,
    ReasoningEffort,
    SupportedParameter,
)

from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY, CONF_LLM_HASS_API, CONF_MODEL, CONF_PROMPT
from homeassistant.core import callback
from homeassistant.helpers import llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,
)

from . import OpenRouterConfigEntry
from .const import (
    CONF_INCLUDE_STRUCTURED_MODELS,
    CONF_INPUT_MODALITIES,
    CONF_OUTPUT_MODALITIES,
    CONF_REASONING,
    CONF_WEB_SEARCH,
    DOMAIN,
    RECOMMENDED_CONVERSATION_OPTIONS,
)

_LOGGER = logging.getLogger(__name__)

# No "none" effort: off covers it, also for models without effort levels.
REASONING_OPTIONS = [
    "auto",
    "off",
    "on",
    ReasoningEffort.MINIMAL,
    ReasoningEffort.LOW,
    ReasoningEffort.MEDIUM,
    ReasoningEffort.HIGH,
    ReasoningEffort.XHIGH,
    ReasoningEffort.MAX,
]


def _reasoning_supported(model: Model, reasoning: str) -> bool:
    """Return if the model accepts the reasoning setting."""
    if reasoning == "auto":
        return True
    if model.reasoning is None:
        # Routers such as openrouter/auto have no reasoning options of their
        # own. They pass the setting on to the model they pick, which may not
        # allow turning reasoning off.
        return (
            reasoning != "off"
            and SupportedParameter.REASONING in model.supported_parameters
        )
    if reasoning == "off":
        return not model.reasoning.mandatory
    if reasoning == "on":
        return True
    return reasoning in (model.reasoning.supported_efforts or [])


class OpenRouterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenRouter."""

    VERSION = 1
    MINOR_VERSION = 4

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: OpenRouterConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this handler."""
        return {
            "conversation": ConversationFlowHandler,
            "ai_task_data": AITaskDataFlowHandler,
            "ai_task_evaluate": AITaskEvaluateFlowHandler,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors = {}
        if user_input is not None:
            self._async_abort_entries_match(user_input)
            client = OpenRouterClient(
                user_input[CONF_API_KEY], async_get_clientsession(self.hass)
            )
            try:
                key_data = await client.get_key_data()
            except OpenRouterError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=key_data.label,
                    data=user_input,
                )
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_API_KEY)): str,
                }
            ),
            errors=errors,
        )


class OpenRouterSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for OpenRouter."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        self.models: dict[str, Model] = {}
        self.decision_models: dict[str, tuple[str, list[str], list[str]]] = {}

    async def _get_models(self) -> None:
        """Fetch models from OpenRouter."""
        entry = self._get_entry()
        client = OpenRouterClient(
            entry.data[CONF_API_KEY], async_get_clientsession(self.hass)
        )
        models = await client.get_models()
        self.models = {model.id: model for model in models}

    async def _get_decision_models(self) -> None:
        """Fetch decisions models from OpenRouter."""
        entry = self._get_entry()
        page = await entry.runtime_data.models.list(
            extra_query={"output_modalities": "decisions"}, timeout=10.0
        )
        for model in page.data:
            extra: dict[str, Any] = model.model_extra or {}
            architecture: dict[str, Any] = extra.get("architecture") or {}
            input_modalities = [
                str(modality) for modality in architecture.get("input_modalities", [])
            ]
            output_modalities = [
                str(modality)
                for modality in architecture.get("output_modalities", ["decisions"])
            ]
            self.decision_models[model.id] = (
                str(extra.get("name") or model.id),
                input_modalities,
                output_modalities,
            )


class ConversationFlowHandler(OpenRouterSubentryFlowHandler):
    """Handle conversation subentry flow."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        super().__init__()
        self.options: dict[str, Any] = {}

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == SOURCE_USER

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to create a conversation agent."""
        self.options = RECOMMENDED_CONVERSATION_OPTIONS.copy()
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of a conversation agent."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init(user_input)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage conversation agent configuration."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_LLM_HASS_API) is None:
                user_input.pop(CONF_LLM_HASS_API, None)
            model = self.models.get(user_input[CONF_MODEL])
            if model is None:
                errors[CONF_MODEL] = "model_not_supported"
                self.options = user_input
            elif not _reasoning_supported(model, user_input[CONF_REASONING]):
                errors[CONF_REASONING] = "reasoning_not_supported"
                self.options = user_input
            elif self._is_new:
                return self.async_create_entry(title=model.name, data=user_input)
            else:
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data=user_input,
                )

        try:
            await self._get_models()
        except OpenRouterError:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        options = [
            SelectOptionDict(value=model.id, label=model.name)
            for model in self.models.values()
        ]

        hass_apis: list[SelectOptionDict] = [
            SelectOptionDict(
                label=api.name,
                value=api.id,
            )
            for api in llm.async_get_apis(self.hass)
        ]

        if suggested_llm_apis := self.options.get(CONF_LLM_HASS_API):
            valid_api_ids = {api["value"] for api in hass_apis}
            self.options[CONF_LLM_HASS_API] = [
                api for api in suggested_llm_apis if api in valid_api_ids
            ]

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_MODEL, default=self.options.get(CONF_MODEL)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.DROPDOWN,
                            custom_value=True,
                            sort=True,
                        ),
                    ),
                    probatio.Optional(
                        CONF_PROMPT,
                        description={
                            "suggested_value": self.options.get(
                                CONF_PROMPT,
                                RECOMMENDED_CONVERSATION_OPTIONS[CONF_PROMPT],
                            )
                        },
                    ): TemplateSelector(),
                    probatio.Optional(
                        CONF_LLM_HASS_API,
                        default=self.options.get(
                            CONF_LLM_HASS_API,
                            RECOMMENDED_CONVERSATION_OPTIONS[CONF_LLM_HASS_API],
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=hass_apis,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                    probatio.Optional(
                        CONF_WEB_SEARCH,
                        default=self.options.get(
                            CONF_WEB_SEARCH,
                            RECOMMENDED_CONVERSATION_OPTIONS[CONF_WEB_SEARCH],
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                "off",
                                "plugin",
                                "tool",
                                "tool_native",
                                "tool_exa",
                                "tool_firecrawl",
                                "tool_parallel",
                                "tool_perplexity",
                            ],
                            translation_key="web_search_modes",
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    probatio.Optional(
                        CONF_REASONING,
                        default=self.options.get(
                            CONF_REASONING,
                            RECOMMENDED_CONVERSATION_OPTIONS[CONF_REASONING],
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=REASONING_OPTIONS,
                            translation_key=CONF_REASONING,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
        )


class AITaskDataFlowHandler(OpenRouterSubentryFlowHandler):
    """Handle AI task subentry flow."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        super().__init__()
        self.options: dict[str, Any] = {}

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == SOURCE_USER

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to create an AI task."""
        self.options = {}
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of an AI task."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init(user_input)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage AI task configuration."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        errors: dict[str, str] = {}
        if user_input is not None:
            model = self.models.get(user_input[CONF_MODEL])
            if (
                model is None
                or SupportedParameter.STRUCTURED_OUTPUTS
                not in model.supported_parameters
            ):
                errors[CONF_MODEL] = "model_not_supported"
                self.options = user_input
            else:
                user_input[CONF_OUTPUT_MODALITIES] = [
                    str(modality) for modality in model.architecture.output_modalities
                ]
                if self._is_new:
                    return self.async_create_entry(title=model.name, data=user_input)
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data=user_input,
                )

        try:
            await self._get_models()
        except OpenRouterError:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        options = [
            SelectOptionDict(value=model.id, label=model.name)
            for model in self.models.values()
            if SupportedParameter.STRUCTURED_OUTPUTS in model.supported_parameters
        ]

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_MODEL, default=self.options.get(CONF_MODEL)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.DROPDOWN,
                            custom_value=True,
                            sort=True,
                        ),
                    ),
                }
            ),
            errors=errors,
        )


class AITaskEvaluateFlowHandler(OpenRouterSubentryFlowHandler):
    """Handle AI task evaluation subentry flow."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        super().__init__()
        self.options: dict[str, Any] = {}
        self._include_structured_models = False

    @property
    def _is_new(self) -> bool:
        """Return if this is a new subentry."""
        return self.source == SOURCE_USER

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to create an AI task evaluation."""
        self.options = {}
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of an AI task evaluation."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init(user_input)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose which evaluation model types to show."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        if user_input is not None:
            self._include_structured_models = user_input[CONF_INCLUDE_STRUCTURED_MODELS]
            return await self.async_step_model()

        default_include = bool(
            CONF_MODEL in self.options
            and "decisions" not in self.options.get(CONF_OUTPUT_MODALITIES, [])
        )
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_INCLUDE_STRUCTURED_MODELS, default=default_include
                    ): bool,
                }
            ),
        )

    def _async_save_evaluation_model(
        self,
        user_input: dict[str, Any],
        name: str,
        input_modalities: list[str],
        output_modalities: list[str],
    ) -> SubentryFlowResult:
        """Create or update an evaluation subentry."""
        user_input[CONF_INPUT_MODALITIES] = input_modalities
        user_input[CONF_OUTPUT_MODALITIES] = output_modalities
        if self._is_new:
            return self.async_create_entry(title=name, data=user_input)
        return self.async_update_and_abort(
            self._get_entry(),
            self._get_reconfigure_subentry(),
            data=user_input,
        )

    async def async_step_model(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage AI task evaluation model configuration."""
        errors: dict[str, str] = {}
        if user_input is not None:
            model_id = user_input[CONF_MODEL]
            if (decision_model := self.decision_models.get(model_id)) is not None:
                (
                    name,
                    input_modalities,
                    output_modalities,
                ) = decision_model
                return self._async_save_evaluation_model(
                    user_input, name, input_modalities, output_modalities
                )
            model = self.models.get(model_id)
            if (
                self._include_structured_models
                and model is not None
                and SupportedParameter.STRUCTURED_OUTPUTS in model.supported_parameters
            ):
                return self._async_save_evaluation_model(
                    user_input,
                    model.name,
                    [str(modality) for modality in model.architecture.input_modalities],
                    [
                        str(modality)
                        for modality in model.architecture.output_modalities
                    ],
                )
            errors[CONF_MODEL] = "model_not_supported"

        if not self.decision_models or (
            self._include_structured_models and not self.models
        ):
            try:
                await self._get_decision_models()
                if self._include_structured_models:
                    await self._get_models()
            except OpenAIError, OpenRouterError:
                return self.async_abort(reason="cannot_connect")
            except Exception:
                _LOGGER.exception("Unexpected exception")
                return self.async_abort(reason="unknown")

        options = [
            SelectOptionDict(value=model_id, label=name)
            for model_id, (name, _input_modalities, _output_modalities) in (
                self.decision_models.items()
            )
        ]
        if self._include_structured_models:
            options.extend(
                SelectOptionDict(value=model.id, label=model.name)
                for model in self.models.values()
                if SupportedParameter.STRUCTURED_OUTPUTS in model.supported_parameters
            )
        option_values = {option["value"] for option in options}
        default_model = self.options.get(CONF_MODEL)
        if default_model not in option_values:
            default_model = None

        return self.async_show_form(
            step_id="model",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_MODEL, default=default_model
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.DROPDOWN,
                            custom_value=True,
                            sort=True,
                        ),
                    ),
                }
            ),
            errors=errors,
        )
