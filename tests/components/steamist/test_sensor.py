"""Tests for the steamist sensos."""

import pytest

from homeassistant.const import EntityStateAttribute, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant

from . import (
    MOCK_ASYNC_GET_STATUS_ACTIVE,
    MOCK_ASYNC_GET_STATUS_INACTIVE,
    _async_setup_entry_with_status,
)


@pytest.mark.usefixtures("mock_aio_discovery")
async def test_steam_active(hass: HomeAssistant) -> None:
    """Test that the sensors are setup with the expected values when steam is active."""
    await _async_setup_entry_with_status(hass, MOCK_ASYNC_GET_STATUS_ACTIVE)
    state = hass.states.get("sensor.steam_temperature")
    assert round(float(state.state)) == 39
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    state = hass.states.get("sensor.steam_minutes_remain")
    assert state.state == "14"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfTime.MINUTES
    )


@pytest.mark.usefixtures("mock_aio_discovery")
async def test_steam_inactive(hass: HomeAssistant) -> None:
    """Test sensors have expected values when steam is not active."""
    await _async_setup_entry_with_status(hass, MOCK_ASYNC_GET_STATUS_INACTIVE)
    state = hass.states.get("sensor.steam_temperature")
    assert round(float(state.state)) == 21
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    state = hass.states.get("sensor.steam_minutes_remain")
    assert state.state == "0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfTime.MINUTES
    )
