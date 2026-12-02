"""Test the TCL Smart Home config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from tcl_iot_cloud import TCLApiError, TCLAuthError, TCLConnectionError

from homeassistant.components.tcl_smart_home.const import (
    CONF_ACCESS_TOKEN,
    CONF_COUNTRY_CODE,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN_EXPIRES,
    DOMAIN,
)

pytestmark = pytest.mark.usefixtures(
    "mock_setup_entry", "mock_qr_frontend", "mock_create_api"
)


async def test_user_form(
    hass: HomeAssistant,
    mock_api: MagicMock,
) -> None:
    """Test we get the country form then a QR menu, and can create an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "authorize"
    assert "check_authorization" in result["menu_options"]
    mock_api.async_get_qr.assert_awaited()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"next_step_id": "check_authorization"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "TCL Smart Home (CN)"
    assert result["data"][CONF_COUNTRY_CODE] == "CN"
    assert result["data"][CONF_ACCESS_TOKEN] == "access-token"
    assert result["data"][CONF_REFRESH_TOKEN] == "refresh-token"
    assert result["data"][CONF_TOKEN_EXPIRES] == 9999999999999
    assert result["result"].unique_id == f"{DOMAIN}_cn"


async def test_user_invalid_country(hass: HomeAssistant) -> None:
    """Test route lookup failures surface as invalid_country."""
    with patch(
        "homeassistant.components.tcl_smart_home.config_flow.get_country_route",
        side_effect=ValueError("unknown"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_country"

    # Recover by accepting a valid country after the error.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"next_step_id": "check_authorization"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == f"{DOMAIN}_cn"


async def test_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test aborting when the country unique id is already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_authorization_pending_then_success(
    hass: HomeAssistant,
    mock_api: MagicMock,
) -> None:
    """Test pending QR check keeps both buttons usable then succeeds."""
    mock_api.async_try_authorize_qr = AsyncMock(side_effect=[False, True])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
    )
    assert result["type"] is FlowResultType.MENU

    pending = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"next_step_id": "check_authorization"}
    )
    assert pending["type"] is FlowResultType.MENU
    assert pending["step_id"] == "authorize_pending"

    success = await hass.config_entries.flow.async_configure(
        pending["flow_id"], user_input={"next_step_id": "check_authorization"}
    )
    assert success["type"] is FlowResultType.CREATE_ENTRY
    assert success["result"].unique_id == f"{DOMAIN}_cn"


@pytest.mark.parametrize(
    ("error", "step_id"),
    [
        (TCLConnectionError("offline"), "authorize_retry"),
        (TCLApiError("boom"), "authorize_failed"),
        (TCLAuthError("QR code expired"), "authorize_expired"),
    ],
)
async def test_check_authorization_errors(
    hass: HomeAssistant,
    mock_api: MagicMock,
    error: Exception,
    step_id: str,
) -> None:
    """Test recoverable cloud errors keep a refresh path, then succeed."""
    mock_api.async_try_authorize_qr = AsyncMock(side_effect=error)
    mock_api.async_get_qr = AsyncMock(
        return_value={
            "code": "fresh",
            "image_url": "https://cn.account.tcl.com/fresh.png",
        }
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"next_step_id": "check_authorization"}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == step_id
    assert "refresh_qr" in result["menu_options"]

    mock_api.async_try_authorize_qr = AsyncMock(return_value=True)
    if step_id == "authorize_expired":
        # Expired path already fetched a fresh QR; check again.
        success = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"next_step_id": "check_authorization"}
        )
    else:
        refreshed = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"next_step_id": "refresh_qr"}
        )
        assert refreshed["type"] is FlowResultType.MENU
        success = await hass.config_entries.flow.async_configure(
            refreshed["flow_id"], user_input={"next_step_id": "check_authorization"}
        )
    assert success["type"] is FlowResultType.CREATE_ENTRY
    assert success["result"].unique_id == f"{DOMAIN}_cn"


async def test_missing_application_credentials(
    hass: HomeAssistant,
    mock_api: MagicMock,
) -> None:
    """Test CN abort when no domestic application secret is available."""
    with patch(
        "homeassistant.components.tcl_smart_home.config_flow.application_secret",
        return_value="",
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_application_credentials"
    mock_api.async_get_qr.assert_not_awaited()
