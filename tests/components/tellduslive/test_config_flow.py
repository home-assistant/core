"""Tests for the TelldusLive config flow."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.tellduslive import APPLICATION_NAME, DOMAIN
from homeassistant.components.tellduslive.const import KEY_SCAN_INTERVAL, KEY_SESSION
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    """Prevent setting up the integration when an entry is created."""
    with patch(
        "homeassistant.components.tellduslive.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def authorize():
    """Set TelldusLive authorize."""
    return True


@pytest.fixture
def mock_tellduslive(authorize: bool) -> Generator[MagicMock]:
    """Mock tellduslive."""
    with patch(
        "homeassistant.components.tellduslive.config_flow.Session"
    ) as session_cls:
        session_cls().authorize.return_value = authorize
        session_cls().access_token = "token"
        session_cls().access_token_secret = "token_secret"
        session_cls().authorize_url = "https://example.com"
        yield session_cls


# The "already_setup" abort reason has no translation in strings.json
@pytest.mark.parametrize(
    "ignore_missing_translations",
    ["component.tellduslive.config.abort.already_setup"],
)
async def test_abort_if_already_setup(hass: HomeAssistant) -> None:
    """Test we abort if TelldusLive is already setup."""
    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_setup"


async def test_full_flow_local(
    hass: HomeAssistant, mock_tellduslive: MagicMock
) -> None:
    """Test creating a local API entry from the user step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "localhost"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth"
    assert result["description_placeholders"] == {
        "auth_url": "https://example.com",
        "app_name": APPLICATION_NAME,
    }
    assert mock_tellduslive.call_args.kwargs["host"] == "localhost"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "localhost"
    assert result["data"]["host"] == "localhost"
    assert result["data"]["scan_interval"] == 60
    assert result["data"]["session"] == {"token": "token", "host": "localhost"}


async def test_full_flow_cloud(
    hass: HomeAssistant, mock_tellduslive: MagicMock
) -> None:
    """Test creating a cloud API entry when no host is entered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth"
    assert mock_tellduslive.call_args.kwargs["host"] is None

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Cloud API"
    assert result["data"]["host"] == "Cloud API"
    assert result["data"]["scan_interval"] == 60
    assert result["data"]["session"] == {
        "token": "token",
        "token_secret": "token_secret",
    }


@pytest.mark.parametrize("authorize", [False])
async def test_wrong_auth_flow_implementation(
    hass: HomeAssistant, mock_tellduslive: MagicMock
) -> None:
    """Test wrong auth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth"
    assert result["errors"]["base"] == "invalid_auth"

    session_cls = mock_tellduslive
    session_cls.return_value.authorize.return_value = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        (TimeoutError, "authorize_url_timeout"),
        (ValueError, "unknown_authorize_url_generation"),
    ],
)
async def test_abort_if_error_generating_auth_url(
    hass: HomeAssistant,
    mock_tellduslive: MagicMock,
    side_effect: type[Exception],
    reason: str,
) -> None:
    """Test abort if generating authorize url times out or blows up."""
    session_cls = mock_tellduslive
    session_cls.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_abort_no_auth_url(
    hass: HomeAssistant, mock_tellduslive: MagicMock
) -> None:
    """Test abort if generating authorize url returns none."""
    session_cls = mock_tellduslive
    session_cls.return_value.authorize_url = None

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown_authorize_url_generation"


@pytest.mark.parametrize(
    ("entry_data", "expected_session"),
    [
        pytest.param(
            {
                "host": "Cloud API",
                KEY_SCAN_INTERVAL: 60,
                KEY_SESSION: {"token": "old", "token_secret": "old_secret"},
            },
            {"token": "token", "token_secret": "token_secret"},
            id="cloud",
        ),
        pytest.param(
            {
                "host": "localhost",
                KEY_SCAN_INTERVAL: 60,
                KEY_SESSION: {"host": "localhost", "token": "old"},
            },
            {"host": "localhost", "token": "token"},
            id="local",
        ),
    ],
)
async def test_reauth_flow(
    hass: HomeAssistant,
    mock_tellduslive: MagicMock,
    mock_setup_entry: AsyncMock,
    entry_data: dict[str, Any],
    expected_session: dict[str, str],
) -> None:
    """Test reauthentication updates the session and reloads the entry."""
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth"
    assert result["description_placeholders"]["auth_url"] == "https://example.com"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[KEY_SESSION] == expected_session
    assert entry.data["host"] == entry_data["host"]
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("authorize", [False])
async def test_reauth_flow_invalid_auth(
    hass: HomeAssistant,
    mock_tellduslive: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reauthentication recovers after a failed authorization."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "host": "Cloud API",
            KEY_SCAN_INTERVAL: 60,
            KEY_SESSION: {"token": "old", "token_secret": "old_secret"},
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth"
    assert result["errors"] == {"base": "invalid_auth"}

    session_cls = mock_tellduslive
    session_cls.return_value.authorize.return_value = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[KEY_SESSION] == {"token": "token", "token_secret": "token_secret"}
    assert len(mock_setup_entry.mock_calls) == 1
