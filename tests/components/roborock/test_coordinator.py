"""Test the Roborock coordinator."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to set platforms used in the test."""
    return [Platform.VACUUM]


async def _setup(hass: HomeAssistant, entry: MockConfigEntry):
    """Set up the entry and return the first V1 coordinator and its API."""
    if entry.state is not ConfigEntryState.LOADED:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.v1[0]
    api = coordinator.properties_api
    api.maps.set_current_map.reset_mock()
    return coordinator, api


async def _poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, coordinator
) -> None:
    """Advance time so the coordinator polls once."""
    freezer.tick(coordinator.update_interval + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("map_present", "in_cleaning", "in_returning", "expected_reloads"),
    [
        (0, False, False, 1),
        (0, True, False, 0),
        (0, False, True, 0),
        (1, False, False, 0),
    ],
)
async def test_reload_selected_map_when_missing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_roborock_entry: MockConfigEntry,
    map_present: int,
    in_cleaning: bool,
    in_returning: bool,
    expected_reloads: int,
) -> None:
    """Test the selected map is reloaded once if the device has no map loaded."""
    coordinator, api = await _setup(hass, mock_roborock_entry)
    original_refresh = api.status.refresh.side_effect

    async def refresh_with_state() -> None:
        await original_refresh()
        api.status.map_present = map_present
        api.status.in_cleaning = in_cleaning
        api.status.in_returning = in_returning

    api.status.refresh.side_effect = refresh_with_state

    with patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0):
        await _poll(hass, freezer, coordinator)
        await _poll(hass, freezer, coordinator)

    assert api.maps.set_current_map.await_count == expected_reloads
    if expected_reloads:
        api.maps.set_current_map.assert_awaited_with(api.maps.current_map)


async def test_reload_latch_resets_when_map_appears_during_cleaning(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_roborock_entry: MockConfigEntry,
) -> None:
    """Test a map seen mid-clean re-arms reload for the next no-map episode."""
    coordinator, api = await _setup(hass, mock_roborock_entry)
    original_refresh = api.status.refresh.side_effect
    state = {"map_present": 0, "in_cleaning": False}

    async def refresh_with_state() -> None:
        await original_refresh()
        api.status.map_present = state["map_present"]
        api.status.in_cleaning = state["in_cleaning"]
        api.status.in_returning = False

    api.status.refresh.side_effect = refresh_with_state

    with patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0):
        await _poll(hass, freezer, coordinator)
        state.update(map_present=1, in_cleaning=True)
        await _poll(hass, freezer, coordinator)
        state.update(map_present=0, in_cleaning=False)
        await _poll(hass, freezer, coordinator)

    assert api.maps.set_current_map.await_count == 2
