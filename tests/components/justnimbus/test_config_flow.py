"""Test the JustNimbus config flow."""

from unittest.mock import AsyncMock, MagicMock

from justnimbus.exceptions import (
    InvalidClientID,
    JustNimbusConnectionError,
    JustNimbusError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.justnimbus.const import CONF_ZIP_CODE, DOMAIN
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .conftest import (
    FIXTURE_LOCAL_USER_INPUT,
    FIXTURE_OLD_USER_INPUT,
    FIXTURE_UNIQUE_ID,
    FIXTURE_USER_INPUT,
    FakeLocalClient,
)

CLOUD_ERROR_CASES = [
    pytest.param(
        InvalidClientID(client_id="test_id"),
        {"base": "invalid_auth"},
        id="invalid_auth",
    ),
    pytest.param(
        JustNimbusError("api error"),
        {"base": "cannot_connect"},
        id="cannot_connect",
    ),
    pytest.param(
        RuntimeError("unexpected"),
        {"base": "unknown"},
        id="unknown",
    ),
]

LOCAL_ERROR_CASES = [
    pytest.param(
        JustNimbusConnectionError("connection failed"),
        {"base": "cannot_connect"},
        id="connection_error",
    ),
    pytest.param(
        RuntimeError("unexpected"),
        {"base": "unknown"},
        id="unknown",
    ),
]

DHCP_DISCOVERY = DhcpServiceInfo(
    ip="192.168.178.100",
    hostname="justnimbus",
    macaddress="aabbccddeeff",
)
DHCP_UNIQUE_ID = "aa:bb:cc:dd:ee:ff"


async def _init_menu_step(hass: HomeAssistant, step_id: str) -> str:
    """Start the user menu flow and select a menu option."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"

    result2 = await hass.config_entries.flow.async_configure(
        flow_id=result["flow_id"],
        user_input={"next_step_id": step_id},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == step_id
    assert result2["errors"] == {}
    return result2["flow_id"]


@pytest.mark.usefixtures("mock_cloud_client")
async def test_cloud_form(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test cloud setup flow."""
    flow_id = await _init_menu_step(hass, "cloud")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "JustNimbus"
    assert result["data"] == FIXTURE_USER_INPUT
    assert result["result"].unique_id == FIXTURE_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("side_effect", "errors"), CLOUD_ERROR_CASES)
async def test_cloud_form_errors(
    hass: HomeAssistant,
    mock_cloud_client: MagicMock,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test cloud setup error handling and recovery."""
    flow_id = await _init_menu_step(hass, "cloud")
    mock_cloud_client.get_data.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    mock_cloud_client.get_data.side_effect = None
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "JustNimbus"
    assert result2["data"] == FIXTURE_USER_INPUT
    assert result2["result"].unique_id == FIXTURE_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


async def test_cloud_abort_already_configured(
    hass: HomeAssistant, mock_cloud_config_entry: MockConfigEntry
) -> None:
    """Test we abort when the cloud device is already configured."""
    mock_cloud_config_entry.add_to_hass(hass)
    flow_id = await _init_menu_step(hass, "cloud")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_USER_INPUT,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow(hass: HomeAssistant, mock_cloud_client: MagicMock) -> None:
    """Test reauth goes directly to cloud step, handles errors, and updates entry."""
    mock_config = MockConfigEntry(
        domain=DOMAIN, unique_id="test_id", data=FIXTURE_OLD_USER_INPUT
    )
    mock_config.add_to_hass(hass)

    result = await mock_config.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"

    mock_cloud_client.get_data.side_effect = InvalidClientID(client_id="test_id")
    result_err = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        FIXTURE_USER_INPUT,
    )
    assert result_err["type"] is FlowResultType.FORM
    assert result_err["errors"] == {"base": "invalid_auth"}

    mock_cloud_client.get_data.side_effect = None
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        FIXTURE_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reauth_successful"
    assert mock_config.data == FIXTURE_USER_INPUT
    assert mock_config.unique_id == FIXTURE_UNIQUE_ID


@pytest.mark.parametrize(
    ("user_input", "expected_host", "expected_port"),
    [
        pytest.param(
            {CONF_HOST: "  JustNimbus.LOCAL.  "},
            "justnimbus.local",
            1883,
            id="default_port_and_normalized_host",
        ),
        pytest.param(
            {CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
            "192.168.178.100",
            1884,
            id="custom_port",
        ),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_local_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    user_input: dict[str, str | int],
    expected_host: str,
    expected_port: int,
) -> None:
    """Test local MQTT setup flow with default and custom ports."""
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=user_input,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"JustNimbus ({expected_host})"
    assert result["data"] == {CONF_HOST: expected_host, CONF_PORT: expected_port}
    assert result["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("side_effect", "errors"), LOCAL_ERROR_CASES)
async def test_local_form_errors(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test local setup error handling and recovery."""
    flow_id = await _init_menu_step(hass, "local")
    mock_local_client.validate_connection.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "local"
    assert result["errors"] == errors

    mock_local_client.validate_connection.side_effect = None
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "JustNimbus (192.168.178.100)"
    assert result2["data"] == FIXTURE_LOCAL_USER_INPUT
    assert result2["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "invalid_host",
    [
        pytest.param("   ", id="whitespace_only"),
        pytest.param("bad host", id="embedded_space"),
    ],
)
@pytest.mark.usefixtures("mock_local_client")
async def test_local_form_invalid_host(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    invalid_host: str,
) -> None:
    """Test invalid hosts caught by JustNimbusLocalClient constructor validation."""
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input={CONF_HOST: invalid_host, CONF_PORT: 1883},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "local"
    assert result["errors"] == {"base": "cannot_connect"}

    result2 = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "invalid_port",
    [
        pytest.param(0, id="zero"),
        pytest.param(70000, id="above_max"),
        pytest.param(True, id="bool"),
    ],
)
async def test_local_form_invalid_port_schema(
    hass: HomeAssistant, invalid_port: int | bool
) -> None:
    """Test cv.port rejects out-of-range and boolean ports at schema validation."""
    flow_id = await _init_menu_step(hass, "local")

    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            flow_id=flow_id,
            user_input={CONF_HOST: "192.168.178.100", CONF_PORT: invalid_port},
        )


