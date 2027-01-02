"""Tests for Comelit Simplehome diagnostics platform."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.comelit.const import CONF_VEDO_PIN
from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_PIN
from homeassistant.core import HomeAssistant

from . import setup_integration
from .const import BRIDGE_VEDO_PIN


async def test_entry_diagnostics_bridge(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test Bridge config entry diagnostics."""
    await setup_integration(hass, mock_serial_bridge_config_entry)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_serial_bridge_config_entry
    ) == snapshot(
        exclude=props(
            "entry_id",
            "created_at",
            "modified_at",
        )
    )


@pytest.mark.parametrize("field", [CONF_PIN, CONF_VEDO_PIN])
async def test_entry_diagnostics_redacted(
    hass: HomeAssistant,
    mock_serial_bridge: AsyncMock,
    mock_serial_bridge_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    field: str,
) -> None:
    """Test sensitive data is redacted in diagnostics."""
    await setup_integration(hass, mock_serial_bridge_config_entry)
    hass.config_entries.async_update_entry(
        mock_serial_bridge_config_entry,
        data={**mock_serial_bridge_config_entry.data, CONF_VEDO_PIN: BRIDGE_VEDO_PIN},
    )

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_serial_bridge_config_entry
    )

    assert diagnostics["entry"]["data"][field] == REDACTED


async def test_entry_diagnostics_vedo(
    hass: HomeAssistant,
    mock_vedo: AsyncMock,
    mock_vedo_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test Vedo System config entry diagnostics."""
    await setup_integration(hass, mock_vedo_config_entry)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_vedo_config_entry
    ) == snapshot(
        exclude=props(
            "entry_id",
            "created_at",
            "modified_at",
        )
    )
