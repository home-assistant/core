"""Config flow for LastFm."""

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from functools import partial
import logging
from typing import Any, override

import probatio
from pylast import (
    LastFMNetwork,
    MalformedResponseError,
    NetworkError,
    PyLastError,
    SessionKeyGenerator,
    User,
    WSError,
)

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_USERNAME
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, callback
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_API_SECRET,
    CONF_ENABLE_AUTHENTICATION,
    CONF_MAIN_USER,
    CONF_SESSION_KEY,
    CONF_USER_SESSION_KEYS,
    CONF_USERS,
    DOMAIN,
    ERROR_CODE_LOGIN_REQUIRED,
    ERROR_CODE_PRO_REQUIRED,
    ERROR_CODE_TOKEN_UNAUTHORIZED,
    ERROR_CODES_INVALID_AUTH,
    ERROR_CODES_RETRYABLE,
    MAX_POLLING_ATTEMPTS,
    POLLING_INTERVAL,
)
from .coordinator import LastFMConfigEntry, format_lastfm_error

PLACEHOLDERS = {
    "api_account_url": "https://www.last.fm/api/account/create",
    "privacy_settings_url": "https://www.last.fm/settings/privacy",
}

CONFIG_SCHEMA: probatio.Schema = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
        probatio.Optional(probatio.Secret(CONF_API_SECRET)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Required(CONF_MAIN_USER): str,
    }
)

_LOGGER = logging.getLogger(__name__)


def _credentials_changed(
    options: Mapping[str, Any], original_options: Mapping[str, Any]
) -> bool:
    """Check whether the credentials used by a flow are still current."""
    return any(
        options.get(key) != original_options.get(key)
        for key in (CONF_API_KEY, CONF_API_SECRET, CONF_SESSION_KEY, CONF_MAIN_USER)
    )


def _additional_users(options: Mapping[str, Any], users: list[str]) -> list[str]:
    """Return the users other than the main user."""
    main_user = (options.get(CONF_MAIN_USER) or "").casefold()
    return [user for user in users if user.casefold() != main_user]


