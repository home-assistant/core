"""Config flow tests for Fish Audio."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fishaudio import AuthenticationError, FishAudioError
from fishaudio.exceptions import (
    APIError,
    NotFoundError,
    PermissionError as FishAudioPermissionError,
    RateLimitError,
    ServerError,
)
from fishaudio.resources import AsyncAccountClient, AsyncVoicesClient
from fishaudio.types.account import Credits
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.fish_audio.const import (
    CONF_BACKEND,
    CONF_LATENCY,
    CONF_SELF_ONLY,
    CONF_SORT_BY,
    CONF_SPEED,
    CONF_TITLE,
    CONF_USER_ID,
    CONF_VOICE_ID,
    DOMAIN,
)
from homeassistant.components.fish_audio.types import FishAudioData
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentryData,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY, CONF_LANGUAGE, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import MOCK_CREDITS, MOCK_VOICES, mock_voice


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_happy_path(
    hass: HomeAssistant, mock_fishaudio_client: AsyncMock
) -> None:
    """Test the full user flow happy path."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "test-key"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Fish Audio"
    assert result["data"] == {CONF_API_KEY: "test-key", CONF_USER_ID: "test_user"}
    assert result["result"].unique_id == "test_user"


@pytest.mark.parametrize(
    ("side_effect", "error_base"),
    [
        (FishAudioError("Connection error"), "cannot_connect"),
        (AuthenticationError(401, "Invalid API key"), "invalid_auth"),
        (Exception("Unexpected error"), "unknown"),
    ],
)
async def test_user_flow_api_error(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    error_base: str,
) -> None:
    """Test user flow with API errors during validation and recovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    # Simulate the error
    mock_fishaudio_client.account.get_credits.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "bad-key"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error_base}

    mock_setup_entry.assert_not_called()

    # Clear the error and retry successfully
    mock_fishaudio_client.account.get_credits.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "test-key"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Fish Audio"
    assert result["data"] == {CONF_API_KEY: "test-key", CONF_USER_ID: "test_user"}
    assert result["result"].unique_id == "test_user"

    mock_setup_entry.assert_called_once()


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test that the user flow is aborted if already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "test-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry", "mock_fishaudio_client")
async def test_reauth_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reauthentication flow."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"


async def test_reauth_after_rejected_key_at_setup(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication loads an account whose key was rejected at setup."""
    mock_config_entry.add_to_hass(hass)
    mock_fishaudio_client.account.get_credits.side_effect = AuthenticationError(
        401, "Invalid API key"
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    reauth_flows = list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(reauth_flows) == 1

    mock_fishaudio_client.account.get_credits.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        reauth_flows[0]["flow_id"], user_input={CONF_API_KEY: "new-api-key"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("side_effect", "error_base"),
    [
        pytest.param(
            FishAudioError("Connection error"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            AuthenticationError(401, "Invalid API key"),
            "invalid_auth",
            id="invalid_auth",
        ),
        pytest.param(Exception("Unexpected error"), "unknown", id="unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_fishaudio_client: AsyncMock,
    side_effect: Exception,
    error_base: str,
) -> None:
    """Test reauthentication flow errors and recovery."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)

    mock_fishaudio_client.account.get_credits.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "bad-key"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error_base}

    mock_fishaudio_client.account.get_credits.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow_wrong_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_fishaudio_client: AsyncMock,
) -> None:
    """Test reauthentication with an API key from a different account."""
    mock_config_entry.add_to_hass(hass)
    mock_fishaudio_client.account.get_credits.return_value = MagicMock(
        spec=Credits, user_id="other_user"
    )

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "other-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data[CONF_API_KEY] == "test-api-key"


async def test_subflow_happy_path(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the full subflow happy path."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_TITLE: "",
            CONF_LANGUAGE: "en",
            CONF_SORT_BY: "task_count",
            CONF_SELF_ONLY: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "model"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-alpha",
            CONF_BACKEND: "s1",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.5,
            CONF_NAME: "My Custom Voice",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "My Custom Voice"
    assert result["data"][CONF_VOICE_ID] == "voice-alpha"
    assert result["data"][CONF_BACKEND] == "s1"
    assert result["data"][CONF_LATENCY] == "balanced"
    assert result["data"][CONF_SPEED] == 1.5
    assert result["unique_id"] == "voice-alpha-s1"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 3  # Two originals + new one


async def test_subflow_cannot_connect(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the subflow when fetching models fails."""
    mock_fishaudio_client.voices.list.side_effect = FishAudioError("API Error")

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_LANGUAGE: "en"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_subflow_no_models_found(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the subflow when no voices are found."""
    mock_fishaudio_client.voices.list.return_value = AsyncMock(items=[])

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_LANGUAGE: "en"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_models_found"


async def test_subflow_reconfigure(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring an existing TTS subentry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    subentry = list(mock_config_entry.subentries.values())[0]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "model"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-gamma",
            CONF_BACKEND: "s1",
            CONF_LATENCY: "normal",
            CONF_SPEED: 1.3,
            CONF_NAME: "Updated Voice",
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[subentry.subentry_id].data[CONF_SPEED] == 1.3


async def test_subflow_reconfigure_already_configured(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring a TTS subentry to match an existing one."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    # Try to reconfigure the first subentry to match the second
    # one (which already exists)
    first_subentry = [
        s for s in mock_config_entry.subentries.values() if s.title == "Test Voice"
    ][0]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": first_subentry.subentry_id},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "model"

    # Try to set the same voice_id and backend as the second subentry
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-beta",
            CONF_BACKEND: "s1",
            CONF_LATENCY: "normal",
            CONF_NAME: "Test Voice Updated",
        },
    )

    # Should abort because this combination already exists
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_subflow_entry_not_loaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test creating a TTS subentry when the parent entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_model_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the model dropdown offers Fish Audio's current models."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_TITLE: "",
            CONF_LANGUAGE: "en",
            CONF_SORT_BY: "task_count",
            CONF_SELF_ONLY: False,
        },
    )
    assert result["step_id"] == "model"

    schema = result["data_schema"].schema
    backend_key = next(key for key in schema if key == CONF_BACKEND)
    assert backend_key.default() == "s3-pro"
    labels = {
        option["value"]: option["label"]
        for option in schema[backend_key].config["options"]
    }
    assert list(labels) == [
        "s3-pro",
        "s3-pro-free",
        "drama-3",
        "s2.1-pro",
        "s2-pro",
        "s1",
    ]
    assert labels["s3-pro"] == "S3 Pro"
    assert labels["s2.1-pro"] == "S2.1 Pro"


async def _start_add_by_id(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> SubentryFlowResult:
    """Set up the account and open the "Enter a voice ID" step."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["init", "voice_id"]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "voice_id"}
    )
    assert result["step_id"] == "voice_id"
    return result


async def test_subflow_add_by_voice_id(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test adding a voice by ID skips the search and names it after the voice."""
    result = await _start_add_by_id(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "  voice-delta  "}
    )

    mock_fishaudio_client.voices.get.assert_awaited_once_with("voice-delta")
    mock_fishaudio_client.voices.list.assert_not_called()
    assert result["step_id"] == "model"
    schema = result["data_schema"].schema
    voice_key = next(key for key in schema if key == CONF_VOICE_ID)
    assert schema[voice_key].config["options"] == [
        {"value": "voice-delta", "label": "Voice voice-delta"}
    ]
    name_key = next(key for key in schema if key == CONF_NAME)
    assert name_key.default() == "Voice voice-delta"
    assert "search_again" not in schema

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-delta",
            CONF_BACKEND: "s2-pro",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.0,
            CONF_NAME: "Delta",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Delta"
    assert result["data"][CONF_VOICE_ID] == "voice-delta"
    assert result["unique_id"] == "voice-delta-s2-pro"


@pytest.mark.parametrize(
    ("side_effect", "errors"),
    [
        pytest.param(
            NotFoundError(404, "Not found"),
            {CONF_VOICE_ID: "voice_not_found"},
            id="not-found",
        ),
        pytest.param(
            APIError(400, "Bad request"),
            {CONF_VOICE_ID: "voice_not_found"},
            id="bad-request",
        ),
        pytest.param(
            ServerError(500, "Server error"), {"base": "cannot_connect"}, id="server"
        ),
        pytest.param(
            FishAudioError("Network error"), {"base": "cannot_connect"}, id="network"
        ),
        pytest.param(
            AuthenticationError(401, "Invalid key"),
            {"base": "invalid_auth"},
            id="invalid-auth",
        ),
        pytest.param(
            FishAudioPermissionError(403, "Forbidden"),
            {CONF_VOICE_ID: "voice_not_allowed"},
            id="forbidden",
        ),
        pytest.param(
            RateLimitError(429, "Too many requests"),
            {"base": "rate_limited"},
            id="rate-limited",
        ),
        pytest.param(Exception("Unexpected"), {"base": "unknown"}, id="unexpected"),
        pytest.param(
            lambda voice_id: mock_voice(voice_id, "svc"),
            {CONF_VOICE_ID: "not_tts_voice"},
            id="singing-voice",
        ),
    ],
)
async def test_subflow_add_by_voice_id_errors(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Any,
    errors: dict[str, str],
) -> None:
    """Test a voice ID Fish Audio can't use shows an error, then recovers."""
    result = await _start_add_by_id(hass, mock_config_entry)

    mock_fishaudio_client.voices.get.side_effect = side_effect
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-typo"}
    )
    assert result["step_id"] == "voice_id"
    assert result["errors"] == errors

    mock_fishaudio_client.voices.get.side_effect = mock_voice
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-delta"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-delta",
            CONF_BACKEND: "s2.1-pro",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.0,
            CONF_NAME: "Delta",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subflow_typed_voice_is_checked(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a voice typed into the voice dropdown is checked with Fish Audio."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_TITLE: "",
            CONF_LANGUAGE: "en",
            CONF_SORT_BY: "task_count",
            CONF_SELF_ONLY: False,
        },
    )
    settings = {
        CONF_BACKEND: "s2.1-pro",
        CONF_LATENCY: "balanced",
        CONF_SPEED: 1.0,
        CONF_NAME: "Mine",
    }

    mock_fishaudio_client.voices.get.side_effect = NotFoundError(404, "Not found")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-typo", **settings}
    )
    assert result["errors"] == {CONF_VOICE_ID: "voice_not_found"}

    # A voice from the search results needs no extra lookup.
    mock_fishaudio_client.voices.get.reset_mock()
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-alpha", **settings}
    )
    mock_fishaudio_client.voices.get.assert_not_called()
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_reconfigure_shows_current_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure opens the current settings and can rename the voice."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    subentry = list(mock_config_entry.subentries.values())[0]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
    )

    schema = result["data_schema"].schema
    voice_key = next(key for key in schema if key == CONF_VOICE_ID)
    assert voice_key.default() == "voice-123"
    assert schema[voice_key].config["options"] == [
        {"value": "voice-123", "label": "Voice voice-123"}
    ]
    name_key = next(key for key in schema if key == CONF_NAME)
    assert name_key.default() == "Test Voice"
    assert "search_again" in schema

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-123",
            CONF_BACKEND: "drama-3",
            CONF_LATENCY: "normal",
            CONF_SPEED: 1.0,
            CONF_NAME: "Renamed Voice",
        },
    )

    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[subentry.subentry_id]
    assert subentry.title == "Renamed Voice"
    assert subentry.data[CONF_BACKEND] == "drama-3"


