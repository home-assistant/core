"""Tests for Comelit SimpleHome config flow."""

from unittest.mock import AsyncMock

from aiocomelit import CannotAuthenticate, CannotConnect
from aiocomelit.const import BRIDGE, COVER, VEDO
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.comelit.config_flow import (
    InvalidPin,
    InvalidVedoAuth,
    InvalidVedoPin,
)
from homeassistant.components.comelit.const import (
    CONF_TRAVEL_TIME,
    CONF_VEDO_PIN,
    DEFAULT_PORT,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_HOST,
    CONF_PIN,
    CONF_PORT,
    CONF_TYPE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import setup_integration
from .const import (
    BAD_PIN,
    BRIDGE_HOST,
    BRIDGE_PIN,
    BRIDGE_PORT,
    BRIDGE_VEDO_PIN,
    FAKE_PIN,
    VEDO_HOST,
    VEDO_PIN,
    VEDO_PORT,
)


async def test_flow_serial_bridge(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test starting a flow by user."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: BRIDGE_HOST,
        CONF_PORT: BRIDGE_PORT,
        CONF_PIN: BRIDGE_PIN,
        CONF_TYPE: BRIDGE,
    }
    assert not result["result"].unique_id
    await hass.async_block_till_done()


async def test_flow_vedo(
    hass: HomeAssistant,
    mock_vedo: AsyncMock,
    mock_vedo_config_entry: MockConfigEntry,
) -> None:
    """Test starting a flow by user."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: VEDO_HOST,
            CONF_PORT: VEDO_PORT,
            CONF_PIN: VEDO_PIN,
            CONF_TYPE: VEDO,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: VEDO_HOST,
        CONF_PORT: VEDO_PORT,
        CONF_PIN: VEDO_PIN,
        CONF_TYPE: VEDO,
    }
    assert not result["result"].unique_id
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (CannotConnect, "cannot_connect"),
        (CannotAuthenticate, "invalid_auth"),
        (ConnectionResetError, "unknown"),
        (InvalidPin, "invalid_pin"),
        (InvalidVedoPin, "invalid_vedo_pin"),
        (InvalidVedoAuth, "invalid_vedo_auth"),
    ],
)
async def test_exception_connection(
    hass: HomeAssistant,
    mock_vedo: AsyncMock,
    mock_vedo_config_entry: MockConfigEntry,
    side_effect,
    error,
) -> None:
    """Test starting a flow by user with a connection error."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "user"

    mock_vedo.login.side_effect = side_effect

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: VEDO_HOST,
            CONF_PORT: VEDO_PORT,
            CONF_PIN: VEDO_PIN,
            CONF_TYPE: VEDO,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}

    mock_vedo.login.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: VEDO_HOST,
            CONF_PORT: VEDO_PORT,
            CONF_PIN: VEDO_PIN,
            CONF_TYPE: VEDO,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == VEDO_HOST
    assert result["data"] == {
        CONF_HOST: VEDO_HOST,
        CONF_PORT: VEDO_PORT,
        CONF_PIN: VEDO_PIN,
        CONF_TYPE: VEDO,
    }


async def test_reauth_successful(
    hass: HomeAssistant,
    mock_vedo: AsyncMock,
    mock_vedo_config_entry: MockConfigEntry,
) -> None:
    """Test starting a reauthentication flow."""

    mock_vedo_config_entry.add_to_hass(hass)
    result = await mock_vedo_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PIN: FAKE_PIN,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (CannotConnect, "cannot_connect"),
        (CannotAuthenticate, "invalid_auth"),
        (ConnectionResetError, "unknown"),
        (InvalidPin, "invalid_pin"),
    ],
)
async def test_reauth_not_successful(
    hass: HomeAssistant,
    mock_vedo: AsyncMock,
    mock_vedo_config_entry: MockConfigEntry,
    side_effect: Exception,
    error: str,
) -> None:
    """Test starting a reauthentication flow but no connection found."""
    mock_vedo_config_entry.add_to_hass(hass)
    result = await mock_vedo_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    mock_vedo.login.side_effect = side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PIN: FAKE_PIN,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}

    mock_vedo.login.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PIN: VEDO_PIN,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_vedo_config_entry.data[CONF_PIN] == VEDO_PIN


