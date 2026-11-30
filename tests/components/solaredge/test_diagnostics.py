"""Tests for the SolarEdge diagnostics."""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.solaredge.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.core import HomeAssistant

from . import setup_integration
from .conftest import SolarEdgeV2Api
from .test_community import register_basic
from .test_v2_runtime import coordinator, entry_data

NOW = datetime(2033, 6, 7, 12, tzinfo=UTC)


@pytest.mark.usefixtures("recorder_mock", "solaredge_web_api")
async def test_diagnostics_web_login(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry_web_login: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Diagnostics of an entry with only the web login."""
    await setup_integration(hass, mock_config_entry_web_login)

    assert (
        await get_diagnostics_for_config_entry(
            hass, hass_client, mock_config_entry_web_login
        )
        == snapshot
    )


async def test_diagnostics_v2(hass: HomeAssistant, v2_api: SolarEdgeV2Api) -> None:
    """V2 diagnostics report readings and counts, never serial numbers."""
    entry = MockConfigEntry(domain="solaredge", data=entry_data())
    entry.add_to_hass(hass)
    coord = coordinator(hass, entry)
    register_basic(v2_api, NOW)
    with patch(
        "homeassistant.components.solaredge.coordinator.dt_util.utcnow",
        return_value=NOW,
    ):
        coord.async_set_updated_data(await coord._async_update_data())
    entry.runtime_data = {"v2_coordinator": coord}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["web_login_configured"] is False
    v2 = diagnostics["v2"]
    assert v2["readings"]["lifetime_energy"] == 12000
    assert v2["readings"]["storage_charge_energy"] == 30
    assert v2["battery_readings"] == 2
    assert v2["devices"] == {"inverters": 0, "meters": 0, "batteries": 1, "gateways": 0}
    assert v2["failures"] == 0
    assert "B1" not in str(diagnostics)