async def test_subflow_reconfigure_voice_lookup_fails(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test settings still open, showing the raw ID, if the voice can't be fetched."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    subentry = list(mock_config_entry.subentries.values())[0]

    mock_fishaudio_client.voices.get.side_effect = ServerError(500, "Server error")
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
    )

    assert result["step_id"] == "model"
    schema = result["data_schema"].schema
    voice_key = next(key for key in schema if key == CONF_VOICE_ID)
    assert schema[voice_key].config["options"] == [
        {"value": "voice-123", "label": "voice-123"}
    ]


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_reconfigure_search_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure can still search for a different voice."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    subentry = list(mock_config_entry.subentries.values())[0]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-123",
            CONF_BACKEND: "s2.1-pro",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.0,
            CONF_NAME: "Test Voice",
            "search_again": True,
        },
    )
    assert result["step_id"] == "init"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_TITLE: "Alpha",
            CONF_LANGUAGE: "en",
            CONF_SORT_BY: "task_count",
            CONF_SELF_ONLY: False,
        },
    )
    assert result["step_id"] == "model"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-alpha",
            CONF_BACKEND: "s2.1-pro",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.0,
            CONF_NAME: "Alpha Voice",
        },
    )
    assert result["reason"] == "reconfigure_successful"
    assert (
        mock_config_entry.subentries[subentry.subentry_id].data[CONF_VOICE_ID]
        == "voice-alpha"
    )


