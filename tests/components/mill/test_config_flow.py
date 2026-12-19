"""Tests for Mill config flow."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.mill.const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import LOCAL_IP_ADDRESS, PASSWORD, USERNAME

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def test_cloud_create_entry(
    hass: HomeAssistant, mock_mill_client: MagicMock
) -> None:
    """Test creating a cloud entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USERNAME
    assert result["data"] == {
        CONF_USERNAME: USERNAME,
        CONF_PASSWORD: PASSWORD,
        CONNECTION_TYPE: CLOUD,
    }
    assert result["result"].unique_id == USERNAME


async def test_local_create_entry(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test creating a local entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "local"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == LOCAL_IP_ADDRESS
    assert result["data"] == {
        CONF_IP_ADDRESS: LOCAL_IP_ADDRESS,
        CONNECTION_TYPE: LOCAL,
    }
    assert result["result"].unique_id == LOCAL_IP_ADDRESS


@pytest.mark.parametrize("connection_result", [False, None])
async def test_cloud_cannot_connect(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    connection_result: bool | None,
) -> None:
    """Test the cloud flow recovers from a connection error."""
    mock_mill_client.connect.return_value = connection_result
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_mill_client.connect.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_local_cannot_connect(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test the local flow recovers from a connection error."""
    connection_result = mock_mill_local_client.connect.return_value
    mock_mill_local_client.connect.return_value = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_mill_local_client.connect.return_value = connection_result
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_mill_client")
@pytest.mark.parametrize("connection_type", [CLOUD])
async def test_cloud_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a cloud account can only be added once."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_local_already_configured(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test a local heater can only be added once."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=LOCAL_IP_ADDRESS,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_mill_local_client.connect.assert_not_called()
