"""Test reconfiguring Last.fm credentials."""

import asyncio
from datetime import timedelta
from threading import Event
from unittest.mock import MagicMock, patch

from pylast import MalformedResponseError, NetworkError, WSError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.lastfm.const import (
    CONF_API_SECRET,
    CONF_ENABLE_AUTHENTICATION,
    CONF_MAIN_USER,
    CONF_SESSION_KEY,
    CONF_USERS,
    DOMAIN,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlowResult,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.util import dt as dt_util

from . import (
    API_KEY,
    API_SECRET,
    AUTH_URL,
    CONF_DATA,
    CONF_DATA_WITH_SESSION_KEY,
    CONF_DATA_WITH_USER_SESSION_KEYS,
    NEW_SESSION_KEY,
    SESSION_KEY,
    USERNAME_1,
    USERNAME_2,
    BlockingAccountUser,
    BlockingUser,
    MockSessionKeyGenerator,
    MockUser,
    patch_setup_entry,
)

FLOW_MODULE = "homeassistant.components.lastfm.config_flow"
SESSION_KEY_GENERATOR_PATH = f"{FLOW_MODULE}.SessionKeyGenerator"
POLLING_INTERVAL_PATH = f"{FLOW_MODULE}.POLLING_INTERVAL"
NEW_API_KEY = "new-api-key"
NEW_API_SECRET = "new-api-secret"
RECONFIGURE_DATA = {
    CONF_API_KEY: API_KEY,
    CONF_ENABLE_AUTHENTICATION: True,
    CONF_API_SECRET: API_SECRET,
}


class BlockingWebAuthGenerator(MockSessionKeyGenerator):
    """Pause token creation while another reconfigure request is submitted."""

    def __init__(self) -> None:
        """Initialize token-creation events."""
        super().__init__()
        self.authorization_started = Event()
        self.authorization_release = Event()

    def get_web_auth_url(self) -> str:
        """Wait before returning the authorization URL."""
        self.authorization_started.set()
        assert self.authorization_release.wait(5)
        return super().get_web_auth_url()


@pytest.mark.parametrize(
    (
        "first_key",
        "first_error",
        "second_key",
        "second_error",
        "first_type",
        "first_errors",
        "second_reason",
    ),
    [
        pytest.param(
            NEW_API_KEY,
            None,
            "invalid-api-key",
            WSError(
                "network",
                "10",
                "Invalid API key - You must be granted a valid key by last.fm",
            ),
            FlowResultType.ABORT,
            {},
            "configuration_changed",
            id="valid_then_invalid",
        ),
        pytest.param(
            "invalid-api-key",
            WSError(
                "network",
                "10",
                "Invalid API key - You must be granted a valid key by last.fm",
            ),
            NEW_API_KEY,
            None,
            FlowResultType.FORM,
            {"base": "invalid_auth"},
            "reconfigure_successful",
            id="invalid_then_valid",
        ),
    ],
)
async def test_reconfigure_overlapping_candidates_are_validated_separately(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    first_key: str,
    first_error: Exception | None,
    second_key: str,
    second_error: Exception | None,
    first_type: FlowResultType,
    first_errors: dict[str, str],
    second_reason: str,
) -> None:
    """Only save the credentials associated with a successful validation."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    first_user = BlockingAccountUser(thrown_error=first_error)
    second_started = asyncio.Event()
    submissions: list[asyncio.Task[ConfigFlowResult]] = []

    async def submit_second() -> ConfigFlowResult:
        """Submit another candidate before the first validation returns."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_API_KEY: second_key,
                CONF_ENABLE_AUTHENTICATION: False,
            },
        )

    with (
        patch(
            "pylast.User",
            side_effect=[first_user, MockUser(thrown_error=second_error)],
        ),
        patch_setup_entry(),
    ):
        submissions.append(
            hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"],
                    user_input={
                        CONF_API_KEY: first_key,
                        CONF_ENABLE_AUTHENTICATION: False,
                    },
                )
            )
        )
        try:
            assert await hass.async_add_executor_job(
                first_user.validation_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_second()))
            await second_started.wait()
            first_user.validation_release.set()
            first_result = await submissions[0]
            second_result = await submissions[1]
        finally:
            first_user.validation_release.set()
            await asyncio.gather(*submissions, return_exceptions=True)
            await hass.async_block_till_done()

    assert config_entry.options == {**CONF_DATA, CONF_API_KEY: NEW_API_KEY}
    assert first_result["type"] is first_type
    assert first_result.get("errors", {}) == first_errors
    assert second_result["reason"] == second_reason