async def test_subflow_reconfigure_entry_not_loaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring a voice while the account is not loaded."""
    mock_config_entry.add_to_hass(hass)
    subentry = list(mock_config_entry.subentries.values())[0]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


async def _start_reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry, subentry_id: str
) -> SubentryFlowResult:
    """Set up the entry and open a voice's settings."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, "tts"),
        context={"source": "reconfigure", "subentry_id": subentry_id},
    )


def _entry_with_voice(
    backend: str,
    unique_id: str,
    title: str = "Old Voice",
    other_voices: list[ConfigSubentryData] | None = None,
) -> MockConfigEntry:
    """Return an account entry with one voice, and optionally others."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "test-api-key"},
        unique_id="test_user",
        version=1,
        minor_version=2,
        subentries_data=[
            ConfigSubentryData(
                data={
                    CONF_VOICE_ID: "voice-123",
                    CONF_BACKEND: backend,
                    CONF_LATENCY: "balanced",
                    CONF_SPEED: 1.0,
                    CONF_NAME: "Old Voice",
                },
                subentry_type="tts",
                title=title,
                subentry_id="voice-subentry",
                unique_id=unique_id,
            ),
            *(other_voices or []),
        ],
    )


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_reconfigure_keeps_retired_model(hass: HomeAssistant) -> None:
    """Test a voice saved with a model no longer offered can still be changed."""
    entry = _entry_with_voice("speech-1.6", "voice-123-speech-1.6")
    result = await _start_reconfigure(hass, entry, "voice-subentry")

    schema = result["data_schema"].schema
    backend_key = next(key for key in schema if key == CONF_BACKEND)
    assert backend_key.default() == "speech-1.6"
    assert {"value": "speech-1.6", "label": "speech-1.6"} in schema[backend_key].config[
        "options"
    ]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-123",
            CONF_BACKEND: "speech-1.6",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.2,
            CONF_NAME: "Old Voice",
        },
    )
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["voice-subentry"]
    assert subentry.data[CONF_BACKEND] == "speech-1.6"
    assert subentry.data[CONF_SPEED] == 1.2


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_reconfigure_uses_current_title(hass: HomeAssistant) -> None:
    """Test a rename made outside the flow is not undone by reconfiguring."""
    entry = _entry_with_voice("s3-pro", "voice-123-s3-pro", title="Renamed Voice")
    result = await _start_reconfigure(hass, entry, "voice-subentry")

    schema = result["data_schema"].schema
    name_key = next(key for key in schema if key == CONF_NAME)
    assert name_key.default() == "Renamed Voice"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-123",
            CONF_BACKEND: "s3-pro",
            CONF_LATENCY: "normal",
            CONF_SPEED: 1.0,
            CONF_NAME: "Renamed Voice",
        },
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries["voice-subentry"].title == "Renamed Voice"


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_reconfigure_keeps_unique_id(hass: HomeAssistant) -> None:
    """Test an unchanged voice and model keep the voice's existing unique ID.

    A migrated voice can keep its old ID when the new one was already taken.
    """
    entry = _entry_with_voice(
        "s3-pro-free",
        "voice-123-s2.1-pro-free",
        other_voices=[
            ConfigSubentryData(
                data={
                    CONF_VOICE_ID: "voice-123",
                    CONF_BACKEND: "s3-pro-free",
                    CONF_LATENCY: "balanced",
                },
                subentry_type="tts",
                title="Other Voice",
                unique_id="voice-123-s3-pro-free",
            )
        ],
    )
    result = await _start_reconfigure(hass, entry, "voice-subentry")

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-123",
            CONF_BACKEND: "s3-pro-free",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.5,
            CONF_NAME: "Old Voice",
        },
    )
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["voice-subentry"]
    assert subentry.unique_id == "voice-123-s2.1-pro-free"
    assert subentry.data[CONF_SPEED] == 1.5


def _reauth_started(hass: HomeAssistant) -> bool:
    """Return whether a reauthentication flow was started."""
    return any(
        flow["context"]["source"] == SOURCE_REAUTH
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_subflow_reconfigure_invalid_auth(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a rejected API key while opening a voice starts reauthentication."""
    mock_fishaudio_client.voices.get.side_effect = AuthenticationError(401, "Invalid")
    subentry = list(mock_config_entry.subentries.values())[0]
    result = await _start_reconfigure(hass, mock_config_entry, subentry.subentry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_auth"
    assert _reauth_started(hass)


async def test_subflow_add_by_voice_id_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a rejected API key while checking a voice ID starts reauthentication."""
    result = await _start_add_by_id(hass, mock_config_entry)

    mock_fishaudio_client.voices.get.side_effect = AuthenticationError(401, "Invalid")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-delta"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert _reauth_started(hass)

    mock_fishaudio_client.voices.get.side_effect = mock_voice
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-delta"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "voice-delta",
            CONF_BACKEND: "s3-pro",
            CONF_LATENCY: "balanced",
            CONF_SPEED: 1.0,
            CONF_NAME: "Delta",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("side_effect", "reason", "reauth"),
    [
        (AuthenticationError(401, "Invalid"), "invalid_auth", True),
        (FishAudioError("Network error"), "cannot_connect", False),
        (Exception("Unexpected"), "unknown", False),
    ],
)
async def test_subflow_search_errors(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    reason: str,
    reauth: bool,
) -> None:
    """Test a failed voice search aborts, starting reauth for a rejected key."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )

    mock_fishaudio_client.voices.list.side_effect = side_effect
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_TITLE: "",
            CONF_LANGUAGE: "en",
            CONF_SORT_BY: "task_count",
            CONF_SELF_ONLY: False,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert _reauth_started(hass) is reauth


async def test_subflow_uses_client_after_reauth(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an open flow uses the account's new client after reauthentication."""
    result = await _start_add_by_id(hass, mock_config_entry)

    mock_fishaudio_client.voices.get.side_effect = AuthenticationError(401, "Invalid")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-delta"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    await hass.async_block_till_done()
    reauth_flows = list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(reauth_flows) == 1

    # The new key gets a new client when the account reloads.
    new_client = MagicMock()
    new_client.account = AsyncMock(spec=AsyncAccountClient)
    new_client.account.get_credits.return_value = MOCK_CREDITS
    new_client.voices = AsyncMock(spec=AsyncVoicesClient)
    new_client.voices.get.side_effect = mock_voice
    with (
        patch(
            "homeassistant.components.fish_audio.AsyncFishAudio",
            return_value=new_client,
        ),
        patch(
            "homeassistant.components.fish_audio.config_flow.AsyncFishAudio",
            return_value=new_client,
        ),
    ):
        reauth = await hass.config_entries.flow.async_configure(
            reauth_flows[0]["flow_id"], user_input={CONF_API_KEY: "new-api-key"}
        )
        await hass.async_block_till_done()
    assert reauth["reason"] == "reauth_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.client is new_client

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_VOICE_ID: "voice-delta"}
    )
    assert result["step_id"] == "model"
    new_client.voices.get.assert_awaited_once_with("voice-delta")


