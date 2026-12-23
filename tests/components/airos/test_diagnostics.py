"""Diagnostic tests for airOS."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import Any, ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.airos.coordinator import AirOS8Data
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.mark.parametrize(
    "ap_status_fixture",
    [
        pytest.param("airos_loco5ac_ap-ptp.json", id="airos8"),
        pytest.param("airos_wave_nano_ap-ptp.json", id="wave"),
    ],
    indirect=True,
)
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_airos_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    ap_status_fixture: AirOS8Data,
    ap_firmware_fixture: dict[str, Any],
    snapshot: SnapshotAssertion,
    mock_async_get_firmware_data: AsyncMock,
) -> None:
    """Test diagnostics."""

    await setup_integration(hass, mock_config_entry)

    assert (
        await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)
        == snapshot
    )
