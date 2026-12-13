"""Tests for the De Lijn sensor platform."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pydelijn import (
    DeLijnAuthError,
    DeLijnConnectionError,
    DeLijnError,
    DeLijnNotFoundError,
    DeLijnResponseError,
)
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import NUMBER_OF_DEPARTURES, STOP_ID

ENTITY_ID = "sensor.brugsepoort_begijnhoflaan_gent"

CONFIG = {
    "sensor": {
        "platform": "delijn",
        "api_key": "secret",
        "next_departure": [
            {"stop_id": STOP_ID, "number_of_departures": NUMBER_OF_DEPARTURES}
        ],
    }
}


async def _setup(hass: HomeAssistant) -> None:
    """Set up the platform from YAML."""
    assert await async_setup_component(hass, "sensor", CONFIG)
    await hass.async_block_till_done()


async def _next_update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Advance time to trigger the next poll."""
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-02T14:00:00+00:00")
async def test_sensor(
    hass: HomeAssistant, mock_client: MagicMock, snapshot: SnapshotAssertion
) -> None:
    """Test the sensor state and attributes."""
    await _setup(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state == snapshot

    mock_client.get_passages.assert_awaited_with(STOP_ID, NUMBER_OF_DEPARTURES)
    mock_client.get_stop.assert_awaited_once_with(STOP_ID)

    passages = state.attributes["next_passages"]
    assert passages[0]["line_number"] == 56
    assert passages[0]["due_at_realtime"] == "2026-12-02T14:01:37+00:00"
    assert passages[1]["due_at_schedule"] == "2026-12-02T14:10:00+00:00"
    assert passages[1]["due_at_realtime"] is None


@pytest.mark.usefixtures("mock_client")
async def test_entity_name(hass: HomeAssistant) -> None:
    """Test the name and entity id come from the stop."""
    await _setup(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.name == "Brugsepoort (Begijnhoflaan), Gent"
    assert state.attributes["stopname"] == "Brugsepoort (Begijnhoflaan), Gent"


@pytest.mark.parametrize(
    "error",
    [
        DeLijnConnectionError("connection"),
        DeLijnAuthError("auth"),
        DeLijnNotFoundError("not found"),
        DeLijnResponseError("response"),
    ],
)
async def test_unavailable_on_error_and_recovery(
    hass: HomeAssistant,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: DeLijnError,
) -> None:
    """Test the sensor becomes unavailable on a library error and recovers."""
    await _setup(hass)
    passages = mock_client.get_passages.return_value

    mock_client.get_passages.side_effect = error
    await _next_update(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert STOP_ID in caplog.text
    assert str(error) in caplog.text

    mock_client.get_passages.side_effect = None
    mock_client.get_passages.return_value = passages
    await _next_update(hass, freezer)

    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE


async def test_unavailable_without_passages(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test the sensor is unavailable when there are no passages."""
    mock_client.get_passages.return_value = []

    await _setup(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert state.name == "Brugsepoort (Begijnhoflaan), Gent"