@pytest.mark.parametrize(
    ("menu_choice", "user_input"),
    [
        pytest.param("voice_id", {CONF_VOICE_ID: "voice-delta"}, id="voice-id"),
        pytest.param("init", {}, id="search"),
    ],
)
async def test_subflow_parent_unloaded_while_open(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    menu_choice: str,
    user_input: dict[str, Any],
) -> None:
    """Test a voice step aborts if the account is unloaded while it is open."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": menu_choice}
    )
    assert result["step_id"] == menu_choice

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
    mock_fishaudio_client.voices.get.assert_not_called()
    mock_fishaudio_client.voices.list.assert_not_called()


async def test_subflow_model_parent_unloaded_while_open(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the voice settings form aborts if the account is unloaded meanwhile."""
    subentry_id = next(
        subentry.subentry_id
        for subentry in mock_config_entry.subentries.values()
        if subentry.title == "Test Voice"
    )
    result = await _start_reconfigure(hass, mock_config_entry, subentry_id)
    assert result["step_id"] == "model"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_fishaudio_client.voices.get.reset_mock()

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_VOICE_ID: "typed-voice-id",
            CONF_BACKEND: "s1",
            CONF_LATENCY: "normal",
            CONF_NAME: "Test Voice",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
    mock_fishaudio_client.voices.get.assert_not_called()