@pytest.mark.parametrize(
    ("vedo_input", "expected_vedo_pin"),
    [
        pytest.param({}, BRIDGE_VEDO_PIN, id="kept"),
        pytest.param({CONF_VEDO_PIN: ""}, BRIDGE_VEDO_PIN, id="empty"),
        pytest.param({CONF_VEDO_PIN: FAKE_PIN}, FAKE_PIN, id="changed"),
    ],
)
async def test_reauth_vedo_pin(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
    vedo_input: dict[str, str],
    expected_vedo_pin: str,
) -> None:
    """Test reauthentication keeps the VEDO PIN unless a new one is entered."""
    mock_serial_bridge_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_serial_bridge_config_entry,
        data={**mock_serial_bridge_config_entry.data, CONF_VEDO_PIN: BRIDGE_VEDO_PIN},
    )
    result = await mock_serial_bridge_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_PIN: FAKE_PIN, **vedo_input},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_serial_bridge_config_entry.data == {
        CONF_HOST: BRIDGE_HOST,
        CONF_PORT: BRIDGE_PORT,
        CONF_PIN: FAKE_PIN,
        CONF_TYPE: BRIDGE,
        CONF_VEDO_PIN: expected_vedo_pin,
    }


@pytest.mark.parametrize(
    ("vedo_pin", "vedo_enabled", "error"),
    [
        (BAD_PIN, True, "invalid_vedo_pin"),
        (FAKE_PIN, False, "invalid_vedo_auth"),
    ],
)
async def test_reauth_invalid_vedo_pin(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
    vedo_pin: str,
    vedo_enabled: bool,
    error: str,
) -> None:
    """Test reauthentication with a VEDO PIN that is not accepted."""
    mock_serial_bridge_config_entry.add_to_hass(hass)
    result = await mock_serial_bridge_config_entry.start_reauth_flow(hass)

    mock_serial_bridge.vedo_enabled.return_value = vedo_enabled
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_PIN: BRIDGE_PIN, CONF_VEDO_PIN: vedo_pin},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_serial_bridge.vedo_enabled.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_PIN: BRIDGE_PIN, CONF_VEDO_PIN: BRIDGE_VEDO_PIN},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_serial_bridge_config_entry.data[CONF_VEDO_PIN] == BRIDGE_VEDO_PIN


