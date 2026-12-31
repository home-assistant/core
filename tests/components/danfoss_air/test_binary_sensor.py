"""Tests for the Danfoss Air binary sensor platform."""

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from . import setup_integration
from .conftest import READ_VALUES


@pytest.mark.usefixtures("mock_danfoss_client")
async def test_binary_sensor_states(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the binary sensor states after the first poll."""
    monkeypatch.setitem(READ_VALUES, "away_mode", True)
    await setup_integration(hass)

    states = hass.states.async_all(Platform.BINARY_SENSOR)
    assert sorted(states, key=lambda state: state.entity_id) == snapshot