def _entry_with_migrated_voice() -> MockConfigEntry:
    """Return an account with a migrated voice and another voice.

    The migrated voice uses s3-pro-free, but its unique ID still names its
    old model.
    """
    return _entry_with_voice(
        "s3-pro-free",
        "voice-123-s2.1-pro-free",
        other_voices=[
            ConfigSubentryData(
                data={
                    CONF_VOICE_ID: "voice-456",
                    CONF_BACKEND: "s1",
                    CONF_LATENCY: "balanced",
                },
                subentry_type="tts",
                title="Other Voice",
                subentry_id="other-subentry",
                unique_id="voice-456-s1",
            )
        ],
    )


DUPLICATE_OF_MIGRATED_VOICE = {
    CONF_VOICE_ID: "voice-123",
    CONF_BACKEND: "s3-pro-free",
    CONF_LATENCY: "balanced",
    CONF_NAME: "Duplicate Voice",
}


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_add_rejects_pair_of_migrated_voice(
    hass: HomeAssistant,
) -> None:
    """Test a voice and model already used by a migrated voice can't be added."""
    entry = _entry_with_migrated_voice()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "tts"), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "init"}
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["step_id"] == "model"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=DUPLICATE_OF_MIGRATED_VOICE
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(entry.subentries) == 2


