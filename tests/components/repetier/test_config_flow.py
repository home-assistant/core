"""Tests for the Repetier-Server config flow."""

from unittest.mock import AsyncMock

from aiorepetier import (
    RepetierAuthenticationError,
    RepetierConnectionError,
    RepetierResponseError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.repetier.const import DEFAULT_PORT, DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import (
    MOCK_API_KEY,
    MOCK_HOST,
    MOCK_SERVER_UUID,
    MockRepetierClient,
    build_mock_server,
)

USER_INPUT = {
    CONF_HOST: MOCK_HOST,
    CONF_PORT: DEFAULT_PORT,
    CONF_API_KEY: MOCK_API_KEY,
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
}


async def test_user_flow_success(
    hass: HomeAssistant,
    mock_repetier_client: MockRepetierClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a successful user config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_HOST: f"http://{MOCK_HOST}/"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Workshop Repetier"
    assert result["data"] == {
        CONF_HOST: MOCK_HOST,
        CONF_PORT: DEFAULT_PORT,
        CONF_API_KEY: MOCK_API_KEY,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
    }
    assert result["result"].unique_id == MOCK_SERVER_UUID
    mock_repetier_client.async_close.assert_awaited_once()
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("connect_error", "expected_error"),
    [
        pytest.param(
            RepetierConnectionError("refused"),
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(
            RepetierResponseError("bad json"),
            "cannot_connect",
            id="response_error",
        ),
        pytest.param(
            RepetierAuthenticationError("rejected"),
            "invalid_auth",
            id="invalid_auth",
        ),
        pytest.param(
            RuntimeError("boom"),
            "unknown",
            id="unknown",
        ),
    ],
)
async def test_user_flow_errors_and_recovery(
    hass: HomeAssistant,
    mock_repetier_client: MockRepetierClient,
    mock_setup_entry: AsyncMock,
    connect_error: Exception,
    expected_error: str,
) -> None:
    """Test user config flow errors and successful recovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    mock_repetier_client.async_connect.side_effect = connect_error

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    mock_repetier_client.async_connect.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_setup_entry.assert_awaited_once()


async def test_user_flow_missing_server_info_and_recovery(
    hass: HomeAssistant,
    mock_repetier_client: MockRepetierClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test user flow shows cannot_connect when server info is missing."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    mock_repetier_client.server_info = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_repetier_client.server_info = build_mock_server()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_setup_entry.assert_awaited_once()


@pytest.mark.usefixtures("mock_repetier_client")
async def test_user_flow_invalid_host_and_recovery(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test malformed host input shows invalid_host and recovers."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_HOST: "192.168.1.50:3344"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_host"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_SERVER_UUID
    mock_setup_entry.assert_awaited_once()


@pytest.mark.usefixtures("mock_config_entry", "mock_repetier_client")
async def test_user_flow_already_configured(
    hass: HomeAssistant,
) -> None:
    """Test user flow aborts when the server UUID is already configured."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_repetier_client")
async def test_reauth_flow_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reauthentication flow updates the API key."""
    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new-api-key"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("connect_error", "expected_error"),
    [
        pytest.param(
            RepetierConnectionError("refused"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            RepetierAuthenticationError("bad key"), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_reauth_flow_errors_and_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_setup_entry: AsyncMock,
    connect_error: Exception,
    expected_error: str,
) -> None:
    """Test reauthentication errors and recovery."""
    result = await mock_config_entry.start_reauth_flow(hass)
    mock_repetier_client.async_connect.side_effect = connect_error

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "bad-key"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    mock_repetier_client.async_connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "recovered-key"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "recovered-key"
    mock_setup_entry.assert_awaited_once()


async def test_reauth_flow_unique_id_mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
) -> None:
    """Test reauthentication aborts if a different server responds."""
    result = await mock_config_entry.start_reauth_flow(hass)
    mock_repetier_client.server_info = build_mock_server(
        {
            "name": "Repetier-Server",
            "servername": "Other Server",
            "serveruuid": "99999999-8888-7777-6666-555555555555",
            "version": "1.4.4",
        }
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "other-key"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"


@pytest.mark.usefixtures("mock_repetier_client")
async def test_reconfigure_flow_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfigure updates connection settings and preserves the entry title."""
    hass.config_entries.async_update_entry(
        mock_config_entry, title="Custom Repetier Title"
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "https://repetier.local/",
            CONF_PORT: 443,
            CONF_API_KEY: "updated-key",
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.title == "Custom Repetier Title"
    assert mock_config_entry.data == {
        CONF_HOST: "repetier.local",
        CONF_PORT: 443,
        CONF_API_KEY: "updated-key",
        CONF_SSL: True,
        CONF_VERIFY_SSL: False,
    }
    mock_setup_entry.assert_awaited_once()


@pytest.mark.usefixtures("mock_repetier_client")
async def test_reconfigure_flow_keeps_existing_api_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfigure preserves the existing API key when left blank."""
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.99",
            CONF_PORT: DEFAULT_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_HOST: "192.168.1.99",
        CONF_PORT: DEFAULT_PORT,
        CONF_API_KEY: MOCK_API_KEY,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
    }
    mock_setup_entry.assert_awaited_once()


@pytest.mark.usefixtures("mock_repetier_client")
async def test_reconfigure_flow_invalid_host_and_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfigure shows invalid_host on malformed host and recovers."""
    result = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_HOST: "bad host"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_host"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("connect_error", "expected_error"),
    [
        pytest.param(
            RepetierConnectionError("refused"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            RepetierAuthenticationError("bad key"), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_reconfigure_flow_errors_and_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_setup_entry: AsyncMock,
    connect_error: Exception,
    expected_error: str,
) -> None:
    """Test reconfigure flow handles errors and recovers."""
    result = await mock_config_entry.start_reconfigure_flow(hass)
    mock_repetier_client.async_connect.side_effect = connect_error

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    mock_repetier_client.async_connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_HOST: "192.168.1.99"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.99"
    mock_setup_entry.assert_awaited_once()


async def test_reconfigure_flow_unique_id_mismatch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
) -> None:
    """Test reconfigure flow aborts on a different server UUID."""
    result = await mock_config_entry.start_reconfigure_flow(hass)
    mock_repetier_client.server_info = build_mock_server(
        {
            "name": "Repetier-Server",
            "servername": "Other Server",
            "serveruuid": "99999999-8888-7777-6666-555555555555",
            "version": "1.4.4",
        }
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"


@pytest.mark.parametrize(
    ("connect_error", "expected_reason"),
    [
        pytest.param(
            RepetierConnectionError("refused"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            RepetierAuthenticationError("bad key"), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_import_flow_errors(
    hass: HomeAssistant,
    mock_repetier_client: MockRepetierClient,
    connect_error: Exception,
    expected_reason: str,
) -> None:
    """Test YAML import flow aborts with expected reason on failure."""
    mock_repetier_client.async_connect.side_effect = connect_error

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: f"http://{MOCK_HOST}/",
            CONF_PORT: DEFAULT_PORT,
            CONF_API_KEY: MOCK_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason


@pytest.mark.usefixtures("mock_repetier_client")
async def test_import_flow_https_enables_ssl(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test YAML import with an https:// host enables SSL."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: f"https://{MOCK_HOST}/",
            CONF_PORT: 443,
            CONF_API_KEY: MOCK_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_SERVER_UUID
    assert result["data"] == {
        CONF_HOST: MOCK_HOST,
        CONF_PORT: 443,
        CONF_API_KEY: MOCK_API_KEY,
        CONF_SSL: True,
        CONF_VERIFY_SSL: True,
    }
    mock_setup_entry.assert_awaited_once()


@pytest.mark.usefixtures("mock_repetier_client")
async def test_import_flow_invalid_host_aborts(hass: HomeAssistant) -> None:
    """Test YAML import with a malformed host aborts with cannot_connect."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "192.168.1.50:3344",
            CONF_PORT: DEFAULT_PORT,
            CONF_API_KEY: MOCK_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_repetier_client")
async def test_import_flow_ipv6_matches_existing_entry(
    hass: HomeAssistant,
) -> None:
    """Test YAML import strips IPv6 brackets when matching existing entries."""
    ipv6_entry = MockConfigEntry(
        domain=DOMAIN,
        title="IPv6 Repetier",
        unique_id=MOCK_SERVER_UUID,
        data={
            CONF_HOST: "::1",
            CONF_PORT: DEFAULT_PORT,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    ipv6_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "http://[::1]/",
            CONF_PORT: DEFAULT_PORT,
            CONF_API_KEY: MOCK_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_config_entry", "mock_repetier_client")
async def test_import_flow_duplicate_uuid(
    hass: HomeAssistant,
) -> None:
    """Test YAML import aborts if the same server UUID is already configured."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "repetier.local",
            CONF_PORT: DEFAULT_PORT,
            CONF_API_KEY: MOCK_API_KEY,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
