"""Tests for the Danfoss Air sensor platform."""

import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.mark.usefixtures("mock_danfoss_client")
async def test_sensor_states(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensor states after the first poll."""
    await setup_integration(hass)

    states = hass.states.async_all(Platform.SENSOR)
    assert sorted(states, key=lambda state: state.entity_id) == snapshot
