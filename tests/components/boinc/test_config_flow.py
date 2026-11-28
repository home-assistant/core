"""Test the BOINC config flow."""

from unittest.mock import AsyncMock, MagicMock

from aioboinc import BOINCAuthError, BOINCConnectionError, BOINCProtocolError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.boinc.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import HOST_CPID, MOCK_USER_INPUT


@pytest.mark.usefixtures("mock_boinc_client")
async def test_user_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test the full user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "cruncher"
    assert result["data"] == MOCK_USER_INPUT
    assert result["result"].unique_id == HOST_CPID
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(BOINCAuthError, "invalid_auth", id="invalid_auth"),
        pytest.param(BOINCConnectionError, "cannot_connect", id="cannot_connect"),
        pytest.param(BOINCProtocolError, "cannot_connect", id="not_boinc"),
        pytest.param(RuntimeError, "unknown", id="unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_boinc_client: MagicMock,
    side_effect: type[Exception],
    error: str,
) -> None:
    """Test the user flow shows errors and recovers from them."""
    mock_boinc_client.authorize.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_boinc_client.authorize.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_boinc_client")
@pytest.mark.parametrize(
    "host",
    [
        pytest.param(MOCK_USER_INPUT[CONF_HOST], id="same_host"),
        pytest.param("cruncher.local", id="same_client"),
    ],
)
async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    host: str,
) -> None:
    """Test the user flow aborts for a BOINC client already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**MOCK_USER_INPUT, CONF_HOST: host}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0
