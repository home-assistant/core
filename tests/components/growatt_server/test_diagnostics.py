"""Tests for the diagnostics data provided by the Growatt Server integration."""

from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.core import HomeAssistant

from . import setup_integration


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test diagnostics for V1 API (token auth) config entry."""
    await setup_integration(hass, mock_config_entry)

    assert await get_diagnostics_for_config_entry(
        hass,
        hass_client,
        mock_config_entry,
    ) == snapshot(exclude=props("created_at", "modified_at", "entry_id"))


async def test_diagnostics_classic_api(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    mock_growatt_classic_api: MagicMock,
    mock_config_entry_classic: MockConfigEntry,
) -> None:
    """Test diagnostics for Classic API (password auth) config entry."""
    await setup_integration(hass, mock_config_entry_classic)

    result = await get_diagnostics_for_config_entry(
        hass,
        hass_client,
        mock_config_entry_classic,
    )
    assert result == snapshot(exclude=props("created_at", "modified_at", "entry_id"))
    # Verify credentials are redacted
    assert result["config_entry"]["data"]["password"] == "**REDACTED**"
    assert result["config_entry"]["data"]["username"] == "**REDACTED**"


async def test_diagnostics_classic_inverter_v1_api(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the serial number of a classic inverter is redacted with the V1 API."""
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "INV123456", "type": 1}]
    }
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert result["devices"][0]["device_type"] == "inverter"
    assert result["devices"][0]["data"]["serialNum"] == "**REDACTED**"
