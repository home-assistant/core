"""Test the Airobot diagnostics."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant


@pytest.fixture
def platforms() -> list[Platform]:
    """Diagnostics do not need any platform set up."""
    return [Platform.SENSOR]


async def test_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics."""
    result = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)

    assert result == snapshot


async def test_vu_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_vu_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test VU config entry diagnostics."""
    result = await get_diagnostics_for_config_entry(
        hass, hass_client, init_vu_integration
    )

    assert result == snapshot
