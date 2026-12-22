"""Tests for the TrueNAS config flow."""

from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiotruenas import (
    TrueNASAuthenticationError,
    TrueNASCallError,
    TrueNASConnectionRefusedError,
    TrueNASMalformedResponseError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.truenas_ce.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import SYSTEM_ID, SYSTEM_INFO

USER_INPUT = {
    CONF_HOST: "192.168.1.10",
    CONF_API_KEY: "1-abcdef",
    CONF_VERIFY_SSL: False,
}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_flow(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_truenas_system: AsyncMock,
) -> None:
    """Test the full user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "truenas"
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == SYSTEM_ID
    mock_truenas_client.assert_called_once_with(
        "192.168.1.10", "1-abcdef", verify_ssl=False, username=None
    )
    mock_truenas_client.return_value.close.assert_awaited_once()


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("username", "expected_data", "client_username"),
    [
        pytest.param(
            "  admin  ", {**USER_INPUT, CONF_USERNAME: "admin"}, "admin", id="stripped"
        ),
        pytest.param("   ", USER_INPUT, None, id="blank"),
    ],
)
async def test_full_flow_username(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_truenas_system: AsyncMock,
    username: str,
    expected_data: dict[str, Any],
    client_username: str | None,
) -> None:
    """Test a typed username is stripped and passed on; a blank one is dropped."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_USERNAME: username}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == expected_data
    assert result["result"].unique_id == SYSTEM_ID
    mock_truenas_client.assert_called_once_with(
        "192.168.1.10", "1-abcdef", verify_ssl=False, username=client_username
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_full_flow_learned_username(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_truenas_system: AsyncMock,
) -> None:
    """Test the owner the login looked up is stored when the field was left blank."""
    mock_truenas_client.return_value.username = "admin"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_USERNAME: "admin"}
    assert result["result"].unique_id == SYSTEM_ID
    mock_truenas_client.assert_called_once_with(
        "192.168.1.10", "1-abcdef", verify_ssl=False, username=None
    )


@pytest.mark.usefixtures("mock_setup_entry", "mock_truenas_client")
async def test_title_falls_back_to_host(
    hass: HomeAssistant, mock_truenas_system: AsyncMock
) -> None:
    """Test the host is the title when TrueNAS reports no hostname."""
    mock_truenas_system.get_system_info.return_value = replace(
        SYSTEM_INFO, hostname=None
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "192.168.1.10"
    assert result["result"].unique_id == SYSTEM_ID


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (TrueNASAuthenticationError("rejected"), "invalid_auth"),
        (TrueNASCallError("denied", errname="EACCES"), "permission_denied"),
        (TrueNASCallError("failed", errname="EFAULT"), "cannot_connect"),
        (TrueNASConnectionRefusedError("refused"), "cannot_connect"),
        (TrueNASMalformedResponseError("malformed"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_flow_errors(
    hass: HomeAssistant,
    mock_truenas_client: MagicMock,
    mock_truenas_system: AsyncMock,
    exception: Exception,
    error: str,
) -> None:
    """Test errors during the user step and the recovery from them."""
    mock_truenas_system.get_system_id.side_effect = exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    # The connection is closed on failure as well.
    mock_truenas_client.return_value.close.assert_awaited_once()

    mock_truenas_system.get_system_id.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "mock_truenas_client")
@pytest.mark.parametrize("method", ["get_network_interfaces", "get_system_stats"])
async def test_flow_checks_sensor_permissions(
    hass: HomeAssistant, mock_truenas_system: AsyncMock, method: str
) -> None:
    """Test a key that can't read all sensor data is rejected in the flow."""
    getattr(mock_truenas_system, method).side_effect = TrueNASCallError(
        "denied", errname="EACCES"
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "permission_denied"}

    getattr(mock_truenas_system, method).side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_truenas_system.get_system_stats.assert_awaited_with(SYSTEM_INFO)


@pytest.mark.usefixtures("mock_setup_entry", "mock_truenas_system")
async def test_flow_invalid_host(
    hass: HomeAssistant, mock_truenas_client: MagicMock
) -> None:
    """Test a host with a scheme or path is rejected."""
    mock_truenas_client.side_effect = ValueError("host must not contain a scheme")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "https://192.168.1.10"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}

    mock_truenas_client.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_truenas_client", "mock_truenas_system")
async def test_flow_already_configured_host(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a host that is already configured is aborted."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_truenas_client", "mock_truenas_system")
async def test_flow_already_configured_system(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the same system under another host name is aborted."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "truenas.local"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
