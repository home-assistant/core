"""Tests for Flume setup and reauthentication."""

from unittest.mock import MagicMock, patch

from pyflumeng import FlumeAuthError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import CREDENTIALS, TOKEN


@pytest.mark.parametrize(
    ("failure", "errors"),
    [
        pytest.param(FlumeAuthError(), {CONF_PASSWORD: "invalid_auth"}, id="auth"),
        pytest.param(TimeoutError(), {"base": "cannot_connect"}, id="timeout"),
        pytest.param(RuntimeError(), {"base": "unknown"}, id="unexpected"),
        pytest.param([], {"base": "cannot_connect"}, id="no-devices"),
    ],
)
async def test_form(
    hass: HomeAssistant,
    mock_client: MagicMock,
    failure: Exception | list,
    errors: dict[str, str],
) -> None:
    """Allow retry after failed discovery and save the validated token."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    mock_client.list_devices.side_effect = [
        failure,
        mock_client.list_devices.return_value,
    ]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], dict(CREDENTIALS)
    )
    assert result["errors"] == errors
    with patch(
        "homeassistant.components.flume.async_setup_entry", return_value=None
    ) as setup:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], dict(CREDENTIALS)
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test-username"
    assert result["result"].unique_id == "test-username"
    assert result["data"] == {**CREDENTIALS, CONF_TOKEN: TOKEN}
    setup.assert_awaited_once()


async def test_invalid_username(hass: HomeAssistant, mock_auth: MagicMock) -> None:
    """Reject path separators before login."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**CREDENTIALS, CONF_USERNAME: "a/b"}
    )
    assert result["errors"] == {CONF_USERNAME: "invalid_username"}
    mock_auth.assert_not_called()

    with patch("homeassistant.components.flume.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], dict(CREDENTIALS)
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_auth: MagicMock,
    mock_client: MagicMock,
) -> None:
    """Replace the login only after discovery succeeds."""
    with patch("homeassistant.components.flume.PLATFORMS", []):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        old_callback = mock_auth.call_args.kwargs["on_token_change"]
        result = await config_entry.start_reauth_flow(hass)
        assert result["step_id"] == "reauth_confirm"
        replacement = {"access_token": "new", "refresh_token": "rotated"}
        mock_auth.return_value.token = replacement
        mock_client.list_devices.side_effect = [
            TimeoutError(),
            mock_client.list_devices.return_value,
            mock_client.list_devices.return_value,
        ]
        password = {CONF_PASSWORD: "new-password"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], password
        )
        assert result["errors"] == {"base": "cannot_connect"}
        assert mock_auth.call_args.kwargs["flume_token"] is None
        assert mock_auth.call_args.kwargs["on_token_change"] is None
        assert config_entry.data == {**CREDENTIALS, CONF_TOKEN: TOKEN}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], password
        )
        await hass.async_block_till_done()
        assert result["reason"] == "reauth_successful"
        assert mock_auth.call_args.kwargs["flume_token"] == replacement
        await old_callback({"access_token": "late"})
        assert config_entry.data == {**CREDENTIALS, **password, CONF_TOKEN: replacement}