def _reconfigure_candidate(
    options: Mapping[str, Any], user_input: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Build candidate credentials and validate the matching API secret."""
    candidate = {
        CONF_API_KEY: user_input[CONF_API_KEY],
        CONF_MAIN_USER: options[CONF_MAIN_USER] or user_input[CONF_MAIN_USER],
    }
    if not user_input[CONF_ENABLE_AUTHENTICATION]:
        return candidate, {}
    api_secret = user_input.get(CONF_API_SECRET) or options.get(CONF_API_SECRET)
    if not api_secret or (
        candidate[CONF_API_KEY] != options[CONF_API_KEY]
        and not user_input.get(CONF_API_SECRET)
    ):
        return candidate, {CONF_API_SECRET: "api_secret_required"}
    candidate[CONF_API_SECRET] = api_secret
    return candidate, {}


def _reconfigure_schema(options: Mapping[str, Any]) -> probatio.Schema:
    """Build the credential form for an existing Last.fm entry."""
    schema: dict[probatio.Marker, Any] = {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
        probatio.Required(CONF_ENABLE_AUTHENTICATION): bool,
        probatio.Optional(probatio.Secret(CONF_API_SECRET)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
    if not options[CONF_MAIN_USER]:
        schema[probatio.Required(CONF_MAIN_USER)] = SelectSelector(
            SelectSelectorConfig(options=options[CONF_USERS], custom_value=True)
        )
    return probatio.Schema(schema)


def get_lastfm_user(
    api_key: str,
    username: str,
    check_recent_tracks: bool = True,
    api_secret: str = "",
    session_key: str = "",
) -> tuple[User, dict[str, str]]:
    """Get and validate lastFM User."""
    errors = {}
    try:
        user = LastFMNetwork(
            api_key=api_key, api_secret=api_secret, session_key=session_key
        ).get_user(username)
        user.get_playcount()
        if check_recent_tracks:
            user.get_recent_tracks(limit=1)
    except WSError as error:
        if error.status == ERROR_CODE_PRO_REQUIRED:
            pass
        elif error.status == ERROR_CODE_LOGIN_REQUIRED:
            errors["base"] = "hidden_recent_tracks"
        elif error.details == "User not found":
            errors["base"] = "invalid_account"
        elif (
            error.details
            == "Invalid API key - You must be granted a valid key by last.fm"
        ):
            errors["base"] = "invalid_auth"
        else:
            errors["base"] = "unknown"
    except PyLastError as error:
        _LOGGER.warning(
            "Last.fm validation PyLastError: type=%s error=%r",
            type(error).__name__,
            error,
        )
        errors["base"] = "unknown"
    except Exception:
        _LOGGER.exception("Unexpected exception")
        errors["base"] = "unknown"
    return user, errors


def validate_lastfm_users(
    api_key: str,
    usernames: list[str],
    api_secret: str = "",
    session_key: str = "",
) -> tuple[list[str], dict[str, str]]:
    """Validate list of users. Return tuple of valid users and errors."""
    valid_users = []
    errors = {}
    for username in usernames:
        _, lastfm_errors = get_lastfm_user(
            api_key,
            username,
            api_secret=api_secret,
            session_key=session_key,
        )
        if lastfm_errors:
            errors = lastfm_errors
        else:
            valid_users.append(username)
    return valid_users, errors


def get_user_friends(api_key: str, username: str) -> list[str]:
    """Get the usernames of the friends of a Last.fm user."""
    user = LastFMNetwork(api_key=api_key).get_user(username)
    try:
        return [friend.get_name() for friend in user.get_friends()]
    except WSError as error:
        if error.status == ERROR_CODE_PRO_REQUIRED:
            return []
        raise


def get_web_auth_url(api_key: str, api_secret: str) -> tuple[SessionKeyGenerator, str]:
    """Start web authentication and return the session key generator and auth URL."""
    session_key_generator = SessionKeyGenerator(
        LastFMNetwork(api_key=api_key, api_secret=api_secret)
    )
    return session_key_generator, session_key_generator.get_web_auth_url()


def get_session_key(
    session_key_generator: SessionKeyGenerator, auth_url: str
) -> tuple[str, str] | None:
    """Exchange the web auth token for a session key and username."""
    try:
        return session_key_generator.get_web_auth_session_key_username(auth_url)
    except MalformedResponseError, NetworkError:
        return None
    except WSError as error:
        if str(error.status) in {ERROR_CODE_TOKEN_UNAUTHORIZED, *ERROR_CODES_RETRYABLE}:
            return None
        raise


class LastFmConfigFlowHandler(ConfigFlow, domain=DOMAIN):
    """Config flow handler for LastFm."""

    data: dict[str, Any]
    _auth_url: str
    _authorized_username: str | None = None
    _session_key_lock: asyncio.Lock
    _session_key_error: bool = False
    _session_key_generator: SessionKeyGenerator
    _polling_task: asyncio.Task[None] | None = None
    _original_options: Mapping[str, Any] | None = None

    def __init__(self) -> None:
        """Initialize per-flow credential and session locks."""
        super().__init__()
        self.data = {}
        self._submission_lock = asyncio.Lock()
        self._session_key_lock = asyncio.Lock()

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: LastFMConfigEntry,
    ) -> LastFmOptionsFlowHandler:
        """Get the options flow for this handler."""
        return LastFmOptionsFlowHandler()

    @callback
    @override
    def async_remove(self) -> None:
        """Cancel the session key polling task when the flow is removed."""
        self._cancel_polling_task()

    @callback
    def _cancel_polling_task(self) -> None:
        """Cancel the session key polling task, if any."""
        if self._polling_task:
            self._polling_task.cancel()
            self._polling_task = None

    async def _async_cancel_polling_task(self) -> None:
        """Wait for cancelled polling before replacing authorization state."""
        if (polling_task := self._polling_task) is not None:
            self._cancel_polling_task()
            with suppress(asyncio.CancelledError):
                await polling_task

    @callback
    def _raise_if_removed(self) -> None:
        """Reject an operation if its flow was removed while awaiting I/O."""
        if not any(
            flow["flow_id"] == self.flow_id
            for flow in self.hass.config_entries.flow.async_progress_by_handler(
                DOMAIN, include_uninitialized=True
            )
        ):
            raise UnknownFlow

    @callback
    def _set_session(self, session: tuple[str, str]) -> None:
        """Store a session when it belongs to the configured user."""
        session_key, username = session
        self._authorized_username = username
        if username.casefold() == self.data[CONF_MAIN_USER].casefold():
            self.data[CONF_SESSION_KEY] = session_key

    async def _async_get_session_key(self) -> None:
        """Exchange the token once and record the result."""
        async with self._session_key_lock:
            self._raise_if_removed()
            if self._authorized_username is not None or self._session_key_error:
                return
            try:
                session = await self.hass.async_add_executor_job(
                    get_session_key, self._session_key_generator, self._auth_url
                )
            except PyLastError:
                self._session_key_error = True
            except Exception:
                _LOGGER.exception("Unexpected exception")
                self._session_key_error = True
            else:
                self._raise_if_removed()
                if session is not None:
                    self._set_session(session)

    async def _async_start_web_auth(
        self, data: dict[str, Any] | None = None
    ) -> str | None:
        """Start Last.fm web authentication and return an error key on failure."""
        candidate = (self.data if data is None else data).copy()
        candidate.pop(CONF_SESSION_KEY, None)
        async with self._session_key_lock:
            try:
                (
                    session_key_generator,
                    auth_url,
                ) = await self.hass.async_add_executor_job(
                    get_web_auth_url,
                    candidate[CONF_API_KEY],
                    candidate[CONF_API_SECRET],
                )
            except MalformedResponseError, NetworkError:
                return "cannot_connect"
            except WSError as error:
                status = str(error.status)
                if status in ERROR_CODES_RETRYABLE:
                    return "cannot_connect"
                if status in ERROR_CODES_INVALID_AUTH:
                    return "invalid_auth"
                return "unknown"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                return "unknown"
            await self._async_cancel_polling_task()
            self._raise_if_removed()
            self.data = candidate
            self._session_key_generator = session_key_generator
            self._auth_url = auth_url
            self._authorized_username = None
            self._session_key_error = False
        return None

    async def _async_start_reauth(self) -> ConfigFlowResult:
        """Start reauthentication or show a retryable connection error."""
        if (error := await self._async_start_web_auth()) == "cannot_connect":
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=probatio.Schema({}),
                errors={"base": error},
            )
        if error is not None:
            return self.async_abort(reason="auth_failed")
        return await self.async_step_auth_url()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Initialize user input."""
        errors: dict[str, str] = {}
        if user_input is not None:
            candidate = user_input.copy()
            if not candidate.get(CONF_API_SECRET):
                candidate.pop(CONF_API_SECRET, None)
            _, errors = await self.hass.async_add_executor_job(
                partial(
                    get_lastfm_user,
                    candidate[CONF_API_KEY],
                    candidate[CONF_MAIN_USER],
                    check_recent_tracks=CONF_API_SECRET not in candidate,
                )
            )
            async with self._submission_lock:
                self._raise_if_removed()
                if self.cur_step is not None and self.cur_step["step_id"] != "user":
                    return self.cur_step
                if not errors:
                    if CONF_API_SECRET in candidate:
                        if (
                            error := await self._async_start_web_auth(candidate)
                        ) is None:
                            return await self.async_step_auth_url()
                        errors["base"] = error
                    else:
                        async with self._session_key_lock:
                            await self._async_cancel_polling_task()
                            self._raise_if_removed()
                            self.data = candidate
                        return await self.async_step_friends()
        return self.async_show_form(
            step_id="user",
            errors=errors,
            description_placeholders=PLACEHOLDERS,
            data_schema=self.add_suggested_values_to_schema(CONFIG_SCHEMA, user_input),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication for an invalid Last.fm session."""
        options = self._get_reauth_entry().options
        self._original_options = options
        self.data = {
            CONF_API_KEY: options[CONF_API_KEY],
            CONF_API_SECRET: options[CONF_API_SECRET],
            CONF_MAIN_USER: options[CONF_MAIN_USER],
        }
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for confirmation before starting Last.fm reauthentication."""
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm", data_schema=probatio.Schema({})
            )
        async with self._submission_lock:
            self._raise_if_removed()
            if (
                self.cur_step is not None
                and self.cur_step["step_id"] != "reauth_confirm"
            ):
                return self.cur_step
            return await self._async_start_reauth()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure credentials for an existing Last.fm entry."""
        if user_input is None:
            return await self._async_reconfigure(None)
        async with self._submission_lock:
            return await self._async_reconfigure(user_input)

    async def _async_reconfigure(
        self, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Validate and apply one reconfigure submission."""
        entry = self._get_reconfigure_entry()
        if self._original_options is None:
            if self._async_in_progress(
                include_uninitialized=True, match_context={"entry_id": entry.entry_id}
            ):
                return self.async_abort(
                    reason="already_in_progress",
                    translation_domain=HOMEASSISTANT_DOMAIN,
                )
            self._original_options = entry.options
        if _credentials_changed(entry.options, self._original_options):
            return self.async_abort(reason="configuration_changed")
        self._raise_if_removed()
        options = entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            candidate, errors = _reconfigure_candidate(options, user_input)
            if not errors:
                _, errors = await self.hass.async_add_executor_job(
                    partial(
                        get_lastfm_user,
                        candidate[CONF_API_KEY],
                        candidate[CONF_MAIN_USER],
                        check_recent_tracks=False,
                    )
                )
                if _credentials_changed(entry.options, self._original_options):
                    return self.async_abort(reason="configuration_changed")
                self._raise_if_removed()
            if not errors:
                if CONF_API_SECRET in candidate:
                    if (
                        candidate[CONF_API_KEY] == options[CONF_API_KEY]
                        and candidate[CONF_API_SECRET] == options.get(CONF_API_SECRET)
                        and options.get(CONF_SESSION_KEY)
                    ):
                        candidate[CONF_SESSION_KEY] = options[CONF_SESSION_KEY]
                    else:
                        error = await self._async_start_web_auth(candidate)
                        if _credentials_changed(entry.options, self._original_options):
                            return self.async_abort(reason="configuration_changed")
                        if error is None:
                            return await self.async_step_auth_url()
                        errors["base"] = error
                if not errors:
                    async with self._session_key_lock:
                        await self._async_cancel_polling_task()
                        self.data = candidate
                        return await self.async_step_finish_reconfigure()
            if self.cur_step is not None and self.cur_step["step_id"] != "reconfigure":
                return self.cur_step
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _reconfigure_schema(options),
                user_input
                or {
                    CONF_API_KEY: options[CONF_API_KEY],
                    CONF_ENABLE_AUTHENTICATION: bool(options.get(CONF_SESSION_KEY)),
                },
            ),
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )

    async def async_step_finish_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save validated credentials without replacing the entry or its users."""
        self._raise_if_removed()
        entry = self._get_reconfigure_entry()
        assert self._original_options is not None
        if _credentials_changed(entry.options, self._original_options):
            return self.async_abort(reason="configuration_changed")
        options = {
            **entry.options,
            CONF_API_KEY: self.data[CONF_API_KEY],
            CONF_MAIN_USER: self.data[CONF_MAIN_USER],
        }
        if CONF_SESSION_KEY in self.data:
            options.update(self.data)
        else:
            options.pop(CONF_API_SECRET, None)
            options.pop(CONF_SESSION_KEY, None)
        if any(
            options.get(key) != entry.options.get(key)
            for key in (CONF_API_KEY, CONF_API_SECRET)
        ):
            options.pop(CONF_USER_SESSION_KEYS, None)
        return self.async_update_reload_and_abort(
            entry, options=options, reload_even_if_entry_is_unchanged=False
        )

    async def async_step_auth_url(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Wait for the user to authorize the application on Last.fm."""
        self._raise_if_removed()
        if (
            not self._session_key_error
            and self._authorized_username is None
            and CONF_SESSION_KEY not in self.data
        ):
            if self._polling_task is None:
                self._polling_task = self.hass.async_create_background_task(
                    self._async_poll_for_session_key(),
                    "Polling Last.fm authorization",
                    eager_start=False,
                )
            else:
                # The user continued manually before authorization was detected
                await self._async_get_session_key()
        if CONF_SESSION_KEY in self.data:
            self._cancel_polling_task()
            if self.source == SOURCE_REAUTH:
                next_step_id = "finish_reauth"
            elif self.source == SOURCE_RECONFIGURE:
                next_step_id = "finish_reconfigure"
            else:
                next_step_id = "friends"
            return self.async_external_step_done(next_step_id=next_step_id)
        if self._authorized_username is not None and CONF_SESSION_KEY not in self.data:
            self._cancel_polling_task()
            return self.async_external_step_done(next_step_id="wrong_account")
        if self._session_key_error:
            self._cancel_polling_task()
            return self.async_external_step_done(next_step_id="auth_failed")
        return self.async_external_step(step_id="auth_url", url=self._auth_url)

    async def async_step_finish_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save the replacement Last.fm session key."""
        reauth_entry = self._get_reauth_entry()
        assert self._original_options is not None
        if _credentials_changed(reauth_entry.options, self._original_options):
            return self.async_abort(reason="configuration_changed")
        return self.async_update_reload_and_abort(
            reauth_entry,
            options={
                **reauth_entry.options,
                CONF_SESSION_KEY: self.data[CONF_SESSION_KEY],
            },
        )

    async def async_step_auth_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Abort after a terminal Last.fm authorization failure."""
        return self.async_abort(reason="auth_failed")

    async def async_step_wrong_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Abort when authorization used a different Last.fm account."""
        assert self._authorized_username is not None
        return self.async_abort(
            reason="wrong_account",
            description_placeholders={
                "authorized_user": self._authorized_username,
                "configured_user": self.data[CONF_MAIN_USER],
            },
        )

    async def _async_poll_for_session_key(self) -> None:
        """Poll Last.fm until the user has authorized the application."""
        try:
            for _attempt in range(1, MAX_POLLING_ATTEMPTS + 1):
                await asyncio.sleep(POLLING_INTERVAL)
                await self._async_get_session_key()
                if self._session_key_error or self._authorized_username is not None:
                    if self._polling_task is asyncio.current_task():
                        self._polling_task = None
                    self.hass.async_create_task(self._async_advance_flow())
                    return
        except UnknownFlow:
            return
        finally:
            if self._polling_task is asyncio.current_task():
                self._polling_task = None

    async def _async_advance_flow(self) -> None:
        """Advance the flow after a terminal polling outcome.

        The flow may have been aborted while polling was still running.
        """
        with suppress(UnknownFlow):
            await self.hass.config_entries.flow.async_configure(self.flow_id)

    async def async_step_friends(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Form to select other users and friends."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = self.data.copy()
            users, errors = await self.hass.async_add_executor_job(
                validate_lastfm_users,
                data[CONF_API_KEY],
                user_input[CONF_USERS],
            )
            self._raise_if_removed()
            user_input[CONF_USERS] = users
            if not errors:
                options = {
                    CONF_API_KEY: data[CONF_API_KEY],
                    CONF_MAIN_USER: data[CONF_MAIN_USER],
                    CONF_USERS: [
                        data[CONF_MAIN_USER],
                        *user_input[CONF_USERS],
                    ],
                }
                if CONF_SESSION_KEY in data:
                    options[CONF_API_SECRET] = data[CONF_API_SECRET]
                    options[CONF_SESSION_KEY] = data[CONF_SESSION_KEY]
                return self.async_create_entry(
                    title="LastFM",
                    data={},
                    options=options,
                )
        friends: list[str] = []
        with suppress(PyLastError):
            friends = await self.hass.async_add_executor_job(
                get_user_friends, self.data[CONF_API_KEY], self.data[CONF_MAIN_USER]
            )
        return self.async_show_form(
            step_id="friends",
            errors=errors,
            description_placeholders=PLACEHOLDERS,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_USERS): SelectSelector(
                            SelectSelectorConfig(
                                options=friends, custom_value=True, multiple=True
                            )
                        ),
                    }
                ),
                user_input or {CONF_USERS: []},
            ),
        )


class LastFmOptionsFlowHandler(OptionsFlowWithReload):
    """LastFm Options flow handler."""

    config_entry: LastFMConfigEntry
    _users: list[str]
    _user_session_keys: dict[str, str]
    _username: str
    _auth_url: str
    _session_key_generator: SessionKeyGenerator

    @callback
    def _create_entry(
        self, users: list[str], session_keys: dict[str, str]
    ) -> ConfigFlowResult:
        """Save the users and the session keys of the additional users."""
        data = {**self.config_entry.options, CONF_USERS: users}
        data.pop(CONF_USER_SESSION_KEYS, None)
        if session_keys:
            data[CONF_USER_SESSION_KEYS] = session_keys
        return self.async_create_entry(title="LastFM", data=data)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Initialize form."""
        errors: dict[str, str] = {}
        options = self.config_entry.options
        if user_input is not None:
            users, errors = await self.hass.async_add_executor_job(
                partial(
                    validate_lastfm_users,
                    options[CONF_API_KEY],
                    user_input[CONF_USERS],
                    api_secret=options.get(CONF_API_SECRET, ""),
                    session_key=options.get(CONF_SESSION_KEY, ""),
                )
            )
            if _credentials_changed(self.config_entry.options, options):
                return self.async_abort(reason="configuration_changed")
            user_input[CONF_USERS] = users
            if not errors:
                session_keys = {
                    user: key
                    for user, key in options.get(CONF_USER_SESSION_KEYS, {}).items()
                    if user in users
                }
                if not options.get(CONF_SESSION_KEY) or not _additional_users(
                    options, users
                ):
                    return self._create_entry(users, session_keys)
                self._users = users
                self._user_session_keys = session_keys
                return await self.async_step_scrobble_menu()
        friends: list[str] = []
        if options[CONF_MAIN_USER]:
            with suppress(PyLastError):
                friends = await self.hass.async_add_executor_job(
                    get_user_friends,
                    options[CONF_API_KEY],
                    options[CONF_MAIN_USER],
                )
        return self.async_show_form(
            step_id="init",
            errors=errors,
            description_placeholders={
                "privacy_settings_url": PLACEHOLDERS["privacy_settings_url"]
            },
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_USERS): SelectSelector(
                            SelectSelectorConfig(
                                options=friends, custom_value=True, multiple=True
                            )
                        ),
                    }
                ),
                user_input or options,
            ),
        )

    async def async_step_scrobble_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user authorize more users for scrobbling, or finish."""
        authorized = [*self._user_session_keys]
        if main_user := self.config_entry.options.get(CONF_MAIN_USER):
            authorized.insert(0, main_user)
        return self.async_show_menu(
            step_id="scrobble_menu",
            menu_options=["scrobble_user", "finish"],
            description_placeholders={
                "authorized_users": ", ".join(f"**{user}**" for user in authorized)
                or "–"
            },
        )

    async def async_step_scrobble_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a user to authorize for scrobbling."""
        options = self.config_entry.options
        if user_input is not None:
            try:
                (
                    self._session_key_generator,
                    self._auth_url,
                ) = await self.hass.async_add_executor_job(
                    get_web_auth_url,
                    options[CONF_API_KEY],
                    options[CONF_API_SECRET],
                )
            except PyLastError as err:
                _LOGGER.warning(
                    "Could not start Last.fm authorization: %s",
                    format_lastfm_error(err),
                )
                return await self.async_step_scrobble_failed()
            self._username = user_input[CONF_USERNAME]
            return await self.async_step_authorize()
        return self.async_show_form(
            step_id="scrobble_user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_USERNAME): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=user,
                                    label=(
                                        f"{user} ✓"
                                        if user in self._user_session_keys
                                        else user
                                    ),
                                )
                                for user in _additional_users(options, self._users)
                            ]
                        )
                    )
                }
            ),
        )

    async def async_step_authorize(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Authorize on Last.fm, then store the session key for this user."""
        if user_input is not None:
            try:
                session = await self.hass.async_add_executor_job(
                    get_session_key, self._session_key_generator, self._auth_url
                )
            except PyLastError as err:
                _LOGGER.warning(
                    "Last.fm authorization failed: %s", format_lastfm_error(err)
                )
                return await self.async_step_scrobble_failed()
            if session is None:
                return await self.async_step_scrobble_failed()
            session_key, account = session
            if account.casefold() != self._username.casefold():
                return await self.async_step_scrobble_failed()
            self._user_session_keys = {
                **self._user_session_keys,
                self._username: session_key,
            }
            return await self.async_step_scrobble_menu()
        return self.async_show_form(
            step_id="authorize",
            data_schema=probatio.Schema({}),
            description_placeholders={"auth_url": self._auth_url},
        )

    async def async_step_scrobble_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to retry or go back after a failed authorization."""
        return self.async_show_menu(
            step_id="scrobble_failed",
            menu_options=["scrobble_user", "scrobble_menu"],
        )

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save the options."""
        return self._create_entry(self._users, self._user_session_keys)
