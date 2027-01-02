"""Config flow for LiteLLM integration."""

from collections.abc import Mapping
import logging
import re
from typing import Any, override

from openai import AsyncOpenAI, AuthenticationError, OpenAIError, PermissionDeniedError
import probatio
from yarl import URL

from homeassistant import data_entry_flow
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HEADERS,
    CONF_LLM_HASS_API,
    CONF_MODEL,
    CONF_PROMPT,
    CONF_URL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.field_visibility import FieldCondition
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.selector import (
    BooleanSelector,
    ObjectSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,
)

from .const import (
    CONF_REASONING_EFFORT,
    CONF_STT_CUSTOM_PROMPT_KEYWORDS,
    CONF_STT_KEYWORDS,
    CONF_STT_PROMPT,
    CONF_TTS_PREFERRED_FORMAT,
    CONF_TTS_VOICE,
    CONF_WEB_SEARCH,
    DEFAULT_TTS_FORMAT,
    DOMAIN,
    PLACEHOLDER_API_KEY,
    RECOMMENDED_CONVERSATION_OPTIONS,
    SUPPORTED_TTS_FORMATS,
)
from .coordinator import LiteLLMConfigEntry

_LOGGER = logging.getLogger(__name__)

REASONING_EFFORT_UNSET = "unset"

# Values OpenAI compatible proxies accept for reasoning_effort
REASONING_EFFORT_OPTIONS = [
    REASONING_EFFORT_UNSET,
    "none",
    "minimal",
    "low",
    "medium",
    "high",
]

OPENAI_VOICES = [
    "alloy",
    "ash",
    "ballad",
    "cedar",
    "coral",
    "echo",
    "fable",
    "marin",
    "nova",
    "onyx",
    "sage",
    "shimmer",
    "verse",
]
DEFAULT_VOICE = "alloy"


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect to the proxy."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate the API key is invalid."""


HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# Printable ASCII plus horizontal tab: httpx rejects other characters
HEADER_VALUE = re.compile(r"[\t\x20-\x7e]*")


def _normalize_url(url: str) -> str:
    """Normalize the proxy URL, ensuring it ends with the OpenAI `/v1` path."""
    parsed = URL(url.strip())
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path = f"{path}/v1"
    return str(parsed.with_path(path))


def _model_modes_from_info(info: Any) -> dict[str, set[str | None]] | None:
    """Return model names mapped to their modes from `/model/info`.

    Returns None when the response is not a LiteLLM deployment list or an entry
    is malformed, so the caller can fall back to all models.
    """
    if not isinstance(info, dict):
        return None
    deployments = info.get("data")
    if not isinstance(deployments, list):
        return None
    model_modes: dict[str, set[str | None]] = {}
    for deployment in deployments:
        if not isinstance(deployment, dict):
            return None
        model_name = deployment.get("model_name")
        model_info = deployment.get("model_info")
        if not isinstance(model_name, str) or not isinstance(model_info, dict):
            return None
        mode = model_info.get("mode")
        if mode is not None and not isinstance(mode, str):
            return None
        model_modes.setdefault(model_name, set()).add(mode)
    return model_modes


def _validate_headers(headers: Any) -> dict[str, str] | None:
    """Validate custom HTTP headers, returning None when any is malformed."""
    if headers is None:
        return {}
    if not isinstance(headers, dict):
        return None
    validated: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            return None
        # Check the raw strings: stripping first would hide a trailing line
        # break in the value or a control character around the name
        if not HEADER_NAME.fullmatch(name) or not HEADER_VALUE.fullmatch(value):
            return None
        validated[name] = value.strip()
    return validated


async def _get_models(
    hass: HomeAssistant,
    url: str,
    api_key: str | None,
    modes: frozenset[str] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> list[str]:
    """Fetch the available model names from the LiteLLM proxy.

    Uses the OpenAI-compatible `/v1/models` endpoint, which a LiteLLM proxy
    serves with the configured model names. When `modes` is given, the models
    whose LiteLLM mode is in `modes` or unknown are kept.
    """
    client = AsyncOpenAI(
        base_url=url,
        api_key=api_key or PLACEHOLDER_API_KEY,
        http_client=get_async_client(hass),
        default_headers=headers,
    ).with_options(timeout=10.0)
    try:
        models = [model.id async for model in client.models.list()]
    except (AuthenticationError, PermissionDeniedError) as err:
        raise InvalidAuth from err
    except OpenAIError as err:
        raise CannotConnect from err

    if modes is None:
        return models

    # Keys limited to a subset of routes may not reach `/model/info`
    try:
        info = await client.get("/model/info", cast_to=dict[str, Any])
    except OpenAIError as err:
        _LOGGER.debug("Could not fetch model modes from the proxy: %s", err)
        return models

    model_modes = _model_modes_from_info(info)
    if model_modes is None:
        # A backend that is not a LiteLLM proxy may answer `/model/info` with
        # something else, such as its own web page. Without modes to filter by,
        # every model stays selectable.
        _LOGGER.debug("Unexpected /model/info response format; listing all models")
        return models
    # Custom backends often have no mode, so they stay selectable
    allowed = {None, *modes}
    return [
        model
        for model in models
        if model not in model_modes or not model_modes[model].isdisjoint(allowed)
    ]


CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): str,
        probatio.Optional(probatio.Secret(CONF_API_KEY)): str,
        probatio.Optional(CONF_HEADERS): ObjectSelector(),
    }
)


class LiteLLMConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for LiteLLM."""

    VERSION = 1

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: LiteLLMConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this handler."""
        return {
            "conversation": ConversationFlowHandler,
            "ai_task_evaluate": EvaluationFlowHandler,
            "stt": STTFlowHandler,
            "tts": TTSFlowHandler,
        }

    async def _async_validate(
        self,
        url: str,
        api_key: str | None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Validate the proxy connection and return any errors."""
        try:
            await _get_models(self.hass, url, api_key, headers=headers)
        except InvalidAuth:
            return {"base": "invalid_auth"}
        except CannotConnect:
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return {"base": "unknown"}
        return {}

    async def _async_process_input(
        self, user_input: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Validate the submitted connection settings and build the entry data."""
        url = _normalize_url(user_input[CONF_URL])
        api_key = user_input.get(CONF_API_KEY)
        headers = _validate_headers(user_input.get(CONF_HEADERS))
        if headers is None:
            return {}, {"base": "invalid_headers"}
        self._async_abort_entries_match({CONF_URL: url})
        if errors := await self._async_validate(url, api_key, headers):
            return {}, errors
        data: dict[str, Any] = {CONF_URL: url}
        if api_key:
            data[CONF_API_KEY] = api_key
        if headers:
            data[CONF_HEADERS] = headers
        return data, {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = await self._async_process_input(user_input)
            if not errors:
                return self.async_create_entry(
                    title=URL(data[CONF_URL]).host or data[CONF_URL],
                    data=data,
                )
        return self.async_show_form(
            step_id="user",
            data_schema=CONNECTION_SCHEMA,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguring the proxy connection."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = await self._async_process_input(user_input)
            if not errors:
                # A loaded entry reloads through its update listener, but the
                # listener only fires when the data changes. Reload here when
                # there is no listener or the submitted data is unchanged.
                reload = not entry.update_listeners or dict(entry.data) == data
                result = self.async_update_and_abort(entry, data=data)
                if reload:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return result
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                CONNECTION_SCHEMA, entry.data
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm re-authentication."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY]
            if not (
                errors := await self._async_validate(
                    reauth_entry.data[CONF_URL],
                    api_key,
                    reauth_entry.data.get(CONF_HEADERS),
                )
            ):
                # A loaded entry is reloaded by its update listener when data changes
                reload = (
                    reauth_entry.data.get(CONF_API_KEY) == api_key
                    or not reauth_entry.update_listeners
                )
                result = self.async_update_and_abort(
                    reauth_entry, data_updates={CONF_API_KEY: api_key}
                )
                if reload:
                    self.hass.config_entries.async_schedule_reload(
                        reauth_entry.entry_id
                    )
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {probatio.Required(probatio.Secret(CONF_API_KEY)): str}
            ),
            description_placeholders={"url": reauth_entry.data[CONF_URL]},
            errors=errors,
        )


class LiteLLMSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for LiteLLM."""

    model_modes: frozenset[str]

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        self.models: list[str] = []

    async def _fetch_models(self) -> None:
        """Fetch the models of this subentry's modes from the LiteLLM proxy."""
        entry = self._get_entry()
        self.models = await _get_models(
            self.hass,
            entry.data[CONF_URL],
            entry.data.get(CONF_API_KEY),
            self.model_modes,
            headers=entry.data.get(CONF_HEADERS),
        )

    def _get_reconfigure_title(self, model: str) -> str:
        """Return the title for a reconfigured subentry, keeping a custom name."""
        subentry = self._get_reconfigure_subentry()
        if subentry.title != subentry.data[CONF_MODEL]:
            return subentry.title
        return model


class ConversationFlowHandler(LiteLLMSubentryFlowHandler):
    """Handle conversation subentry flow."""

    model_modes = frozenset({"chat", "responses"})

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

        if user_input is not None:
            if user_input.get(CONF_LLM_HASS_API) is None:
                user_input.pop(CONF_LLM_HASS_API, None)
            if user_input.get(CONF_REASONING_EFFORT) == REASONING_EFFORT_UNSET:
                user_input.pop(CONF_REASONING_EFFORT, None)
            if self._is_new:
                return self.async_create_entry(
                    title=user_input[CONF_MODEL], data=user_input
                )
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._get_reconfigure_title(user_input[CONF_MODEL]),
                data=user_input,
            )

        try:
            await self._fetch_models()
        except InvalidAuth:
            return self.async_abort(reason="invalid_auth")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        options = [SelectOptionDict(value=model, label=model) for model in self.models]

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
                            options=options, mode=SelectSelectorMode.DROPDOWN, sort=True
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
                        CONF_REASONING_EFFORT,
                        default=self.options.get(
                            CONF_REASONING_EFFORT, REASONING_EFFORT_UNSET
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=REASONING_EFFORT_OPTIONS,
                            translation_key=CONF_REASONING_EFFORT,
                            mode=SelectSelectorMode.DROPDOWN,
                            sort=False,
                        )
                    ),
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
                        default=(
                            self.options[CONF_WEB_SEARCH]
                            if self.options.get(CONF_WEB_SEARCH) is not None
                            else RECOMMENDED_CONVERSATION_OPTIONS[CONF_WEB_SEARCH]
                        ),
                    ): BooleanSelector(),
                }
            ),
        )


