"""Tests for the Tankerkoening integration."""

from unittest.mock import AsyncMock

from aiotankerkoenig import PriceInfo, Status
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant


@pytest.mark.usefixtures("setup_integration")
async def test_binary_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tankerkoenig binary sensors."""

    state = hass.states.get("binary_sensor.station_somewhere_street_1_status")
    assert state
    assert state.state == STATE_ON
    assert state.attributes == snapshot


@pytest.mark.parametrize(
    ("status", "expected_state"),
    [
        pytest.param(Status.OPEN, STATE_ON, id="open"),
        pytest.param(Status.CLOSED, STATE_OFF, id="closed"),
        pytest.param(Status.NO_PRICES, STATE_UNKNOWN, id="no_prices"),
    ],
)
async def test_binary_sensor_status(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tankerkoenig: AsyncMock,
    status: Status,
    expected_state: str,
) -> None:
    """Test the state for each station status."""
    tankerkoenig.prices.return_value = {
        "3bcd61da-xxxx-xxxx-xxxx-19d5523a7ae8": PriceInfo(status=status)
    }
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.station_somewhere_street_1_status")
    assert state
    assert state.state == expected_state