@pytest.mark.parametrize(
    ("entry_fixture", "user_input", "session_username", "expected_options"),
    [
        pytest.param(
            "config_entry",
            RECONFIGURE_DATA,
            USERNAME_1,
            {**CONF_DATA_WITH_SESSION_KEY, CONF_SESSION_KEY: NEW_SESSION_KEY},
            id="enable",
        ),
        pytest.param(
            "imported_config_entry",
            {**RECONFIGURE_DATA, CONF_MAIN_USER: USERNAME_1},
            USERNAME_1,
            {**CONF_DATA_WITH_SESSION_KEY, CONF_SESSION_KEY: NEW_SESSION_KEY},
            id="imported_entry",
        ),
        pytest.param(
            "config_entry",
            RECONFIGURE_DATA,
            USERNAME_1.upper(),
            {**CONF_DATA_WITH_SESSION_KEY, CONF_SESSION_KEY: NEW_SESSION_KEY},
            id="account_case",
        ),
        pytest.param(
            "authenticated_config_entry",
            {**RECONFIGURE_DATA, CONF_API_SECRET: NEW_API_SECRET},
            USERNAME_1,
            {
                **CONF_DATA_WITH_SESSION_KEY,
                CONF_API_SECRET: NEW_API_SECRET,
                CONF_SESSION_KEY: NEW_SESSION_KEY,
            },
            id="replace_secret",
        ),
        pytest.param(
            "authenticated_config_entry",
            {
                **RECONFIGURE_DATA,
                CONF_API_KEY: NEW_API_KEY,
                CONF_API_SECRET: NEW_API_SECRET,
            },
            USERNAME_1,
            {
                **CONF_DATA_WITH_SESSION_KEY,
                CONF_API_KEY: NEW_API_KEY,
                CONF_API_SECRET: NEW_API_SECRET,
                CONF_SESSION_KEY: NEW_SESSION_KEY,
            },
            id="replace_api_account",
        ),
    ],
)
async def test_reconfigure_authorization(
    hass: HomeAssistant,
    hidden_user: MockUser,
    request: pytest.FixtureRequest,
    entry_fixture: str,
    user_input: dict[str, str | bool],
    session_username: str,
    expected_options: dict[str, str | list[str]],
    mock_session_key_generator: MagicMock,
) -> None:
    """Authorize an existing hidden profile without creating another entry."""
    entry: MockConfigEntry = request.getfixturevalue(entry_fixture)
    entry.add_to_hass(hass)
    original_options = dict(entry.options)
    exchange_session = mock_session_key_generator.get_web_auth_session_key_username
    exchange_session.return_value = NEW_SESSION_KEY, session_username
    with (
        patch("pylast.User", return_value=hidden_user),
        patch_setup_entry() as setup_entry,
    ):
        result = await entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert (CONF_MAIN_USER in result["data_schema"].schema) == (
            CONF_MAIN_USER in user_input
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )
        assert result["type"] is FlowResultType.EXTERNAL_STEP
        assert entry.options == original_options
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.EXTERNAL_STEP_DONE
        assert result["step_id"] == "finish_reconfigure"
        assert entry.options == original_options
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done(wait_background_tasks=True)
        exchange_session.assert_called_once_with(AUTH_URL)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.options == expected_options
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    setup_entry.assert_called_once_with(hass, entry)


@pytest.mark.parametrize(
    ("entry_fixture", "user_input", "expected_options"),
    [
        pytest.param(
            "authenticated_config_entry",
            {CONF_API_KEY: API_KEY, CONF_ENABLE_AUTHENTICATION: True},
            CONF_DATA_WITH_SESSION_KEY,
            id="keep_secret",
        ),
        pytest.param(
            "authenticated_config_entry",
            {**RECONFIGURE_DATA, CONF_API_SECRET: ""},
            CONF_DATA_WITH_SESSION_KEY,
            id="blank_secret",
        ),
        pytest.param(
            "authenticated_config_entry",
            {**RECONFIGURE_DATA, CONF_ENABLE_AUTHENTICATION: False},
            CONF_DATA,
            id="disable",
        ),
        pytest.param(
            "authenticated_config_entry",
            {CONF_API_KEY: NEW_API_KEY, CONF_ENABLE_AUTHENTICATION: False},
            {**CONF_DATA, CONF_API_KEY: NEW_API_KEY},
            id="disable_and_replace_key",
        ),
        pytest.param(
            "config_entry",
            {CONF_API_KEY: NEW_API_KEY, CONF_ENABLE_AUTHENTICATION: False},
            {**CONF_DATA, CONF_API_KEY: NEW_API_KEY},
            id="anonymous_key",
        ),
        pytest.param(
            "imported_config_entry",
            {
                CONF_API_KEY: API_KEY,
                CONF_ENABLE_AUTHENTICATION: False,
                CONF_MAIN_USER: USERNAME_1,
            },
            CONF_DATA,
            id="imported_entry",
        ),
        pytest.param(
            "imported_config_entry",
            {
                CONF_API_KEY: NEW_API_KEY,
                CONF_ENABLE_AUTHENTICATION: False,
                CONF_MAIN_USER: USERNAME_2,
            },
            {**CONF_DATA, CONF_API_KEY: NEW_API_KEY, CONF_MAIN_USER: USERNAME_2},
            id="imported_entry_replace_key",
        ),
        pytest.param(
            "scrobble_config_entry",
            {**RECONFIGURE_DATA, CONF_API_SECRET: NEW_API_SECRET},
            USERNAME_1,
            {
                **CONF_DATA_WITH_SESSION_KEY,
                CONF_API_SECRET: NEW_API_SECRET,
                CONF_SESSION_KEY: NEW_SESSION_KEY,
            },
            id="replace_secret_drops_user_keys",
        ),
    ],
)
async def test_reconfigure_without_authorization(
    hass: HomeAssistant,
    hidden_user: MockUser,
    request: pytest.FixtureRequest,
    entry_fixture: str,
    user_input: dict[str, str | bool],
    expected_options: dict[str, str | list[str]],
) -> None:
    """Keep the session or explicitly disable authentication for a hidden profile."""
    entry: MockConfigEntry = request.getfixturevalue(entry_fixture)
    entry.add_to_hass(hass)
    with (
        patch("pylast.User", return_value=hidden_user),
        patch(SESSION_KEY_GENERATOR_PATH) as session_key_generator,
        patch_setup_entry(),
    ):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.options == expected_options
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    session_key_generator.assert_not_called()

    result = await entry.start_reconfigure_flow(hass)
    assert CONF_MAIN_USER not in result["data_schema"].schema


