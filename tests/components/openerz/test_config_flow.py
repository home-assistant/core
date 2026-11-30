"""Test the Open ERZ config flow."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.openerz.const import CONF_WASTE_TYPE, CONF_ZIP, DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import set_api_failure


async def test_user_flow(
    hass: HomeAssistant,
    mock_openerz_connector: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a successful user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ZIP: "8048", CONF_WASTE_TYPE: "organic"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Organic waste 8048"
    assert result["data"] == {CONF_ZIP: 8048, CONF_WASTE_TYPE: "organic"}
    assert result["result"].unique_id == "8048_organic"
    mock_openerz_connector.assert_called_once_with(8048, "organic")
    mock_openerz_connector.return_value.find_next_pickup.assert_called_once_with(
        day_offset=365
    )
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_no_pickups(
    hass: HomeAssistant, mock_openerz_connector: MagicMock
) -> None:
    """Test a postcode without published pickups can still be added."""
    mock_openerz_connector.return_value.find_next_pickup.return_value = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ZIP: "8048", CONF_WASTE_TYPE: "special"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "8048_special"


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ("connection_error", "cannot_connect"),
        ("http_error", "cannot_connect"),
        ("invalid_json", "cannot_connect"),
        ("unexpected", "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_openerz_connector: MagicMock,
    failure: str,
    error: str,
) -> None:
    """Test errors in the user flow and recovery from them."""
    if failure == "unexpected":
        mock_openerz_connector.return_value.find_next_pickup.side_effect = RuntimeError
    else:
        set_api_failure(mock_openerz_connector, failure)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ZIP: "8001", CONF_WASTE_TYPE: "paper"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    set_api_failure(mock_openerz_connector, None)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ZIP: "8001", CONF_WASTE_TYPE: "paper"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "8001_paper"


@pytest.mark.usefixtures("mock_openerz_connector")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the user flow aborts for an already configured postcode and type."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ZIP: "8001", CONF_WASTE_TYPE: "paper"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry", "mock_openerz_connector")
@pytest.mark.parametrize(
    ("import_config", "title", "unique_id"),
    [
        (
            {CONF_ZIP: 8001, CONF_WASTE_TYPE: "paper", CONF_NAME: "Paper"},
            "Paper",
            "8001_paper_Paper",
        ),
        ({CONF_ZIP: 8001, CONF_WASTE_TYPE: "paper"}, "Paper 8001", "8001_paper"),
        # Postcodes and waste types the UI does not offer are imported as is
        (
            {CONF_ZIP: 8135, CONF_WASTE_TYPE: "chipping_service"},
            "Chipping service 8135",
            "8135_chipping_service",
        ),
    ],
)
async def test_import(
    hass: HomeAssistant,
    import_config: dict[str, str | int],
    title: str,
    unique_id: str,
) -> None:
    """Test importing a YAML sensor keeps its name."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_config
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == title
    assert result["data"] == {
        CONF_ZIP: import_config[CONF_ZIP],
        CONF_WASTE_TYPE: import_config[CONF_WASTE_TYPE],
    }
    assert result["result"].unique_id == unique_id


@pytest.mark.usefixtures("mock_openerz_connector")
async def test_import_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a repeated YAML import aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_ZIP: 8001, CONF_WASTE_TYPE: "paper"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
