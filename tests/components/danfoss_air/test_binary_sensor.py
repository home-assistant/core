"""Tests for the Danfoss Air binary sensor platform."""

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.mark.usefixtures("mock_danfoss_client")
@pytest.mark.parametrize(
    "mock_danfoss_client",
    [pytest.param({"away_mode": True}, id="away-mode")],
    indirect=True,
)
async def test_binary_sensor_states(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensor states after the first poll."""
    await setup_integration(hass)

    states = hass.states.async_all(Platform.BINARY_SENSOR)
    assert sorted(states, key=lambda state: state.entity_id) == snapshot