@pytest.mark.parametrize(
    ("entry_fixture", "user_input"),
    [
        pytest.param(
            "config_entry",
            {CONF_API_KEY: API_KEY, CONF_ENABLE_AUTHENTICATION: True},
            id="missing_secret",
        ),
        pytest.param(
            "config_entry",
            {**RECONFIGURE_DATA, CONF_API_SECRET: ""},
            id="empty_secret",
        ),
        pytest.param(
            "authenticated_config_entry",
            {CONF_API_KEY: NEW_API_KEY, CONF_ENABLE_AUTHENTICATION: True},
            id="new_key_requires_secret",
        ),
        pytest.param(
            "scrobble_config_entry",
            {**RECONFIGURE_DATA, CONF_ENABLE_AUTHENTICATION: False},
            CONF_DATA,
            id="disable_drops_user_keys",
        ),
        pytest.param(
            "scrobble_config_entry",
            {CONF_API_KEY: API_KEY, CONF_ENABLE_AUTHENTICATION: True},
            CONF_DATA_WITH_USER_SESSION_KEYS,
            id="keep_secret_keeps_user_keys",
        ),
    ],
)
async def test_reconfigure_requires_matching_secret(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    entry_fixture: str,
    user_input: dict[str, str | bool],
) -> None:
    """Do not pair a new API key with a missing or implicitly retained secret."""
    entry: MockConfigEntry = request.getfixturevalue(entry_fixture)
    entry.add_to_hass(hass)
    original_options = dict(entry.options)
    with patch(SESSION_KEY_GENERATOR_PATH) as session_key_generator:
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_API_SECRET: "api_secret_required"}
    assert entry.options == original_options
    session_key_generator.assert_not_called()


@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(
            WSError("network", "10", "Invalid API key"),
            "invalid_auth",
            id="invalid_key",
        ),
        pytest.param(
            WSError("network", "16", "Service unavailable"),
            "cannot_connect",
            id="service_unavailable",
        ),
        pytest.param(
            NetworkError("network", Exception()), "cannot_connect", id="network"
        ),
    ],
)
async def test_reconfigure_authorization_start_retry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
    error: Exception,
    expected_error: str,
    mock_session_key_generator: MagicMock,
) -> None:
    """Keep the old configuration when starting authorization fails and retry."""
    config_entry.add_to_hass(hass)
    mock_session_key_generator.get_web_auth_url.side_effect = error
    with (
        patch("pylast.User", return_value=default_user),
        patch_setup_entry(),
    ):
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": expected_error}
        assert config_entry.options == CONF_DATA

        mock_session_key_generator.get_web_auth_url.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )
        assert result["type"] is FlowResultType.EXTERNAL_STEP
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert config_entry.options == CONF_DATA_WITH_SESSION_KEY


@pytest.mark.parametrize(
    ("generator", "expected_reason"),
    [
        pytest.param(
            MockSessionKeyGenerator(session_username=USERNAME_2),
            "wrong_account",
            id="wrong_account",
        ),
        pytest.param(
            MockSessionKeyGenerator(
                session_key_error=WSError("network", "15", "Token expired")
            ),
            "auth_failed",
            id="expired_token",
        ),
        pytest.param(
            MockSessionKeyGenerator(session_key_error=Exception()),
            "auth_failed",
            id="unexpected_error",
        ),
    ],
)
async def test_reconfigure_authorization_failure(
    hass: HomeAssistant,
    authenticated_config_entry: MockConfigEntry,
    default_user: MockUser,
    generator: MockSessionKeyGenerator,
    expected_reason: str,
) -> None:
    """Failed credential replacement must preserve the working session."""
    authenticated_config_entry.add_to_hass(hass)
    with (
        patch("pylast.User", return_value=default_user),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
        patch(POLLING_INTERVAL_PATH, 60),
    ):
        result = await authenticated_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={**RECONFIGURE_DATA, CONF_API_SECRET: NEW_API_SECRET},
        )
        assert result["type"] is FlowResultType.EXTERNAL_STEP
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert authenticated_config_entry.options == CONF_DATA_WITH_SESSION_KEY


