"""Config flow for the Fish Audio integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

from fishaudio import AsyncFishAudio
from fishaudio.exceptions import (
    APIError,
    AuthenticationError,
    FishAudioError,
    NotFoundError,
    PermissionError as FishAudioPermissionError,
    RateLimitError,
)
from fishaudio.types import Voice
import probatio

from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY, CONF_LANGUAGE, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    LanguageSelector,
    LanguageSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import async_create_client
from .const import (
    API_KEYS_URL,
    BACKEND_MODELS,
    CONF_BACKEND,
    CONF_LATENCY,
    CONF_SELF_ONLY,
    CONF_SORT_BY,
    CONF_SPEED,
    CONF_TITLE,
    CONF_USER_ID,
    CONF_VOICE_ID,
    DEFAULT_SPEED,
    DOMAIN,
    LATENCY_OPTIONS,
    MAX_SPEED,
    MIN_SPEED,
    SIGNUP_URL,
    SORT_BY_OPTIONS,
    SPEED_STEP,
    TTS_SUPPORTED_LANGUAGES,
)
from .error import (
    CannotConnectError,
    CannotGetModelsError,
    InvalidAuthError,
    RateLimitedError,
    UnexpectedError,
    VoiceNotAllowedError,
    VoiceNotFoundError,
)
from .types import FishAudioConfigEntry

_LOGGER = logging.getLogger(__name__)

DEFAULT_BACKEND = "s3-pro"

# Product names, which are not translated. Translation keys can't contain
# the "." in "s2.1-pro"; the notes on each model are in strings.json.
BACKEND_MODEL_LABELS = {
    "s3-pro": "S3 Pro",
    "s3-pro-free": "S3 Pro Free",
    "drama-3": "Drama 3",
    "s2.1-pro": "S2.1 Pro",
    "s2-pro": "S2 Pro",
    "s1": "S1",
}


def get_api_key_schema(default: str | None = None) -> probatio.Schema:
    """Return the schema for API key input."""
    return probatio.Schema(
        {
            probatio.Required(
                probatio.Secret(CONF_API_KEY), default=default or probatio.UNDEFINED
            ): str
        }
    )


def get_filter_schema(options: dict[str, Any]) -> probatio.Schema:
    """Return the schema for the filter step."""
    return probatio.Schema(
        {
            probatio.Optional(CONF_TITLE, default=options.get(CONF_TITLE, "")): str,
            probatio.Optional(
                CONF_LANGUAGE, default=options.get(CONF_LANGUAGE, "Any")
            ): LanguageSelector(
                LanguageSelectorConfig(
                    languages=TTS_SUPPORTED_LANGUAGES,
                )
            ),
            probatio.Optional(
                CONF_SORT_BY, default=options.get(CONF_SORT_BY, "task_count")
            ): SelectSelector(
                SelectSelectorConfig(
                    options=SORT_BY_OPTIONS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="sort_by",
                )
            ),
            probatio.Optional(
                CONF_SELF_ONLY, default=options.get(CONF_SELF_ONLY, False)
            ): bool,
        }
    )


CONF_SEARCH_AGAIN = "search_again"

# Fish Audio voice types; "svc" is singing voice conversion, not TTS.
VOICE_TYPE_TTS = "tts"


def get_voice_id_schema(options: dict[str, Any]) -> probatio.Schema:
    """Return the schema for entering a voice ID."""
    return probatio.Schema(
        {
            probatio.Required(
                CONF_VOICE_ID, default=options.get(CONF_VOICE_ID) or probatio.UNDEFINED
            ): str,
        }
    )


def get_model_selection_schema(
    options: dict[str, Any],
    model_options: list[SelectOptionDict],
    reconfigure: bool = False,
) -> probatio.Schema:
    """Return the schema for the model selection step."""
    backend = options.get(CONF_BACKEND, DEFAULT_BACKEND)
    backend_options = [
        SelectOptionDict(value=opt, label=BACKEND_MODEL_LABELS[opt])
        for opt in BACKEND_MODELS
    ]
    if backend not in BACKEND_MODEL_LABELS:
        # Keep a saved model Fish Audio no longer offers selectable, so the
        # voice's other settings can still be changed.
        backend_options.append(SelectOptionDict(value=backend, label=backend))
    schema = probatio.Schema(
        {
            probatio.Required(
                CONF_VOICE_ID,
                default=options.get(CONF_VOICE_ID, ""),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=model_options,
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=True,
                )
            ),
            probatio.Required(
                CONF_BACKEND,
                default=backend,
            ): SelectSelector(
                SelectSelectorConfig(
                    options=backend_options,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            probatio.Required(
                CONF_LATENCY,
                default=options.get(CONF_LATENCY, "balanced"),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=opt, label=opt)
                        for opt in LATENCY_OPTIONS
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            probatio.Optional(
                CONF_SPEED,
                default=options.get(CONF_SPEED, DEFAULT_SPEED),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SPEED,
                    max=MAX_SPEED,
                    step=SPEED_STEP,
                    mode=NumberSelectorMode.SLIDER,
                )
            ),
            # Name field is no longer allowed in config flow schemas
            # pylint: disable-next=home-assistant-config-flow-name-field
            probatio.Required(
                CONF_NAME,
                default=options.get(CONF_NAME) or probatio.UNDEFINED,
            ): str,
        }
    )
    if reconfigure:
        schema = schema.extend(
            {probatio.Optional(CONF_SEARCH_AGAIN, default=False): bool}
        )
    return schema


async def _validate_api_key(
    hass: HomeAssistant, api_key: str
) -> tuple[str, AsyncFishAudio]:
    """Validate the user input allows us to connect."""
    client = await async_create_client(hass, api_key)

    try:
        # Validate API key and get user info
        credit_info = await client.account.get_credits()
        user_id = credit_info.user_id
    except AuthenticationError as exc:
        raise InvalidAuthError(exc) from exc
    except FishAudioError as exc:
        raise CannotConnectError(exc) from exc
    except Exception as exc:
        raise UnexpectedError(exc) from exc

    return user_id, client


class FishAudioConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Fish Audio."""

    VERSION = 1
    MINOR_VERSION = 2
    client: AsyncFishAudio | None

    def __init__(self) -> None:
        """Initialize the config flow."""
        self.client = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=get_api_key_schema(),
                errors={},
                description_placeholders={"signup_url": SIGNUP_URL},
            )

        user_id, errors = await self._async_validate_input(user_input[CONF_API_KEY])
        if user_id is not None:
            await self.async_set_unique_id(user_id)
            self._abort_if_unique_id_configured()

            data: dict[str, Any] = {
                CONF_API_KEY: user_input[CONF_API_KEY],
                CONF_USER_ID: user_id,
            }

            return self.async_create_entry(
                title="Fish Audio",
                data=data,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=get_api_key_schema(),
            errors=errors,
            description_placeholders={
                "signup_url": SIGNUP_URL,
                "api_keys_url": API_KEYS_URL,
            },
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
        errors: dict[str, str] = {}

        if user_input is not None:
            user_id, errors = await self._async_validate_input(user_input[CONF_API_KEY])
            if user_id is not None:
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_mismatch()
                entry = self._get_reauth_entry()
                data_updates = {CONF_API_KEY: user_input[CONF_API_KEY]}
                # A loaded account reloads through its update listener. One
                # whose key was rejected at setup has no listener yet.
                if entry.state is ConfigEntryState.LOADED:
                    return self.async_update_and_abort(entry, data_updates=data_updates)
                return self.async_update_reload_and_abort(
                    entry, data_updates=data_updates
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=get_api_key_schema(),
            errors=errors,
            description_placeholders={"api_keys_url": API_KEYS_URL},
        )

    async def _async_validate_input(
        self, api_key: str
    ) -> tuple[str | None, dict[str, str]]:
        """Validate the API key and return the user id and any errors."""
        try:
            user_id, self.client = await _validate_api_key(self.hass, api_key)
        except InvalidAuthError:
            return None, {"base": "invalid_auth"}
        except CannotConnectError:
            return None, {"base": "cannot_connect"}
        except UnexpectedError:
            return None, {"base": "unknown"}
        return user_id, {}

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: FishAudioConfigEntry
    ) -> dict[str, type]:
        """Return subentries supported by this integration."""
        return {"tts": FishAudioSubentryFlowHandler}


class FishAudioSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for adding and modifying a tts entity."""

    config_data: dict[str, Any]
    models: list[SelectOptionDict]

    def __init__(self) -> None:
        """Initialize the subentry flow handler."""
        super().__init__()
        self.models: list[SelectOptionDict] = []

    def _parent_loaded(self) -> bool:
        """Return whether the account is loaded, so its client can be used.

        Checked again before each lookup: the account can be disabled or
        unloaded while a form is open.
        """
        return self._get_entry().state is ConfigEntryState.LOADED

    @property
    def _client(self) -> AsyncFishAudio:
        """Return the account's current client.

        Read on every use: reauthentication reloads the account with a new
        client while this flow is open.
        """
        return self._get_entry().runtime_data.client

    async def _async_get_models(
        self, self_only: bool, language: str | None, title: str | None, sort_by: str
    ) -> list[SelectOptionDict]:
        """Get the available models."""
        client = self._client
        try:
            voices_response = await client.voices.list(
                self_only=self_only,
                language=language
                if language and language.strip() and language != "Any"
                else None,
                title=title if title and title.strip() else None,
                sort_by=sort_by,
            )
        except AuthenticationError as exc:
            if self._is_current_client(client):
                raise InvalidAuthError(exc) from exc
            if not self._parent_loaded():
                raise CannotGetModelsError(exc) from exc
            # Rejected for the old key: try again with the new one.
            return await self._async_get_models(self_only, language, title, sort_by)
        except FishAudioError as exc:
            raise CannotGetModelsError(exc) from exc
        except Exception as exc:
            raise UnexpectedError(exc) from exc

        voices = voices_response.items

        return [
            SelectOptionDict(
                value=voice.id,
                label=f"{voice.title} - {voice.task_count} uses",
            )
            for voice in voices
        ]

    def _voice_configured(self, voice_id: str, backend: str) -> bool:
        """Return whether another voice already uses this voice and model."""
        return any(
            subentry.data.get(CONF_VOICE_ID) == voice_id
            and subentry.data.get(CONF_BACKEND) == backend
            for subentry in self._get_entry().subentries.values()
        )

    async def _async_get_voice(self, voice_id: str) -> Voice:
        """Look up one voice by ID."""
        client = self._client
        try:
            return await client.voices.get(voice_id)
        except NotFoundError as exc:
            raise VoiceNotFoundError(exc) from exc
        except AuthenticationError as exc:
            if self._is_current_client(client):
                raise InvalidAuthError(exc) from exc
            if not self._parent_loaded():
                raise CannotGetModelsError(exc) from exc
            # Rejected for the old key: try again with the new one.
            return await self._async_get_voice(voice_id)
        except FishAudioPermissionError as exc:
            raise VoiceNotAllowedError(exc) from exc
        except RateLimitError as exc:
            raise RateLimitedError(exc) from exc
        except APIError as exc:
            if exc.status in (400, 422):
                raise VoiceNotFoundError(exc) from exc
            raise CannotGetModelsError(exc) from exc
        except FishAudioError as exc:
            raise CannotGetModelsError(exc) from exc
        except Exception as exc:
            raise UnexpectedError(exc) from exc

    def _is_current_client(self, client: AsyncFishAudio) -> bool:
        """Return whether the client is still the account's current one.

        A lookup still running while another flow reauthenticates is rejected
        for the old key; that must not start reauthentication again.
        """
        data = getattr(self._get_entry(), "runtime_data", None)
        return data is not None and data.client is client

    def _start_reauth(self) -> None:
        """Start reauthentication of the account, whose API key was rejected."""
        self._get_entry().async_start_reauth(self.hass)

    async def _async_check_voice(
        self, voice_id: str
    ) -> tuple[Voice | None, dict[str, str]]:
        """Check a voice ID with Fish Audio, returning the voice or form errors."""
        try:
            voice = await self._async_get_voice(voice_id)
        except VoiceNotFoundError:
            return None, {CONF_VOICE_ID: "voice_not_found"}
        except InvalidAuthError:
            self._start_reauth()
            return None, {"base": "invalid_auth"}
        except VoiceNotAllowedError:
            return None, {CONF_VOICE_ID: "voice_not_allowed"}
        except RateLimitedError:
            return None, {"base": "rate_limited"}
        except CannotGetModelsError:
            return None, {"base": "cannot_connect"}
        except UnexpectedError:
            return None, {"base": "unknown"}
        if voice.type != VOICE_TYPE_TTS:
            return None, {CONF_VOICE_ID: "not_tts_voice"}
        return voice, {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask whether to search for a voice or enter its ID."""
        if not self._parent_loaded():
            return self.async_abort(reason="entry_not_loaded")
        self.config_data = {}
        return self.async_show_menu(step_id="user", menu_options=["init", "voice_id"])

    async def async_step_voice_id(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a voice by its Fish Audio voice ID."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if not self._parent_loaded():
                return self.async_abort(reason="entry_not_loaded")
            voice, errors = await self._async_check_voice(
                user_input[CONF_VOICE_ID].strip()
            )
            if voice is not None:
                self.config_data[CONF_VOICE_ID] = voice.id
                self.config_data.setdefault(CONF_NAME, voice.title)
                self.models = [SelectOptionDict(value=voice.id, label=voice.title)]
                return await self.async_step_model()

        return self.async_show_form(
            step_id="voice_id",
            data_schema=get_voice_id_schema(self.config_data),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Open the voice's settings directly."""
        if not self._parent_loaded():
            return self.async_abort(reason="entry_not_loaded")

        subentry = self._get_reconfigure_subentry()
        self.config_data = dict(subentry.data)
        # The title is the voice's name; it can be renamed outside this flow.
        self.config_data[CONF_NAME] = subentry.title

        voice_id = self.config_data[CONF_VOICE_ID]
        try:
            label = (await self._async_get_voice(voice_id)).title
        except InvalidAuthError:
            self._start_reauth()
            return self.async_abort(reason="invalid_auth")
        except (
            VoiceNotFoundError,
            VoiceNotAllowedError,
            RateLimitedError,
            CannotGetModelsError,
            UnexpectedError,
        ):
            # Still allow changing the other settings.
            label = voice_id
        self.models = [SelectOptionDict(value=voice_id, label=label)]
        return await self.async_step_model()

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Search Fish Audio's voices."""
        if user_input is not None:
            self.config_data.update(user_input)
            self.models = []
            return await self.async_step_model()

        return self.async_show_form(
            step_id="init",
            data_schema=get_filter_schema(self.config_data),
            errors={},
        )

    async def async_step_model(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose the voice, model, latency, speed and name."""
        errors: dict[str, str] = {}
        reconfigure = self.source != SOURCE_USER

        # The account can be unloaded while the form is open.
        if not self._parent_loaded():
            return self.async_abort(reason="entry_not_loaded")

        if not self.models:
            try:
                self.models = await self._async_get_models(
                    self_only=self.config_data.get(CONF_SELF_ONLY, False),
                    language=self.config_data.get(CONF_LANGUAGE),
                    title=self.config_data.get(CONF_TITLE),
                    sort_by=self.config_data.get(CONF_SORT_BY, "task_count"),
                )
            except InvalidAuthError:
                self._start_reauth()
                return self.async_abort(reason="invalid_auth")
            except CannotGetModelsError:
                return self.async_abort(reason="cannot_connect")
            except UnexpectedError:
                return self.async_abort(reason="unknown")

            if not self.models:
                return self.async_abort(reason="no_models_found")

            if CONF_VOICE_ID not in self.config_data and self.models:
                self.config_data[CONF_VOICE_ID] = self.models[0]["value"]

        if user_input is not None:
            if user_input.pop(CONF_SEARCH_AGAIN, False):
                return await self.async_step_init()

            if (
                (voice_id := user_input.get(CONF_VOICE_ID))
                and (backend := user_input.get(CONF_BACKEND))
                and (name := user_input.get(CONF_NAME))
            ):
                if voice_id not in {model["value"] for model in self.models}:
                    _, errors = await self._async_check_voice(voice_id)

                if not errors:
                    self.config_data.update(user_input)
                    unique_id = f"{voice_id}-{backend}"
                    current = self._get_reconfigure_subentry() if reconfigure else None
                    if (
                        current is not None
                        and voice_id == current.data.get(CONF_VOICE_ID)
                        and backend == current.data.get(CONF_BACKEND)
                    ):
                        if current.unique_id is not None:
                            # Keep the ID: a migrated voice can have an older one.
                            unique_id = current.unique_id
                    elif self._voice_configured(voice_id, backend):
                        # A migrated voice's ID can name its old model, so the
                        # unique ID alone doesn't catch every duplicate.
                        return self.async_abort(reason="already_configured")

                    if not reconfigure:
                        return self.async_create_entry(
                            title=name,
                            data=self.config_data,
                            unique_id=unique_id,
                        )

                    return self.async_update_and_abort(
                        self._get_entry(),
                        self._get_reconfigure_subentry(),
                        title=name,
                        data=self.config_data,
                        unique_id=unique_id,
                        reason="reconfigure_successful",
                    )

        return self.async_show_form(
            step_id="model",
            data_schema=get_model_selection_schema(
                self.config_data, self.models, reconfigure=reconfigure
            ),
            errors=errors,
        )
