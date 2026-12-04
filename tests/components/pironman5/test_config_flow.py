"""Tests for the Pironman 5 config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

from pironman import PironmanConnectionError, PironmanDeviceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.pironman5.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import MAC, USER_INPUT


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param(
            {"id": "pironman5-max", "name": "Pironman 5 Max"},
            id="explicit-id",
        ),
        pytest.param(
            {"model": "pironman5-max", "name": "Pironman 5 Max"},
            id="normalized-model-without-id",
        ),
        pytest.param(
            {"name": "Pironman 5 Max"},
            id="explicit-model-name",
        ),
    ],
)
async def test_user_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_client: MagicMock,
    metadata: dict[str, str],
) -> None:
    """Test successful configuration with supported metadata."""
    mock_client.async_get_device_metadata.return_value = PironmanDeviceInfo.from_api(
        metadata
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == MAC
    assert mock_setup_entry.call_count == 1


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("method", "value", "expected_error"),
    [
        pytest.param(
            "async_get_device_metadata",
            PironmanConnectionError("Unavailable"),
            "cannot_connect",
            id="connection-error",
        ),
        pytest.param(
            "async_get_device_identity",
            None,
            "missing_identity",
            id="missing-identity",
        ),
        pytest.param(
            "async_get_data",
            {},
            "invalid_data",
            id="empty-data",
        ),
        pytest.param(
            "async_get_data",
            {"unrelated_field": 123},
            "invalid_data",
            id="unsupported-telemetry",
        ),
        pytest.param(
            "async_get_data",
            {
                "cpu_temperature": None,
                "cpu_percent": True,
                "memory_percent": "invalid",
            },
            "invalid_data",
            id="invalid-telemetry",
        ),
        pytest.param(
            "async_get_device_metadata",
            PironmanDeviceInfo.from_api(
                {
                    "id": "unknown-device",
                    "name": "Unsupported device",
                    "version": "1.0",
                    "peripherals": [],
                }
            ),
            "unsupported_device",
            id="unsupported-device",
        ),
        pytest.param(
            "async_get_device_metadata",
            PironmanDeviceInfo.from_api({"name": "Pironman 5"}),
            "unsupported_device",
            id="ambiguous-model",
        ),
        pytest.param(
            "async_get_device_metadata",
            PironmanDeviceInfo.from_api({"id": "pironman5-pro-max"}),
            "unsupported_device",
            id="unsupported-pro-max",
        ),
        pytest.param(
            "async_get_data",
            {"cpu_temperature": 10**400},
            "invalid_data",
            id="overflow-only",
        ),
    ],
)
async def test_error_recovery(
    hass: HomeAssistant,
    mock_client: MagicMock,
    method: str,
    value: object,
    expected_error: str,
) -> None:
    """Test setup errors followed by successful recovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch.object(
        mock_client,
        method,
        AsyncMock(side_effect=[value]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MAC


@pytest.mark.usefixtures("mock_client", "mock_setup_entry")
async def test_invalid_host_recovery(
    hass: HomeAssistant,
) -> None:
    """Test invalid host handling and recovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch(
        "homeassistant.components.pironman5.config_flow.PironmanClient",
        side_effect=ValueError("Invalid host"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_host"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MAC


@pytest.mark.usefixtures("mock_client")
async def test_duplicate_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Prevent configuration of the same identity twice."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, "host": "192.0.2.20"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
