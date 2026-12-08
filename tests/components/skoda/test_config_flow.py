"""Test the Škoda config flow."""

from unittest.mock import AsyncMock

from probatio import to_field_list
import pytest
from pytest_homeassistant.common import MockConfigEntry
from skoda_public_api.api_layer.exceptions import (
    OpenApiAuthenticationError,
    OpenApiError,
    OpenApiForbiddenError,
    OpenApiRateLimitError,
    OpenApiServerError,
    OpenApiTimeoutError,
    OpenApiVehicleNotFoundError,
)

from homeassistant import config_entries
from homeassistant.components.skoda.const import CONF_SPIN, CONF_VIN, DOMAIN
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv

from . import setup_integration
from .conftest import API_KEY, SPIN, VIN

USER_INPUT = {
    CONF_VIN: VIN,
    CONF_API_KEY: API_KEY,
}

API_ERRORS = [
    pytest.param(OpenApiTimeoutError(), "timeout_connect", id="timeout"),
    pytest.param(OpenApiAuthenticationError(), "invalid_auth", id="invalid_auth"),
    pytest.param(OpenApiForbiddenError(), "access_forbidden", id="access_forbidden"),
    pytest.param(
        OpenApiVehicleNotFoundError(), "vehicle_not_found", id="vehicle_not_found"
    ),
    pytest.param(
        OpenApiRateLimitError(), "rate_limit_exceeded", id="rate_limit_exceeded"
    ),
    pytest.param(
        OpenApiServerError("server error"), "cannot_connect", id="server_error"
    ),
    pytest.param(OpenApiError("bad request"), "api_error", id="api_error"),
    pytest.param(RuntimeError("unexpected"), "unknown", id="unknown"),
]