@pytest.mark.parametrize(
    "duplicate_host",
    [
        pytest.param("192.168.178.100", id="exact"),
        pytest.param("  192.168.178.100.  ", id="whitespace_and_dot"),
    ],
)
async def test_local_abort_already_configured(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    duplicate_host: str,
) -> None:
    """Test we abort when the normalized local host and port are already configured."""
    mock_local_config_entry.add_to_hass(hass)
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input={CONF_HOST: duplicate_host, CONF_PORT: 1883},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_local_client")
async def test_local_same_host_different_port_allowed(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test configuring the same host on a different port is allowed."""
    mock_local_config_entry.add_to_hass(hass)
    flow_id = await _init_menu_step(hass, "local")

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input={CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.178.100", CONF_PORT: 1884}
    assert result["result"].unique_id is None
    mock_setup_entry.assert_any_call(hass, result["result"])


@pytest.mark.parametrize(
    ("initial_title", "new_input", "expected_title", "expected_data"),
    [
        pytest.param(
            "JustNimbus (192.168.178.100)",
            {CONF_HOST: "  192.168.178.200  ", CONF_PORT: 1884},
            "JustNimbus (192.168.178.200)",
            {CONF_HOST: "192.168.178.200", CONF_PORT: 1884},
            id="updates_default_title_and_normalizes_host",
        ),
        pytest.param(
            "Garden Rainwater",
            {CONF_HOST: "192.168.178.200", CONF_PORT: 1884},
            "Garden Rainwater",
            {CONF_HOST: "192.168.178.200", CONF_PORT: 1884},
            id="preserves_custom_title",
        ),
        pytest.param(
            "JustNimbus (192.168.178.100)",
            FIXTURE_LOCAL_USER_INPUT,
            "JustNimbus (192.168.178.100)",
            FIXTURE_LOCAL_USER_INPUT,
            id="unchanged_host_and_port",
        ),
    ],
)
@pytest.mark.usefixtures("mock_local_client", "mock_setup_entry")
async def test_reconfigure_local(
    hass: HomeAssistant,
    initial_title: str,
    new_input: dict[str, str | int],
    expected_title: str,
    expected_data: dict[str, str | int],
) -> None:
    """Test reconfiguring a local entry updates data and respects custom titles."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=initial_title,
        data=FIXTURE_LOCAL_USER_INPUT,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_local"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert entry.title == expected_title
    assert entry.data == expected_data


@pytest.mark.parametrize(("side_effect", "errors"), LOCAL_ERROR_CASES)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_local_errors(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test error handling and recovery during local reconfiguration."""
    mock_local_config_entry.add_to_hass(hass)
    result = await mock_local_config_entry.start_reconfigure_flow(hass)

    mock_local_client.validate_connection.side_effect = side_effect
    new_input = {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "reconfigure_local"
    assert result2["errors"] == errors

    mock_local_client.validate_connection.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_local_config_entry.data == new_input


@pytest.mark.usefixtures("mock_local_client", "mock_setup_entry")
async def test_reconfigure_local_invalid_host(
    hass: HomeAssistant, mock_local_config_entry: MockConfigEntry
) -> None:
    """Test invalid host rejected by constructor during local reconfiguration."""
    mock_local_config_entry.add_to_hass(hass)
    result = await mock_local_config_entry.start_reconfigure_flow(hass)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "bad host", CONF_PORT: 1883},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "reconfigure_local"
    assert result2["errors"] == {"base": "cannot_connect"}

    new_input = {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=new_input,
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_local_config_entry.data == new_input


async def test_reconfigure_local_already_configured(
    hass: HomeAssistant, mock_local_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to another existing local entry aborts."""
    other_input = {CONF_HOST: "192.168.178.200", CONF_PORT: 1883}
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.200)",
        data=other_input,
    )
    mock_local_config_entry.add_to_hass(hass)
    other_entry.add_to_hass(hass)

    result = await mock_local_config_entry.start_reconfigure_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=other_input,
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_local_form_concurrent_already_configured(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test duplicate entry created during MQTT validation aborts the second flow."""
    flow_id = await _init_menu_step(hass, "local")

    async def _add_concurrent_entry() -> None:
        MockConfigEntry(
            domain=DOMAIN,
            title="JustNimbus (192.168.178.100)",
            data=FIXTURE_LOCAL_USER_INPUT,
        ).add_to_hass(hass)

    mock_local_client.validate_connection.side_effect = _add_concurrent_entry

    result = await hass.config_entries.flow.async_configure(
        flow_id=flow_id,
        user_input=FIXTURE_LOCAL_USER_INPUT,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    ("new_zip", "expected_unique_id"),
    [
        pytest.param("new_zip", "test_idnew_zip", id="changed_zip"),
        pytest.param("test_zip", FIXTURE_UNIQUE_ID, id="unchanged_zip"),
    ],
)
@pytest.mark.usefixtures("mock_cloud_client", "mock_setup_entry")
async def test_reconfigure_cloud(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    new_zip: str,
    expected_unique_id: str,
) -> None:
    """Test reconfiguring a cloud entry updates ZIP code while keeping client ID."""
    mock_cloud_config_entry.add_to_hass(hass)

    result = await mock_cloud_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_cloud"
    assert result["description_placeholders"] == {"client_id": "test_id"}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: new_zip},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert mock_cloud_config_entry.data == {
        CONF_CLIENT_ID: "test_id",
        CONF_ZIP_CODE: new_zip,
    }
    assert mock_cloud_config_entry.unique_id == expected_unique_id


@pytest.mark.parametrize(("side_effect", "errors"), CLOUD_ERROR_CASES)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_cloud_errors(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test error handling and recovery during cloud reconfiguration."""
    mock_cloud_config_entry.add_to_hass(hass)
    result = await mock_cloud_config_entry.start_reconfigure_flow(hass)

    mock_cloud_client.get_data.side_effect = side_effect
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: "new_zip"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "reconfigure_cloud"
    assert result2["errors"] == errors

    mock_cloud_client.get_data.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: "new_zip"},
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert mock_cloud_config_entry.data == {
        CONF_CLIENT_ID: "test_id",
        CONF_ZIP_CODE: "new_zip",
    }


