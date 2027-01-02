"""Test the Emby config flow."""

from unittest.mock import ANY, AsyncMock, MagicMock

from pyemby import EmbyAuthError, EmbyConnectionError, EmbyError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.emby.const import DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import SERVER_ID, SERVER_INFO, SERVER_NAME, USER_INPUT

SERVER_ERRORS = [
    pytest.param(EmbyConnectionError("boom"), "cannot_connect", id="cannot_connect"),
    pytest.param(EmbyAuthError("rejected"), "invalid_auth", id="invalid_auth"),
    pytest.param(EmbyError("refused"), "unknown", id="unknown"),
]


@pytest.mark.usefixtures("mock_emby_server")
async def test_user_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test the full user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == SERVER_NAME
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == SERVER_ID
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("exception", "error"), SERVER_ERRORS)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_emby_server: MagicMock,
    exception: Exception,
    error: str,
) -> None:
    """Test the user flow recovers from errors."""
    mock_emby_server.get_server_info.side_effect = exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_emby_server.get_server_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_emby_server")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the user flow aborts for a server that is already set up."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "emby.local"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("import_data", "expected_port"),
    [
        pytest.param(
            {CONF_HOST: "192.168.1.10", CONF_SSL: False, CONF_API_KEY: "test-api-key"},
            8096,
            id="default_port",
        ),
        pytest.param(
            {CONF_HOST: "192.168.1.10", CONF_SSL: True, CONF_API_KEY: "test-api-key"},
            8920,
            id="default_ssl_port",
        ),
        pytest.param(
            {
                CONF_HOST: "192.168.1.10",
                CONF_PORT: 8100,
                CONF_SSL: True,
                CONF_API_KEY: "test-api-key",
            },
            8100,
            id="port",
        ),
    ],
)
@pytest.mark.usefixtures("mock_emby_server")
async def test_import(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    import_data: dict[str, object],
    expected_port: int,
) -> None:
    """Test importing the YAML configuration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_data
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == SERVER_NAME
    assert result["data"] == {
        CONF_HOST: "192.168.1.10",
        CONF_PORT: expected_port,
        CONF_SSL: import_data[CONF_SSL],
        CONF_API_KEY: "test-api-key",
    }
    assert result["result"].unique_id == SERVER_ID


@pytest.mark.parametrize(("exception", "reason"), SERVER_ERRORS)
async def test_import_errors(
    hass: HomeAssistant,
    mock_emby_server: MagicMock,
    exception: Exception,
    reason: str,
) -> None:
    """Test the import aborts when the server can't be validated."""
    mock_emby_server.get_server_info.side_effect = exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "192.168.1.10", CONF_SSL: False, CONF_API_KEY: "key"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_import_already_configured_unreachable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test re-importing a configured server aborts without contacting it."""
    mock_config_entry.add_to_hass(hass)
    mock_emby_server.get_server_info.side_effect = EmbyConnectionError("boom")

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "192.168.1.10", CONF_SSL: False, CONF_API_KEY: "key"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_emby_server.get_server_info.assert_not_called()


async def test_reauth_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    mock_emby_server_class: MagicMock,
) -> None:
    """Test reauthentication replaces the API key."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {**USER_INPUT, CONF_API_KEY: "new-api-key"}
    mock_emby_server_class.assert_called_with(
        "192.168.1.10", "new-api-key", 8096, False, session=ANY
    )
    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("exception", "error"), SERVER_ERRORS)
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    mock_emby_server: MagicMock,
    exception: Exception,
    error: str,
) -> None:
    """Test reauthentication recovers from errors."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    mock_emby_server.get_server_info.side_effect = exception

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert mock_config_entry.data == USER_INPUT

    mock_emby_server.get_server_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow_other_server(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test reauthentication aborts when the address now answers as another server."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    mock_emby_server.get_server_info.return_value = {
        **SERVER_INFO,
        "Id": "another-server-id",
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data == USER_INPUT