async def _init_flow(hass: HomeAssistant) -> ConfigFlowResult:
    """Start the user config flow."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _configure_flow(
    hass: HomeAssistant, flow_id: str, user_input: dict | None = None
) -> ConfigFlowResult:
    """Submit the vehicle data form."""
    return await hass.config_entries.flow.async_configure(
        flow_id, USER_INPUT if user_input is None else user_input
    )


async def test_form_shown(hass: HomeAssistant) -> None:
    """Test we get the form."""
    result = await _init_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}


def _serialized_api_key_field(result: ConfigFlowResult) -> dict:
    """Return the API key field as the frontend receives it."""
    fields = to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    return next(
        field
        for field in fields
        if isinstance(field, dict) and field["name"] == CONF_API_KEY
    )


async def test_user_form_masks_api_key(hass: HomeAssistant) -> None:
    """Test the API key is entered in a masked password field."""
    result = await _init_flow(hass)

    assert _serialized_api_key_field(result)["selector"]["text"]["type"] == "password"


@pytest.mark.usefixtures("mock_skoda_client")
async def test_success(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test successful flow with a vehicle that reports its name."""
    result = await _init_flow(hass)
    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Škoda Enyaq Coupé"
    assert result["result"].unique_id == VIN
    assert result["data"] == {
        CONF_VIN: VIN,
        CONF_API_KEY: API_KEY,
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_success_without_vehicle_name(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test successful flow falls back to the VIN when the name is missing."""
    mock_skoda_client.get_vehicle.return_value.vehicle.name = None

    result = await _init_flow(hass)
    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Škoda {VIN}"
    assert result["result"].unique_id == VIN
    assert len(mock_setup_entry.mock_calls) == 1


async def test_invalid_vin_length(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test the VIN length is validated before contacting the API."""
    result = await _init_flow(hass)
    result = await _configure_flow(
        hass, result["flow_id"], {**USER_INPUT, CONF_VIN: VIN[:-1]}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_VIN: "invalid_vin_length"}
    mock_skoda_client.get_vehicle.assert_not_called()

    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == VIN
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_skoda_client")
async def test_duplicate_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the same VIN cannot be configured twice."""
    mock_config_entry.add_to_hass(hass)

    result = await _init_flow(hass)
    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(("exception", "expected_error"), API_ERRORS)
async def test_api_errors(
    hass: HomeAssistant,
    exception: Exception,
    expected_error: str,
    mock_setup_entry: AsyncMock,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test API failures show an error and the flow recovers on retry."""
    mock_skoda_client.get_vehicle.side_effect = exception

    result = await _init_flow(hass)
    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    mock_skoda_client.get_vehicle.side_effect = None
    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Škoda Enyaq Coupé"
    assert result["result"].unique_id == VIN
    assert mock_skoda_client.get_vehicle.await_count == 2
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reauth_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a successful reauth stores the new API key and reloads the entry."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert _serialized_api_key_field(result)["selector"]["text"]["type"] == "password"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: " new-api-key "}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_VIN: VIN, CONF_API_KEY: "new-api-key"}
    mock_skoda_client.get_vehicle.assert_awaited_once_with(VIN)
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(("exception", "expected_error"), API_ERRORS)
async def test_reauth_errors(
    hass: HomeAssistant,
    exception: Exception,
    expected_error: str,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test reauth failures show an error and the flow recovers on retry."""
    mock_config_entry.add_to_hass(hass)
    mock_skoda_client.get_vehicle.side_effect = exception

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": expected_error}

    mock_skoda_client.get_vehicle.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-api-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])
@pytest.mark.parametrize(
    ("spin_input", "expected_options"),
    [
        pytest.param({CONF_SPIN: f" {SPIN} "}, {CONF_SPIN: SPIN}, id="with_spin"),
        pytest.param({}, {}, id="skipped"),
    ],
)
async def test_spin_step(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    spin_input: dict[str, str],
    expected_options: dict[str, str],
) -> None:
    """Test a vehicle with functions that need the S-PIN asks for it, optionally."""
    result = await _init_flow(hass)
    result = await _configure_flow(hass, result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "spin"
    assert result["description_placeholders"] == {"name": "Škoda Octavia"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], spin_input
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Škoda Octavia"
    assert result["data"] == {CONF_VIN: VIN, CONF_API_KEY: API_KEY}
    assert result["options"] == expected_options
    assert result["result"].unique_id == VIN
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])
@pytest.mark.parametrize("invalid_spin", ["123", "12345", "12a4", "١٢٣٤"])
async def test_spin_step_invalid_spin(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, invalid_spin: str
) -> None:
    """Test a malformed S-PIN shows an error and the flow recovers on retry."""
    result = await _init_flow(hass)
    result = await _configure_flow(hass, result["flow_id"])
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SPIN: invalid_spin}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "spin"
    assert result["errors"] == {CONF_SPIN: "invalid_spin"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SPIN: SPIN}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {CONF_SPIN: SPIN}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])
@pytest.mark.parametrize(
    ("entry_options", "spin_input", "expected_options"),
    [
        pytest.param({}, {CONF_SPIN: SPIN}, {CONF_SPIN: SPIN}, id="add"),
        pytest.param(
            {CONF_SPIN: SPIN}, {CONF_SPIN: "4321"}, {CONF_SPIN: "4321"}, id="change"
        ),
        pytest.param({CONF_SPIN: SPIN}, {}, {}, id="remove"),
    ],
)
async def test_options_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    spin_input: dict[str, str],
    expected_options: dict[str, str],
) -> None:
    """Test the S-PIN can be added, changed and removed in the options."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], spin_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == expected_options


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])
async def test_options_flow_invalid_spin(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a malformed S-PIN in the options shows an error and can be corrected."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SPIN: "12"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SPIN: "invalid_spin"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SPIN: SPIN}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_SPIN: SPIN}


@pytest.mark.usefixtures("mock_skoda_client")
async def test_options_flow_spin_not_required(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the options tell when the vehicle has nothing that needs the S-PIN."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "spin_not_required"


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_incomplete.json"])
async def test_options_flow_operations_unavailable(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the S-PIN can be entered while the operations are not known."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SPIN: SPIN}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_SPIN: SPIN}


async def test_options_flow_entry_not_loaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the S-PIN can be entered while the vehicle data is not available."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