@pytest.mark.usefixtures("mock_session_key_generator")
async def test_reconfigure_automatic_authorization(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hidden_user: MockUser,
) -> None:
    """Automatic authorization finishes reconfiguration instead of initial setup."""
    config_entry.add_to_hass(hass)
    with (
        patch("pylast.User", return_value=hidden_user),
        patch_setup_entry(),
    ):
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
            "finish_reconfigure"
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert config_entry.options == CONF_DATA_WITH_SESSION_KEY
    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]


async def test_reconfigure_abort(
    hass: HomeAssistant,
    authenticated_config_entry: MockConfigEntry,
    default_user: MockUser,
    mock_session_key_generator: MagicMock,
) -> None:
    """Cancel polling and retain credentials when reconfiguration is abandoned."""
    authenticated_config_entry.add_to_hass(hass)
    exchange_session = mock_session_key_generator.get_web_auth_session_key_username
    with patch("pylast.User", return_value=default_user):
        result = await authenticated_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={**RECONFIGURE_DATA, CONF_API_SECRET: NEW_API_SECRET},
        )
        await hass.async_block_till_done()
        exchange_session.assert_not_called()
        hass.config_entries.flow.async_abort(result["flow_id"])
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done(wait_background_tasks=True)
        exchange_session.assert_not_called()

    assert authenticated_config_entry.options == CONF_DATA_WITH_SESSION_KEY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.parametrize(
    ("user_input", "validation_error"),
    [
        pytest.param(
            {CONF_API_KEY: API_KEY, CONF_ENABLE_AUTHENTICATION: True},
            None,
            id="missing_secret",
        ),
        pytest.param(
            {**RECONFIGURE_DATA, CONF_API_KEY: "invalid-api-key"},
            WSError(
                "network",
                "10",
                "Invalid API key - You must be granted a valid key by last.fm",
            ),
            id="invalid_api_key",
        ),
    ],
)
async def test_reconfigure_queued_invalid_submission_preserves_authorization(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    user_input: dict[str, str | bool],
    validation_error: WSError | None,
) -> None:
    """An invalid queued submission must not replace an active authorization step."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    first_user = BlockingAccountUser()
    second_started = asyncio.Event()
    generator = MockSessionKeyGenerator()
    submissions: list[asyncio.Task[ConfigFlowResult]] = []

    async def submit_second() -> ConfigFlowResult:
        """Queue invalid credentials before the first submission advances."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )

    with (
        patch(
            "pylast.User",
            side_effect=[first_user, MockUser(thrown_error=validation_error)],
        ),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
        patch.object(
            generator,
            "get_web_auth_session_key_username",
            return_value=(SESSION_KEY, USERNAME_1),
        ) as exchange_session,
        patch(POLLING_INTERVAL_PATH, 60),
        patch_setup_entry(),
    ):
        submissions.append(
            hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"], user_input=RECONFIGURE_DATA
                )
            )
        )
        try:
            assert await hass.async_add_executor_job(
                first_user.validation_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_second()))
            await second_started.wait()
            first_user.validation_release.set()
            first_result = await submissions[0]
            assert first_result["type"] is FlowResultType.EXTERNAL_STEP
            second_result = await submissions[1]

            await hass.async_block_till_done()
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)
            exchange_session.assert_called_once_with(AUTH_URL)
            assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
                "finish_reconfigure"
            )
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
            await hass.async_block_till_done()
        finally:
            first_user.validation_release.set()
            await asyncio.gather(*submissions, return_exceptions=True)
            await hass.async_block_till_done()

    assert second_result["type"] is FlowResultType.EXTERNAL_STEP
    assert second_result["step_id"] == "auth_url"
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.options == CONF_DATA_WITH_SESSION_KEY
    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(NetworkError("network", Exception()), id="network"),
        pytest.param(MalformedResponseError("network", Exception()), id="malformed"),
        pytest.param(WSError("network", "16", "Service unavailable"), id="retryable"),
        pytest.param(WSError("network", "10", "Invalid API key"), id="invalid_auth"),
        pytest.param(WSError("network", "6", "Invalid parameters"), id="other_api"),
        pytest.param(RuntimeError, id="unexpected"),
    ],
)
async def test_reconfigure_queued_token_failure_preserves_authorization(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    error: Exception | type[Exception],
) -> None:
    """A failed replacement token must leave the original authorization usable."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    first_user = BlockingAccountUser()
    second_user = BlockingAccountUser()
    second_started = asyncio.Event()
    generator = MockSessionKeyGenerator()
    submissions: list[asyncio.Task[ConfigFlowResult]] = []

    async def submit_second() -> ConfigFlowResult:
        """Queue replacement credentials before authorization starts."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                **RECONFIGURE_DATA,
                CONF_API_KEY: NEW_API_KEY,
                CONF_API_SECRET: NEW_API_SECRET,
            },
        )

    with (
        patch("pylast.User", side_effect=[first_user, second_user]),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
        patch.object(generator, "get_web_auth_url", side_effect=[AUTH_URL, error]),
        patch.object(
            generator,
            "get_web_auth_session_key_username",
            return_value=(SESSION_KEY, USERNAME_1),
        ) as exchange_session,
        patch(POLLING_INTERVAL_PATH, 60),
        patch_setup_entry(),
    ):
        submissions.append(
            hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"], user_input=RECONFIGURE_DATA
                )
            )
        )
        try:
            assert await hass.async_add_executor_job(
                first_user.validation_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_second()))
            await second_started.wait()
            first_user.validation_release.set()
            first_result = await submissions[0]
            assert first_result["type"] is FlowResultType.EXTERNAL_STEP
            assert await hass.async_add_executor_job(
                second_user.validation_started.wait, 5
            )
            second_user.validation_release.set()
            second_result = await submissions[1]
            assert second_result == first_result
            assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
                "auth_url"
            )
            assert config_entry.options == CONF_DATA

            await hass.async_block_till_done()
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)
            exchange_session.assert_called_once_with(AUTH_URL)
            assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
                "finish_reconfigure"
            )
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
            assert result["reason"] == "reconfigure_successful"
            assert config_entry.options == CONF_DATA_WITH_SESSION_KEY
        finally:
            first_user.validation_release.set()
            second_user.validation_release.set()
            await asyncio.gather(*submissions, return_exceptions=True)
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
                hass.config_entries.flow.async_abort(flow["flow_id"])
            await hass.async_block_till_done()