class STTFlowHandler(LiteLLMSubentryFlowHandler):
    """Handle STT subentry flow."""

    model_modes = frozenset({"audio_transcription"})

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
        """User flow to create an STT entity."""
        self.options = {CONF_STT_CUSTOM_PROMPT_KEYWORDS: False}
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of an STT entity."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init(user_input)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage STT configuration."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        if user_input is not None:
            self.options = user_input.copy()
            for field in (CONF_STT_PROMPT, CONF_STT_KEYWORDS):
                if not self.options.get(field):
                    self.options.pop(field, None)
            if self._is_new:
                return self.async_create_entry(
                    title=self.options[CONF_MODEL], data=self.options
                )
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._get_reconfigure_title(self.options[CONF_MODEL]),
                data=self.options,
            )

        try:
            await self._fetch_models()
        except InvalidAuth:
            return self.async_abort(reason="invalid_auth")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        custom_prompt_keywords: FieldCondition = {
            "field": CONF_STT_CUSTOM_PROMPT_KEYWORDS,
            "value": True,
        }
        schema: dict[Any, Any] = {
            probatio.Required(
                CONF_MODEL, default=self.options.get(CONF_MODEL)
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=model, label=model)
                        for model in self.models
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                    sort=True,
                )
            ),
            probatio.Required(
                CONF_STT_CUSTOM_PROMPT_KEYWORDS,
                default=self.options.get(CONF_STT_CUSTOM_PROMPT_KEYWORDS, False),
            ): bool,
            data_entry_flow.Optional(
                CONF_STT_PROMPT,
                description={"suggested_value": self.options.get(CONF_STT_PROMPT, "")},
                visible=custom_prompt_keywords,
            ): TemplateSelector(),
            data_entry_flow.Optional(
                CONF_STT_KEYWORDS,
                description={
                    "suggested_value": self.options.get(CONF_STT_KEYWORDS, "")
                },
                visible=custom_prompt_keywords,
            ): TemplateSelector(),
        }

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(schema),
        )


class TTSFlowHandler(LiteLLMSubentryFlowHandler):
    """Handle TTS subentry flow."""

    model_modes = frozenset({"audio_speech"})

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        super().__init__()
        self.options: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to create a TTS entity."""
        self.options = {
            CONF_TTS_VOICE: DEFAULT_VOICE,
            CONF_TTS_PREFERRED_FORMAT: DEFAULT_TTS_FORMAT,
        }
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of a TTS entity."""
        self.options = self._get_reconfigure_subentry().data.copy()
        return await self.async_step_init(user_input)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage TTS configuration."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        if user_input is not None:
            if self.source == SOURCE_USER:
                return self.async_create_entry(
                    title=user_input[CONF_MODEL], data=user_input
                )
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._get_reconfigure_title(user_input[CONF_MODEL]),
                data=user_input,
            )

        try:
            await self._fetch_models()
        except InvalidAuth:
            return self.async_abort(reason="invalid_auth")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_MODEL, default=self.options.get(CONF_MODEL)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=model, label=model)
                                for model in self.models
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                            sort=True,
                        )
                    ),
                    probatio.Required(
                        CONF_TTS_VOICE, default=self.options[CONF_TTS_VOICE]
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=OPENAI_VOICES,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    probatio.Required(
                        CONF_TTS_PREFERRED_FORMAT,
                        default=self.options.get(
                            CONF_TTS_PREFERRED_FORMAT, DEFAULT_TTS_FORMAT
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=SUPPORTED_TTS_FORMATS,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )


class EvaluationFlowHandler(LiteLLMSubentryFlowHandler):
    """Handle AI task evaluation subentry flow."""

    model_modes = frozenset({"decisions", "evaluation"})

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to create an AI task evaluation entity."""
        return await self.async_step_init(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration of an AI task evaluation entity."""
        return await self.async_step_init(user_input)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Manage AI task evaluation configuration."""
        if self._get_entry().state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="entry_not_loaded")

        if user_input is not None:
            if self.source == SOURCE_USER:
                return self.async_create_entry(
                    title=user_input[CONF_MODEL], data=user_input
                )
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._get_reconfigure_title(user_input[CONF_MODEL]),
                data=user_input,
            )

        try:
            await self._fetch_models()
        except InvalidAuth:
            return self.async_abort(reason="invalid_auth")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return self.async_abort(reason="unknown")

        default_model = None
        if self.source != SOURCE_USER:
            default_model = self._get_reconfigure_subentry().data[CONF_MODEL]
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_MODEL, default=default_model
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=model, label=model)
                                for model in self.models
                            ],
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                            sort=True,
                        )
                    ),
                }
            ),
        )
