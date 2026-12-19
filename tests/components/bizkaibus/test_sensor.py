"""Tests for the Bizkaibus sensor platform."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from bizkaibus import BizkaibusConnectionError, BizkaibusParseError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bizkaibus.const import SCAN_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

SENSOR_A = "sensor.1234_central_station_a_route_a"


@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "timetable",
    [
        pytest.param(None, id="no-timetable"),
        pytest.param(SimpleNamespace(name=None, arrivals={}), id="no-arrivals"),
        pytest.param(
            SimpleNamespace(
                name=None,
                arrivals={
                    "A": SimpleNamespace(
                        line=SimpleNamespace(id="A", route="Route A"),
                        nearest_arrival=None,
                        next_arrival=None,
                    )
                },
            ),
            id="no-nearest-arrival",
        ),
    ],
)
async def test_sensor_without_arrival(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bizkaibus_api: MagicMock,
    timetable: SimpleNamespace | None,
) -> None:
    """Test a line without an upcoming arrival has an unknown state."""
    mock_bizkaibus_api.get_timetable.return_value = timetable
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(SENSOR_A)
    assert state
    assert state.state == STATE_UNKNOWN
    assert "next_arrival" not in state.attributes


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(BizkaibusConnectionError(), id="connection"),
        pytest.param(BizkaibusParseError(), id="parse"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_sensor_refresh_failure_and_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_bizkaibus_api: MagicMock,
    side_effect: Exception,
) -> None:
    """Test the sensor becomes unavailable on refresh errors and then recovers."""
    assert hass.states.get(SENSOR_A).state == "3"

    mock_bizkaibus_api.get_timetable.side_effect = side_effect
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SENSOR_A).state == STATE_UNAVAILABLE

    mock_bizkaibus_api.get_timetable.side_effect = None
    mock_bizkaibus_api.get_timetable.return_value = SimpleNamespace(
        name="Central Station",
        arrivals={
            "A": SimpleNamespace(
                line=SimpleNamespace(id="A", route="Route A"),
                nearest_arrival=SimpleNamespace(time=7),
                next_arrival=SimpleNamespace(time=22),
            )
        },
    )
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(SENSOR_A)
    assert state.state == "7"
    assert state.attributes["next_arrival"] == 22