@pytest.mark.usefixtures("mock_cloud_client")
async def test_reconfigure_cloud_already_configured(
    hass: HomeAssistant, mock_cloud_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to another existing cloud entry's ZIP aborts."""
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus",
        data={CONF_CLIENT_ID: "test_id", CONF_ZIP_CODE: "other_zip"},
        unique_id="test_idother_zip",
    )
    mock_cloud_config_entry.add_to_hass(hass)
    other_entry.add_to_hass(hass)

    result = await mock_cloud_config_entry.start_reconfigure_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ZIP_CODE: "other_zip"},
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test DHCP discovery flow creates a local entry with MAC unique ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"] == {"host": "192.168.178.100"}

    progress = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(progress) == 1
    assert progress[0]["context"]["title_placeholders"] == {"host": "192.168.178.100"}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "JustNimbus (192.168.178.100)"
    assert result2["data"] == FIXTURE_LOCAL_USER_INPUT
    assert result2["result"].unique_id == DHCP_UNIQUE_ID
    assert len(mock_setup_entry.mock_calls) == 1


async def test_dhcp_discovery_updates_ip(
    hass: HomeAssistant, mock_local_client: FakeLocalClient
) -> None:
    """Test DHCP discovery updates host on an existing MAC-matched entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.100)",
        data={CONF_HOST: "192.168.178.100", CONF_PORT: 1884},
        unique_id=DHCP_UNIQUE_ID,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip="192.168.178.200",
            hostname="justnimbus",
            macaddress="aabbccddeeff",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: "192.168.178.200", CONF_PORT: 1884}
    mock_local_client.validate_connection.assert_not_called()


async def test_dhcp_discovery_already_configured_manually(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_local_client: FakeLocalClient,
) -> None:
    """Test DHCP discovery aborts if the same host and port are manually configured."""
    mock_local_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_local_client.validate_connection.assert_not_called()


@pytest.mark.parametrize(
    ("side_effect", "expected_reason"),
    [
        pytest.param(
            JustNimbusConnectionError("connection failed"),
            "cannot_connect",
            id="connection_error",
        ),
        pytest.param(
            RuntimeError("unexpected"),
            "unknown",
            id="unknown",
        ),
    ],
)
async def test_dhcp_discovery_errors(
    hass: HomeAssistant,
    mock_local_client: FakeLocalClient,
    side_effect: Exception,
    expected_reason: str,
) -> None:
    """Test DHCP discovery aborts when MQTT validation fails."""
    mock_local_client.validate_connection.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason


@pytest.mark.usefixtures("mock_local_client")
async def test_dhcp_discovery_concurrent_manual_entry(
    hass: HomeAssistant,
    mock_local_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test confirming DHCP discovery aborts if a manual entry was added meantime."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    mock_local_config_entry.add_to_hass(hass)

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0