async def test_reconfigure_overlapping_submissions_restart_polling(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Replace polling when overlapping submissions start a second authorization."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    first_user = BlockingAccountUser()
    second_user = BlockingAccountUser()
    second_started = asyncio.Event()
    first_generator = MockSessionKeyGenerator()
    second_generator = MockSessionKeyGenerator()
    replacement_url = f"{AUTH_URL}-replacement"

    async def submit_second() -> ConfigFlowResult:
        """Queue another submission while the first validation is pending."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )

    with (
        patch("pylast.User", side_effect=[first_user, second_user]),
        patch(
            SESSION_KEY_GENERATOR_PATH, side_effect=[first_generator, second_generator]
        ),
        patch.object(
            second_generator, "get_web_auth_url", return_value=replacement_url
        ),
        patch.object(
            first_generator,
            "get_web_auth_session_key_username",
            wraps=first_generator.get_web_auth_session_key_username,
        ) as first_exchange,
        patch.object(
            second_generator,
            "get_web_auth_session_key_username",
            wraps=second_generator.get_web_auth_session_key_username,
        ) as second_exchange,
        patch(POLLING_INTERVAL_PATH, 60),
        patch_setup_entry(),
    ):
        first_submission = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], user_input=RECONFIGURE_DATA
            )
        )
        try:
            assert await hass.async_add_executor_job(
                first_user.validation_started.wait, 5
            )
            second_submission = hass.async_create_task(submit_second())
            await second_started.wait()

            first_user.validation_release.set()
            first_result = await first_submission
            assert first_result["type"] is FlowResultType.EXTERNAL_STEP
            assert first_result["url"] == AUTH_URL

            assert await hass.async_add_executor_job(
                second_user.validation_started.wait, 5
            )
            second_user.validation_release.set()
            second_result = await second_submission
            assert second_result["type"] is FlowResultType.EXTERNAL_STEP
            assert second_result["url"] == replacement_url
            assert config_entry.options == CONF_DATA
            await hass.async_block_till_done()
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)
            first_exchange.assert_not_called()
            second_exchange.assert_called_once_with(replacement_url)
            assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
                "finish_reconfigure"
            )
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
            assert result["reason"] == "reconfigure_successful"
            assert config_entry.options == CONF_DATA_WITH_SESSION_KEY
        finally:
            first_user.validation_release.set()
            second_user.validation_release.set()
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
                hass.config_entries.flow.async_abort(flow["flow_id"])
            await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("polling_ticks", "expected_exchanges"),
    [
        pytest.param((60,), 1, id="one-poll"),
        pytest.param((), 0, id="abort-before-poll"),
    ],
)
async def test_reconfigure_submit_during_polling_cancellation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    polling_ticks: tuple[int, ...],
    expected_exchanges: int,
) -> None:
    """Submit during replacement must not create duplicate polling loops."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    first_user = BlockingAccountUser()
    second_user = BlockingAccountUser()
    second_started = asyncio.Event()
    polling_started = asyncio.Event()
    submissions: list[asyncio.Task[ConfigFlowResult]] = []
    generator = MockSessionKeyGenerator()

    async def submit_second() -> ConfigFlowResult:
        """Queue replacement credentials before the first submission advances."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )

    async def interrupted_sleep(delay: float) -> None:
        """Submit while the cancelled polling loop is unwinding."""
        polling_started.set()
        try:
            await asyncio.sleep(delay)
        finally:
            mock_asyncio.sleep.side_effect = asyncio.sleep
            submissions.append(
                hass.async_create_task(
                    hass.config_entries.flow.async_configure(result["flow_id"])
                )
            )

    with (
        patch("pylast.User", side_effect=[first_user, second_user]),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
        patch.object(
            generator,
            "get_web_auth_session_key_username",
            side_effect=WSError("network", "14", "Token not authorized"),
        ) as exchange_session,
        patch(POLLING_INTERVAL_PATH, 60),
        patch(f"{FLOW_MODULE}.MAX_POLLING_ATTEMPTS", 1),
        patch(
            f"{FLOW_MODULE}.asyncio",
            wraps=asyncio,
            CancelledError=asyncio.CancelledError,
        ) as mock_asyncio,
    ):
        mock_asyncio.sleep.side_effect = interrupted_sleep
        submissions.append(
            hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"], user_input=RECONFIGURE_DATA
                )
            )
        )
        try:
            assert await hass.async_add_executor_job(
                first_user.validation_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_second()))
            await second_started.wait()
            first_user.validation_release.set()
            first_result = await submissions[0]
            assert first_result["type"] is FlowResultType.EXTERNAL_STEP
            await polling_started.wait()
            assert await hass.async_add_executor_job(
                second_user.validation_started.wait, 5
            )
            second_user.validation_release.set()
            second_result = await submissions[1]
            assert second_result["type"] is FlowResultType.EXTERNAL_STEP
            submit_result = await submissions[2]
            assert submit_result["type"] is FlowResultType.EXTERNAL_STEP
            await hass.async_block_till_done()

            calls_before_polling = exchange_session.call_count
            for seconds in polling_ticks:
                async_fire_time_changed(
                    hass, dt_util.utcnow() + timedelta(seconds=seconds)
                )
                await hass.async_block_till_done(wait_background_tasks=True)
            assert (
                exchange_session.call_count == calls_before_polling + expected_exchanges
            )
            assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
                "auth_url"
            )
            assert config_entry.options == CONF_DATA
            hass.config_entries.flow.async_abort(result["flow_id"])
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)
            assert (
                exchange_session.call_count == calls_before_polling + expected_exchanges
            )
        finally:
            mock_asyncio.sleep.side_effect = asyncio.sleep
            first_user.validation_release.set()
            second_user.validation_release.set()
            await asyncio.gather(*submissions, return_exceptions=True)
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
                hass.config_entries.flow.async_abort(flow["flow_id"])
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
            await hass.async_block_till_done(wait_background_tasks=True)


async def test_reconfigure_credentials_changed_with_queued_submit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """A queued Submit must not exchange a token discarded after credentials change."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    first_user = BlockingAccountUser()
    replacement_generator = BlockingWebAuthGenerator()
    second_started = asyncio.Event()
    submit_started = asyncio.Event()
    submissions: list[asyncio.Task[ConfigFlowResult]] = []
    new_options = {**CONF_DATA, CONF_API_KEY: NEW_API_KEY}

    async def submit_second() -> ConfigFlowResult:
        """Queue reconfiguration before the first authorization starts."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )

    async def submit_authorization() -> ConfigFlowResult:
        """Submit while replacement token creation holds the session lock."""
        submit_started.set()
        return await hass.config_entries.flow.async_configure(result["flow_id"])

    with (
        patch("pylast.User", side_effect=[first_user, default_user]),
        patch(
            SESSION_KEY_GENERATOR_PATH,
            side_effect=[MockSessionKeyGenerator(), replacement_generator],
        ),
        patch.object(
            replacement_generator,
            "get_web_auth_session_key_username",
            return_value=(NEW_SESSION_KEY, USERNAME_1),
        ) as exchange_session,
        patch(POLLING_INTERVAL_PATH, 60),
    ):
        submissions.append(
            hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"], user_input=RECONFIGURE_DATA
                )
            )
        )
        try:
            assert await hass.async_add_executor_job(
                first_user.validation_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_second()))
            await second_started.wait()
            first_user.validation_release.set()
            first_result = await submissions[0]
            assert first_result["type"] is FlowResultType.EXTERNAL_STEP
            assert await hass.async_add_executor_job(
                replacement_generator.authorization_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_authorization()))
            await submit_started.wait()
            assert not submissions[2].done()
            hass.config_entries.async_update_entry(config_entry, options=new_options)
            replacement_generator.authorization_release.set()
            second_result = await submissions[1]
            assert second_result["reason"] == "configuration_changed"
            with pytest.raises(UnknownFlow):
                await submissions[2]
            await hass.async_block_till_done(wait_background_tasks=True)
            exchange_session.assert_not_called()
            assert config_entry.options == new_options
            assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        finally:
            first_user.validation_release.set()
            replacement_generator.authorization_release.set()
            await asyncio.gather(*submissions, return_exceptions=True)
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
                hass.config_entries.flow.async_abort(flow["flow_id"])
            await hass.async_block_till_done(wait_background_tasks=True)


async def test_reconfigure_overlapping_submission_during_token_creation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """Token creation and a pending validation must retain the first credential pair."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    generator = BlockingWebAuthGenerator()
    second_user = BlockingAccountUser()
    second_started = asyncio.Event()
    submissions: list[asyncio.Task[ConfigFlowResult]] = []

    async def submit_second() -> ConfigFlowResult:
        """Queue different credentials before the first token is created."""
        second_started.set()
        return await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_API_KEY: "other-api-key",
                CONF_API_SECRET: "other-api-secret",
                CONF_ENABLE_AUTHENTICATION: True,
            },
        )

    with (
        patch("pylast.User", side_effect=[default_user, second_user]),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
        patch(POLLING_INTERVAL_PATH, 60),
        patch_setup_entry(),
    ):
        submissions.append(
            hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"],
                    user_input={
                        CONF_API_KEY: NEW_API_KEY,
                        CONF_API_SECRET: NEW_API_SECRET,
                        CONF_ENABLE_AUTHENTICATION: True,
                    },
                )
            )
        )
        try:
            assert await hass.async_add_executor_job(
                generator.authorization_started.wait, 5
            )
            submissions.append(hass.async_create_task(submit_second()))
            await second_started.wait()
            generator.authorization_release.set()
            first_result = await submissions[0]
            assert first_result["type"] is FlowResultType.EXTERNAL_STEP
            assert await hass.async_add_executor_job(
                second_user.validation_started.wait, 5
            )
            first_result = await hass.config_entries.flow.async_configure(
                result["flow_id"]
            )
            first_result = await hass.config_entries.flow.async_configure(
                result["flow_id"]
            )
            assert first_result["reason"] == "reconfigure_successful"
            assert config_entry.options == {
                **CONF_DATA_WITH_SESSION_KEY,
                CONF_API_KEY: NEW_API_KEY,
                CONF_API_SECRET: NEW_API_SECRET,
                CONF_SESSION_KEY: SESSION_KEY,
            }
            second_user.validation_release.set()
            second_result = await submissions[1]
            assert second_result["reason"] == "configuration_changed"
        finally:
            generator.authorization_release.set()
            second_user.validation_release.set()
            await asyncio.gather(*submissions, return_exceptions=True)
            await hass.async_block_till_done()


