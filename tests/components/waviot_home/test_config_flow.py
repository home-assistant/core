"""Test the WAVIoT HOME config flow."""

from unittest.mock import MagicMock

import aiohttp
from aiowaviot_home import WaviotApiError, WaviotAuthError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.waviot_home.const import (
    CONF_JWT,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import PASSWORD, USERNAME

pytestmark = pytest.mark.usefixtures("mock_setup_entry")

USER_INPUT = {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}


async def test_full_flow(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test a successful flow creates an entry with tokens."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USERNAME
    assert result["data"] == {
        CONF_USERNAME: USERNAME,
        CONF_PASSWORD: PASSWORD,
        CONF_JWT: "jwt",
        CONF_REFRESH_TOKEN: "refresh",
    }
    assert result["result"].unique_id == USERNAME
    mock_client.authorize.assert_awaited_once_with(USERNAME, PASSWORD)


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (WaviotAuthError("empty tokens"), "invalid_auth"),
        (WaviotApiError(503, "unavailable"), "cannot_connect"),
        (aiohttp.ClientConnectionError(), "cannot_connect"),
        (TimeoutError(), "cannot_connect"),
        (RuntimeError(), "unknown"),
    ],
)
async def test_flow_errors_and_recovery(
    hass: HomeAssistant,
    mock_client: MagicMock,
    exception: Exception,
    error: str,
) -> None:
    """Test errors are shown and the flow can recover."""
    mock_client.authorize.side_effect = exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_client.authorize.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_account(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the same account cannot be added twice."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_USERNAME: USERNAME.upper()}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_client.authorize.assert_not_awaited()
