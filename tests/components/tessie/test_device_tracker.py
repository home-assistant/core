"""Test the Tessie device tracker platform."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.tessie.coordinator import TESSIE_SYNC_INTERVAL
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import TEST_VEHICLE_STATE_ONLINE, assert_entities, setup_platform


async def test_device_tracker(
    hass: HomeAssistant, snapshot: SnapshotAssertion, entity_registry: er.EntityRegistry
) -> None:
    """Tests that the device tracker entities are correct."""

    entry = await setup_platform(hass, [Platform.DEVICE_TRACKER])

    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


async def test_device_tracker_unchanged_poll_does_not_force_update(
    hass: HomeAssistant,
    mock_get_state: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that unchanged coordinator polls do not force state updates."""

    await setup_platform(hass, [Platform.DEVICE_TRACKER])

    initial_location = hass.states.get("device_tracker.test_location")
    initial_route = hass.states.get("device_tracker.test_route")
    assert initial_location is not None
    assert initial_route is not None

    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_get_state.assert_called_once()

    polled_location = hass.states.get("device_tracker.test_location")
    polled_route = hass.states.get("device_tracker.test_route")
    assert polled_location is not None
    assert polled_route is not None
    assert polled_location.last_updated == initial_location.last_updated
    assert polled_location.last_changed == initial_location.last_changed
    assert polled_route.last_updated == initial_route.last_updated
    assert polled_route.last_changed == initial_route.last_changed

    moved = deepcopy(TEST_VEHICLE_STATE_ONLINE)
    moved["drive_state"]["latitude"] = -30.5
    moved["drive_state"]["active_route_latitude"] = 30.5
    mock_get_state.return_value = moved

    freezer.tick(timedelta(seconds=TESSIE_SYNC_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    updated_location = hass.states.get("device_tracker.test_location")
    updated_route = hass.states.get("device_tracker.test_route")
    assert updated_location is not None
    assert updated_route is not None
    assert updated_location.attributes["latitude"] == -30.5
    assert updated_location.last_updated > initial_location.last_updated
    assert updated_route.attributes["latitude"] == 30.5
    assert updated_route.last_updated > initial_route.last_updated