@pytest.mark.parametrize(
    "enable_authentication",
    [
        pytest.param(False, id="anonymous"),
        pytest.param(True, id="authenticated"),
    ],
)
async def test_reconfigure_cancelled_during_validation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    enable_authentication: bool,
) -> None:
    """A validation finishing after cancellation must not save credentials."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    user = BlockingAccountUser()
    with (
        patch("pylast.User", return_value=user),
        patch(SESSION_KEY_GENERATOR_PATH) as session_key_generator,
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"],
                user_input={
                    CONF_API_KEY: NEW_API_KEY,
                    CONF_API_SECRET: API_SECRET,
                    CONF_ENABLE_AUTHENTICATION: enable_authentication,
                },
            )
        )
        try:
            assert await hass.async_add_executor_job(user.validation_started.wait, 5)
            hass.config_entries.flow.async_abort(result["flow_id"])
        finally:
            user.validation_release.set()
        with pytest.raises(UnknownFlow):
            await task

    assert config_entry.options == CONF_DATA
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    session_key_generator.assert_not_called()


async def test_reconfigure_refresh_during_validation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Refreshing the form must not queue a stale form result behind authorization."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    user = BlockingAccountUser()
    with (
        patch("pylast.User", return_value=user),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=MockSessionKeyGenerator()),
        patch(POLLING_INTERVAL_PATH, 60),
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], user_input=RECONFIGURE_DATA
            )
        )
        try:
            assert await hass.async_add_executor_job(user.validation_started.wait, 5)
            refresh = await hass.config_entries.flow.async_configure(result["flow_id"])
            assert refresh["type"] is FlowResultType.FORM
            assert refresh["step_id"] == "reconfigure"
        finally:
            user.validation_release.set()
        result = await task
        assert result["type"] is FlowResultType.EXTERNAL_STEP
        assert hass.config_entries.flow.async_get(result["flow_id"])["step_id"] == (
            "auth_url"
        )
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()

    assert config_entry.options == CONF_DATA


async def test_reconfigure_cancelled_during_token_creation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """A late authorization URL must not restart a cancelled flow's polling."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    generator = BlockingWebAuthGenerator()
    with (
        patch("pylast.User", return_value=default_user),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], user_input=RECONFIGURE_DATA
            )
        )
        try:
            assert await hass.async_add_executor_job(
                generator.authorization_started.wait, 5
            )
            hass.config_entries.flow.async_abort(result["flow_id"])
        finally:
            generator.authorization_release.set()
        with pytest.raises(UnknownFlow):
            await task
        await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.options == CONF_DATA
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_reconfigure_credentials_changed_during_token_creation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """Discard a token if stored credentials changed while it was requested."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    generator = BlockingWebAuthGenerator()
    new_options = {**CONF_DATA, CONF_API_KEY: NEW_API_KEY}
    with (
        patch("pylast.User", return_value=default_user),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=generator),
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], user_input=RECONFIGURE_DATA
            )
        )
        try:
            assert await hass.async_add_executor_job(
                generator.authorization_started.wait, 5
            )
            hass.config_entries.async_update_entry(config_entry, options=new_options)
        finally:
            generator.authorization_release.set()
        result = await task
        await hass.async_block_till_done(wait_background_tasks=True)

    assert result["reason"] == "configuration_changed"
    assert config_entry.options == new_options
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(SOURCE_REAUTH, id="reauth"),
        pytest.param(SOURCE_RECONFIGURE, id="reconfigure"),
    ],
)
async def test_reconfigure_rejects_concurrent_credentials_flow(
    hass: HomeAssistant,
    authenticated_config_entry: MockConfigEntry,
    source: str,
) -> None:
    """Only one credential flow may run for an entry at a time."""
    authenticated_config_entry.add_to_hass(hass)
    with (
        patch(SESSION_KEY_GENERATOR_PATH, return_value=MockSessionKeyGenerator()),
        patch(POLLING_INTERVAL_PATH, 60),
    ):
        pending = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": authenticated_config_entry.entry_id},
        )
        result = await authenticated_config_entry.start_reconfigure_flow(hass)
        hass.config_entries.flow.async_abort(pending["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"
    assert authenticated_config_entry.options == CONF_DATA_WITH_SESSION_KEY


@pytest.mark.usefixtures("mock_session_key_generator")
async def test_reconfigure_preserves_users_changed_during_authorization(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """A users options save during authorization must survive credential updates."""
    config_entry.add_to_hass(hass)
    with (
        patch("pylast.User", return_value=default_user),
        patch_setup_entry(),
    ):
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )
        options_result = await hass.config_entries.options.async_init(
            config_entry.entry_id
        )
        options_result = await hass.config_entries.options.async_configure(
            options_result["flow_id"], user_input={CONF_USERS: [USERNAME_1]}
        )
        assert options_result["type"] is FlowResultType.CREATE_ENTRY
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert config_entry.options == {
        **CONF_DATA_WITH_SESSION_KEY,
        CONF_USERS: [USERNAME_1],
    }


async def test_options_save_cannot_restore_credentials_after_reconfigure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    default_user: MockUser,
) -> None:
    """Reject an options save validated with credentials replaced while it waited."""
    config_entry.add_to_hass(hass)
    user = BlockingUser()
    with (
        patch("pylast.User", return_value=default_user),
        patch(SESSION_KEY_GENERATOR_PATH, return_value=MockSessionKeyGenerator()),
        patch(POLLING_INTERVAL_PATH, 60),
        patch_setup_entry(),
    ):
        options_result = await hass.config_entries.options.async_init(
            config_entry.entry_id
        )
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_DATA
        )
        with patch("pylast.User", return_value=user):
            options_task = hass.async_create_task(
                hass.config_entries.options.async_configure(
                    options_result["flow_id"], user_input={CONF_USERS: [USERNAME_1]}
                )
            )
            try:
                assert await hass.async_add_executor_job(
                    user.validation_started.wait, 5
                )
                result = await hass.config_entries.flow.async_configure(
                    result["flow_id"]
                )
                result = await hass.config_entries.flow.async_configure(
                    result["flow_id"]
                )
            finally:
                user.validation_release.set()
            options_result = await options_task
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert options_result["type"] is FlowResultType.ABORT
    assert options_result["reason"] == "configuration_changed"
    assert config_entry.options == CONF_DATA_WITH_SESSION_KEY


async def test_reconfigure_rejects_credentials_changed_before_submit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Do not submit a credential form for a configuration that has changed."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    new_options = {**CONF_DATA, CONF_API_KEY: NEW_API_KEY}
    hass.config_entries.async_update_entry(config_entry, options=new_options)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=RECONFIGURE_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "configuration_changed"
    assert config_entry.options == new_options


async def test_reconfigure_rejects_credentials_changed_during_validation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Reject stale validation before requesting an authorization token."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    user = BlockingAccountUser()
    new_options = {**CONF_DATA, CONF_API_KEY: NEW_API_KEY}
    with (
        patch("pylast.User", return_value=user),
        patch(SESSION_KEY_GENERATOR_PATH) as session_key_generator,
    ):
        task = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"], user_input=RECONFIGURE_DATA
            )
        )
        try:
            assert await hass.async_add_executor_job(user.validation_started.wait, 5)
            hass.config_entries.async_update_entry(config_entry, options=new_options)
        finally:
            user.validation_release.set()
        result = await task

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "configuration_changed"
    assert config_entry.options == new_options
    session_key_generator.assert_not_called()


@pytest.mark.parametrize(
    ("source", "user_input"),
    [
        pytest.param(SOURCE_REAUTH, {}, id="reauth"),
        pytest.param(
            SOURCE_RECONFIGURE,
            {**RECONFIGURE_DATA, CONF_API_SECRET: NEW_API_SECRET},
            id="reconfigure",
        ),
    ],
)
async def test_authorization_rejects_credentials_changed_before_finish(
    hass: HomeAssistant,
    authenticated_config_entry: MockConfigEntry,
    default_user: MockUser,
    source: str,
    user_input: dict[str, str | bool],
) -> None:
    """An authorization result must not replace credentials changed during the flow."""
    authenticated_config_entry.add_to_hass(hass)
    new_options = {**CONF_DATA_WITH_SESSION_KEY, CONF_API_KEY: NEW_API_KEY}
    with (
        patch("pylast.User", return_value=default_user),
        patch(
            SESSION_KEY_GENERATOR_PATH,
            return_value=MockSessionKeyGenerator(session_key=NEW_SESSION_KEY),
        ),
        patch(POLLING_INTERVAL_PATH, 60),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": authenticated_config_entry.entry_id},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )
        assert result["type"] is FlowResultType.EXTERNAL_STEP
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        hass.config_entries.async_update_entry(
            authenticated_config_entry, options=new_options
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "configuration_changed"
    assert authenticated_config_entry.options == new_options
