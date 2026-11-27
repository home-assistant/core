"""Test the Anova BLE config flow."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

from homeassistant.components.anova_ble.client import AnovaBLEError
from homeassistant.components.anova_ble.const import DOMAIN
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import (
    ANOVA_DISCOVERY_INFO,
    NOT_ANOVA_DISCOVERY_INFO,
    UNNAMED_ANOVA_DISCOVERY_INFO,
)


async def test_bluetooth_discovery(hass: HomeAssistant, mock_anova: MagicMock) -> None:
    """Test a discovered cooker is checked and added after confirmation."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=ANOVA_DISCOVERY_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    mock_anova.async_get_state.assert_not_called()

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Anova (EEFF)"
    assert result["data"] == {CONF_ADDRESS: ANOVA_DISCOVERY_INFO.address}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"
    mock_anova.async_get_state.assert_awaited_once()
    mock_anova.async_disconnect.assert_awaited_once()


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        pytest.param(AnovaBLEError("boom"), "cannot_connect", id="cannot_connect"),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_bluetooth_discovery_errors(
    hass: HomeAssistant,
    mock_anova: MagicMock,
    side_effect: Exception,
    reason: str,
) -> None:
    """Test a discovered device that fails the check is not added."""
    mock_anova.async_get_state.side_effect = side_effect
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=ANOVA_DISCOVERY_INFO
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    mock_anova.async_disconnect.assert_awaited_once()


async def test_bluetooth_discovery_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test discovery of a configured cooker is aborted."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=ANOVA_DISCOVERY_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow(hass: HomeAssistant, mock_anova: MagicMock) -> None:
    """Test picking a cooker found by name or by its service."""
    for info in (
        ANOVA_DISCOVERY_INFO,
        UNNAMED_ANOVA_DISCOVERY_INFO,
        NOT_ANOVA_DISCOVERY_INFO,
    ):
        inject_bluetooth_service_info(hass, info)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert set(result["data_schema"].schema[CONF_ADDRESS].container) == {
        ANOVA_DISCOVERY_INFO.address,
        UNNAMED_ANOVA_DISCOVERY_INFO.address,
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: UNNAMED_ANOVA_DISCOVERY_INFO.address}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: UNNAMED_ANOVA_DISCOVERY_INFO.address}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:01"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(AnovaBLEError("boom"), "cannot_connect", id="cannot_connect"),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_user_flow_errors_recover(
    hass: HomeAssistant,
    mock_anova: MagicMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Test the user flow shows an error and can be retried."""
    inject_bluetooth_service_info(hass, ANOVA_DISCOVERY_INFO)
    mock_anova.async_get_state.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ANOVA_DISCOVERY_INFO.address}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_anova.async_get_state.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ANOVA_DISCOVERY_INFO.address}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_no_devices(hass: HomeAssistant) -> None:
    """Test the user flow aborts when no cooker is nearby."""
    inject_bluetooth_service_info(hass, NOT_ANOVA_DISCOVERY_INFO)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_flow_skips_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test configured cookers are not offered again."""
    mock_config_entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, ANOVA_DISCOVERY_INFO)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
