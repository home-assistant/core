"""Test the Open Hardware Monitor config flow."""

import json
from typing import Any
from unittest.mock import AsyncMock, patch

from pyopenhwmon import (
    OHMConnectionError,
    OHMDataError,
    OHMHTTPError,
    OHMNotFoundError,
    OHMTimeoutError,
)
from pyopenhwmon.parsing import parse_data
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_fixture,
    get_schema_suggested_value,
)

from homeassistant.components.openhardwaremonitor.const import DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import CONF_ENTITY_NAMESPACE, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

IMPORT_DATA = {
    CONF_HOST: "localhost",
    CONF_PORT: 8085,
}


async def _async_load_ohm_data(hass: HomeAssistant):
    """Load and parse the OHM fixture data."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    return parse_data(json.loads(fixture))


async def test_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test the user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_PORT) == 8085

    ohm_data = await _async_load_ohm_data(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: 8085},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "localhost"
    assert result["data"] == {CONF_HOST: "localhost", CONF_PORT: 8085}
    assert result["result"].unique_id == "localhost:8085"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("exception", "errors"),
    [
        pytest.param(
            OHMConnectionError("Connection error"),
            {"base": "cannot_connect"},
            id="connection",
        ),
        pytest.param(
            OHMDataError("Invalid data"),
            {"base": "invalid_data"},
            id="data_error",
        ),
        pytest.param(
            OHMTimeoutError("Timeout"),
            {"base": "timeout_connect"},
            id="timeout",
        ),
        pytest.param(
            OHMNotFoundError(404, "http://localhost:8085/data.json"),
            {"base": "not_an_ohm_server"},
            id="not_found",
        ),
        pytest.param(
            OHMHTTPError(401, "http://localhost:8085/data.json"),
            {"base": "not_an_ohm_server"},
            id="http_error",
        ),
        pytest.param(
            ValueError("Unexpected error"),
            {"base": "unknown"},
            id="unexpected",
        ),
    ],
)
async def test_user_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    exception: Exception,
    errors: dict[str, str],
) -> None:
    """Test the user flow reports each validation failure."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(side_effect=exception),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: 8085},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    ohm_data = await _async_load_ohm_data(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: 8085},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "localhost:8085"


async def test_user_empty_host(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test that an empty host returns an invalid_host error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "", CONF_PORT: 8085},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_host"}

    ohm_data = await _async_load_ohm_data(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: 8085},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "localhost:8085"


async def test_user_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    ohm_data = await _async_load_ohm_data(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ) as mock_get_data:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: 8085},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_get_data.assert_not_awaited()


async def test_user_concurrent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if a concurrent flow creates the entry during validation."""
    ohm_data = await _async_load_ohm_data(hass)

    async def _create_entry_during_validation():
        """Register the entry to simulate a concurrent flow finishing."""
        mock_config_entry.add_to_hass(hass)
        return ohm_data

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(side_effect=_create_entry_during_validation),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: 8085},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("import_data", "expected_data"),
    [
        pytest.param(
            IMPORT_DATA,
            {CONF_HOST: "localhost", CONF_PORT: 8085},
            id="without_namespace",
        ),
        pytest.param(
            {**IMPORT_DATA, CONF_ENTITY_NAMESPACE: "ns"},
            {CONF_HOST: "localhost", CONF_PORT: 8085, CONF_ENTITY_NAMESPACE: "ns"},
            id="with_namespace",
        ),
    ],
)
async def test_import(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    import_data: dict[str, Any],
    expected_data: dict[str, Any],
) -> None:
    """Test importing a configuration."""
    ohm_data = await _async_load_ohm_data(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=import_data,
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "localhost"
    assert result["data"] == expected_data
    assert result["result"].unique_id == "localhost:8085"
    assert len(mock_setup_entry.mock_calls) == 1


async def test_import_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if already configured."""
    mock_config_entry.add_to_hass(hass)

    ohm_data = await _async_load_ohm_data(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ) as mock_get_data:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_get_data.assert_not_awaited()


async def test_import_retryable(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a retryable import error still creates the entry."""
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(side_effect=OHMConnectionError("Connection error")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "localhost", CONF_PORT: 8085}
    assert result["result"].unique_id == "localhost:8085"
    assert len(mock_setup_entry.mock_calls) == 1


async def test_import_non_retryable(hass: HomeAssistant) -> None:
    """Test a non-retryable import error aborts the flow."""
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(
            side_effect=OHMNotFoundError(404, "http://localhost:8085/data.json")
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_an_ohm_server"


async def test_import_concurrent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if a concurrent import creates the entry during validation."""
    ohm_data = await _async_load_ohm_data(hass)

    async def _create_entry_during_validation():
        """Register the entry to simulate a concurrent import finishing."""
        mock_config_entry.add_to_hass(hass)
        return ohm_data

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(side_effect=_create_entry_during_validation),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