async def test_reconfigure_successful(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test that the host can be reconfigured."""
    mock_serial_bridge_config_entry.add_to_hass(hass)
    result = await mock_serial_bridge_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    # original entry
    assert mock_serial_bridge_config_entry.data[CONF_HOST] == "fake_bridge_host"

    new_host = "new_bridge_host"

    reconfigure_result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: new_host,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
            CONF_VEDO_PIN: BRIDGE_VEDO_PIN,
        },
    )

    assert reconfigure_result["type"] is FlowResultType.ABORT
    assert reconfigure_result["reason"] == "reconfigure_successful"

    # changed entry
    assert mock_serial_bridge_config_entry.data[CONF_HOST] == new_host


async def test_reconfigure_legacy_entry_without_port(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
) -> None:
    """Test reconfiguring an entry created before the port field existed."""
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: BRIDGE_HOST,
            CONF_PIN: BRIDGE_PIN,
            CONF_TYPE: BRIDGE,
        },
        entry_id="legacy_serial_bridge_config_entry_id",
        minor_version=2,
    )
    legacy_entry.add_to_hass(hass)

    result = await legacy_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    port_marker = next(key for key in result["data_schema"].schema if key == CONF_PORT)
    assert port_marker.default() == DEFAULT_PORT


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (CannotConnect, "cannot_connect"),
        (CannotAuthenticate, "invalid_auth"),
        (ConnectionResetError, "unknown"),
        (InvalidPin, "invalid_pin"),
        (InvalidVedoPin, "invalid_vedo_pin"),
        (InvalidVedoAuth, "invalid_vedo_auth"),
    ],
)
async def test_reconfigure_fails(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
    side_effect: Exception,
    error: str,
) -> None:
    """Test that the host can be reconfigured."""
    mock_serial_bridge_config_entry.add_to_hass(hass)
    result = await mock_serial_bridge_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    mock_serial_bridge.login.side_effect = side_effect

    reconfigure_result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "192.168.100.60",
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
        },
    )

    assert reconfigure_result["type"] is FlowResultType.FORM
    assert reconfigure_result["step_id"] == "reconfigure"
    assert reconfigure_result["errors"] == {"base": error}

    mock_serial_bridge.login.side_effect = None

    reconfigure_result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "192.168.100.61",
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
        },
    )

    assert reconfigure_result["type"] is FlowResultType.ABORT
    assert reconfigure_result["reason"] == "reconfigure_successful"
    assert mock_serial_bridge_config_entry.data == {
        CONF_HOST: "192.168.100.61",
        CONF_PORT: BRIDGE_PORT,
        CONF_PIN: BRIDGE_PIN,
        CONF_TYPE: BRIDGE,
    }


async def test_pin_format_serial_bridge(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test PIN is valid format."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BAD_PIN,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_pin"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: BRIDGE_HOST,
        CONF_PORT: BRIDGE_PORT,
        CONF_PIN: BRIDGE_PIN,
        CONF_TYPE: BRIDGE,
    }
    assert not result["result"].unique_id
    await hass.async_block_till_done()


async def test_flow_serial_bridge_with_vedo_pin(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test starting a flow by user with VEDO PIN."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    # Mock vedo_enabled to return True
    mock_serial_bridge.vedo_enabled.return_value = True

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
            CONF_VEDO_PIN: BRIDGE_VEDO_PIN,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: BRIDGE_HOST,
        CONF_PORT: BRIDGE_PORT,
        CONF_PIN: BRIDGE_PIN,
        CONF_VEDO_PIN: BRIDGE_VEDO_PIN,
        CONF_TYPE: BRIDGE,
    }
    assert not result["result"].unique_id
    await hass.async_block_till_done()


async def test_flow_serial_bridge_with_invalid_vedo_pin(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test starting a flow with invalid VEDO PIN."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
            CONF_VEDO_PIN: BAD_PIN,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_vedo_pin"}

    # Test with correct VEDO PIN
    mock_serial_bridge.vedo_enabled.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
            CONF_VEDO_PIN: BRIDGE_VEDO_PIN,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_flow_serial_bridge_with_vedo_auth_failure(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test starting a flow with VEDO authentication failure."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    # Mock vedo_enabled to return False (authentication failed)
    mock_serial_bridge.vedo_enabled.return_value = False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
            CONF_VEDO_PIN: BRIDGE_VEDO_PIN,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_vedo_auth"}

    mock_serial_bridge.vedo_enabled.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: BRIDGE_HOST,
            CONF_PORT: BRIDGE_PORT,
            CONF_PIN: BRIDGE_PIN,
            CONF_VEDO_PIN: BRIDGE_VEDO_PIN,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_flow_cover_travel_time(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test setting a cover travel time via the options flow."""
    await setup_integration(hass, mock_serial_bridge_config_entry)

    result = await hass.config_entries.options.async_init(
        mock_serial_bridge_config_entry.entry_id
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    entity_selector = result["data_schema"].schema[CONF_ENTITY_ID]
    assert entity_selector.config["include_entities"] == ["cover.cover0"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_ENTITY_ID: "cover.cover0"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cover_settings"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_TRAVEL_TIME: 40},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_TRAVEL_TIME: {"serial_bridge_config_entry_id-0": 40}}
    assert mock_serial_bridge_config_entry.options == {
        CONF_TRAVEL_TIME: {"serial_bridge_config_entry_id-0": 40}
    }


async def test_options_flow_cover_travel_time_update_preserves_others(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test updating one cover's travel time preserves other covers' values."""
    await setup_integration(hass, mock_serial_bridge_config_entry)
    hass.config_entries.async_update_entry(
        mock_serial_bridge_config_entry,
        options={CONF_TRAVEL_TIME: {"serial_bridge_config_entry_id-1": 50}},
    )

    result = await hass.config_entries.options.async_init(
        mock_serial_bridge_config_entry.entry_id
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_ENTITY_ID: "cover.cover0"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_TRAVEL_TIME: 40},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_TRAVEL_TIME: {
            "serial_bridge_config_entry_id-1": 50,
            "serial_bridge_config_entry_id-0": 40,
        }
    }


@pytest.mark.parametrize(
    ("config_entry_fixture", "supports_options"),
    [
        pytest.param("mock_serial_bridge_config_entry", True, id="bridge"),
        pytest.param("mock_vedo_config_entry", False, id="vedo"),
    ],
)
@pytest.mark.usefixtures("mock_serial_bridge", "mock_vedo")
async def test_options_flow_support(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    config_entry_fixture: str,
    supports_options: bool,
) -> None:
    """Test the options flow is only offered for bridge entries."""
    config_entry: MockConfigEntry = request.getfixturevalue(config_entry_fixture)
    await setup_integration(hass, config_entry)

    assert config_entry.supports_options is supports_options


async def test_options_flow_no_covers(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
) -> None:
    """Test the options flow aborts when the bridge has no covers."""
    mock_serial_bridge.get_all_devices.return_value[COVER] = {}
    await setup_integration(hass, mock_serial_bridge_config_entry)

    result = await hass.config_entries.options.async_init(
        mock_serial_bridge_config_entry.entry_id
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_covers"
