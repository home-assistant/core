"""Tests for the Touchline sensor platform."""

from collections.abc import Generator
from dataclasses import replace
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytouchline_extended import TouchlineErrorCode
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.touchline.coordinator import UPDATE_INTERVAL
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import CONTROLLER_STATUS, ROOM_STATUS, make_state

ENTITY_ID = "sensor.roth_01_error"


@pytest.fixture(autouse=True)
def only_sensor_platform() -> Generator[None]:
    """Only set up the sensor platform."""
    with patch("homeassistant.components.touchline.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.usefixtures("init_integration")
async def test_sensor_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [
        pytest.param(TouchlineErrorCode.NO_ERROR, "no_error", id="no-error"),
        pytest.param(
            TouchlineErrorCode.HIGH_LIMIT_DEW_POINT,
            "high_limit_dew_point",
            id="dew-point",
        ),
        pytest.param(
            TouchlineErrorCode.HIGH_LIMIT_SUPPLY_WATER,
            "high_limit_supply_water",
            id="supply-water",
        ),
        pytest.param(
            TouchlineErrorCode.RF_COMMUNICATION_INTERRUPTED,
            "rf_communication_interrupted",
            id="rf-communication",
        ),
        # The library passes on a code it does not know as an int.
        pytest.param(9, STATE_UNKNOWN, id="unknown-code"),
        pytest.param(None, STATE_UNKNOWN, id="no-code"),
    ],
)
async def test_error_sensor(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_touchline_controller: MagicMock,
    error_code: TouchlineErrorCode | int | None,
    expected: str,
) -> None:
    """Test the error sensor follows the controller, even when no thermostat changes."""
    mock_touchline_controller.fetch_async.return_value = make_state(
        ROOM_STATUS, controller=replace(CONTROLLER_STATUS, error_code=error_code)
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected
