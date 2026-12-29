"""Test the Tessie sensor platform."""

from copy import deepcopy
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.tessie.coordinator import TESSIE_SYNC_INTERVAL
from homeassistant.components.tessie.helpers import charge_state_to_option
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import StateType

from .common import TEST_VEHICLE_STATE_ONLINE, assert_entities, setup_platform


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Charging", "charging"),
        ("charging", "charging"),
        (True, "charging"),
        (False, "stopped"),
        ("Unexpected", None),
    ],
)
def test_charge_state_to_option(value: StateType, expected: str | None) -> None:
    """Test charge state conversion for enum sensor values."""
    assert charge_state_to_option(value) == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Tests that the sensor entities are correct."""

    freezer.move_to("2024-01-01 00:00:00+00:00")

    entry = await setup_platform(hass, [Platform.SENSOR])

    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.parametrize(
    ("minutes_to_arrival", "expected_arrival"),
    [
        pytest.param(59.5, "2024-01-01T00:59:12+00:00", id="jitter_held"),
        pytest.param(60.0, "2024-01-01T01:00:10+00:00", id="change_shown"),
    ],
)
async def test_time_to_arrival_ignores_variance(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_get_state: AsyncMock,
    minutes_to_arrival: float,
    expected_arrival: str,
) -> None:
    """Test the time to arrival ignores small changes from polling jitter."""
    entity_id = "sensor.test_time_to_arrival"
    freezer.move_to("2024-01-01 00:00:00+00:00")
    await setup_platform(hass, [Platform.SENSOR])

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T00:59:12+00:00"

    vehicle_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    vehicle_state["drive_state"]["active_route_minutes_to_arrival"] = minutes_to_arrival
    mock_get_state.return_value = vehicle_state
    freezer.tick(TESSIE_SYNC_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_arrival


@pytest.mark.parametrize(
    ("minutes_to_full_charge", "expected_time"),
    [
        pytest.param(30, "2024-01-01T00:30:10+00:00", id="drift_held"),
        pytest.param(33, "2024-01-01T00:30:10+00:00", id="small_change_held"),
        pytest.param(34, "2024-01-01T00:34:20+00:00", id="change_shown"),
        pytest.param(0, STATE_UNKNOWN, id="charge_finished"),
    ],
)
async def test_time_to_full_charge_ignores_variance(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_get_state: AsyncMock,
    minutes_to_full_charge: int,
    expected_time: str,
) -> None:
    """Test the time to full charge ignores small changes between polls."""
    entity_id = "sensor.test_time_to_full_charge"
    freezer.move_to("2024-01-01 00:00:00+00:00")
    await setup_platform(hass, [Platform.SENSOR])

    # The setup data has no charge in progress, the first poll does.
    freezer.tick(TESSIE_SYNC_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2024-01-01T00:30:10+00:00"

    vehicle_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    vehicle_state["charge_state"]["minutes_to_full_charge"] = minutes_to_full_charge
    mock_get_state.return_value = vehicle_state
    freezer.tick(TESSIE_SYNC_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_time


async def test_time_to_full_charge_after_pause(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_get_state: AsyncMock,
) -> None:
    """Test the old time to full charge is not shown after a charging pause."""
    entity_id = "sensor.test_time_to_full_charge"
    freezer.move_to("2024-01-01 00:00:00+00:00")
    await setup_platform(hass, [Platform.SENSOR])

    for minutes_to_full_charge, expected_time in (
        (30, "2024-01-01T00:30:10+00:00"),
        (0, STATE_UNKNOWN),
        (31, "2024-01-01T00:31:30+00:00"),
    ):
        vehicle_state = deepcopy(TEST_VEHICLE_STATE_ONLINE)
        vehicle_state["charge_state"]["minutes_to_full_charge"] = minutes_to_full_charge
        mock_get_state.return_value = vehicle_state
        freezer.tick(TESSIE_SYNC_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_time