@pytest.mark.usefixtures("mock_fishaudio_client")
async def test_subflow_reconfigure_rejects_pair_of_migrated_voice(
    hass: HomeAssistant,
) -> None:
    """Test a voice can't be changed to the voice and model of a migrated one."""
    entry = _entry_with_migrated_voice()
    result = await _start_reconfigure(hass, entry, "other-subentry")
    assert result["step_id"] == "model"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=DUPLICATE_OF_MIGRATED_VOICE
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.subentries["other-subentry"].data[CONF_VOICE_ID] == "voice-456"


LOOKUPS = [
    pytest.param("voice_id", {CONF_VOICE_ID: "voice-delta"}, id="voice-id"),
    pytest.param("init", {}, id="search"),
]


async def _start_lookup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, menu_choice: str
) -> SubentryFlowResult:
    """Set up the account and open the voice ID or search step."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "tts"),
        context={"source": SOURCE_USER},
    )
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": menu_choice}
    )


def _reject_after_reauth(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    unload: bool,
) -> MagicMock:
    """Make lookups fail as if another flow replaced the key meanwhile.

    Returns the new client.
    """
    new_client = MagicMock()
    new_client.voices = AsyncMock(spec=AsyncVoicesClient)
    new_client.voices.get.side_effect = mock_voice
    new_client.voices.list.return_value = AsyncMock(items=MOCK_VOICES)

    async def rejected_after_reauth(*_args: Any, **_kwargs: Any) -> None:
        mock_config_entry.runtime_data = FishAudioData(new_client)
        if unload:
            mock_config_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        raise AuthenticationError(401, "Invalid")

    mock_fishaudio_client.voices.get.side_effect = rejected_after_reauth
    mock_fishaudio_client.voices.list.side_effect = rejected_after_reauth
    return new_client


@pytest.mark.parametrize(("menu_choice", "user_input"), LOOKUPS)
async def test_subflow_lookup_rejected_for_replaced_key(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    menu_choice: str,
    user_input: dict[str, Any],
) -> None:
    """Test a lookup rejected for a key replaced meanwhile is retried, without reauth.

    Another flow can reauthenticate the account while a lookup is running.
    """
    result = await _start_lookup(hass, mock_config_entry, menu_choice)
    new_client = _reject_after_reauth(
        hass, mock_fishaudio_client, mock_config_entry, unload=False
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )
    await hass.async_block_till_done()

    assert result["step_id"] == "model"
    assert new_client.voices.get.await_count + new_client.voices.list.await_count == 1
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    ("menu_choice", "user_input", "expected"),
    [
        pytest.param(
            "voice_id",
            {CONF_VOICE_ID: "voice-delta"},
            {"errors": {"base": "cannot_connect"}},
            id="voice-id",
        ),
        pytest.param("init", {}, {"reason": "cannot_connect"}, id="search"),
    ],
)
async def test_subflow_lookup_rejected_while_account_unloads(
    hass: HomeAssistant,
    mock_fishaudio_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    menu_choice: str,
    user_input: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test a lookup rejected for a replaced key while the account unloads.

    Neither retried nor reauthenticated: the new client can't be used.
    """
    result = await _start_lookup(hass, mock_config_entry, menu_choice)
    new_client = _reject_after_reauth(
        hass, mock_fishaudio_client, mock_config_entry, unload=True
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=user_input
    )
    await hass.async_block_till_done()

    assert {key: result.get(key) for key in expected} == expected
    new_client.voices.get.assert_not_called()
    new_client.voices.list.assert_not_called()
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
