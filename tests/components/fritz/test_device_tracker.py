"""Tests for the FRITZ!Box Tools device tracker platform."""

from copy import deepcopy
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from fritzconnection.lib.fritzhosts import FritzHosts
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.device_tracker import DEFAULT_CONSIDER_HOME
from homeassistant.components.fritz.const import DOMAIN, SCAN_INTERVAL
from homeassistant.const import STATE_HOME, STATE_NOT_HOME
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import MOCK_HOST_ATTRIBUTES_DATA, MOCK_USER_DATA

TRACKER_ENTITY_ID = "device_tracker.printer"
ATTR_LAST_TIME_REACHABLE = "last_time_reachable"


@pytest.mark.usefixtures(
    "fc_class_mock", "fs_class_mock", "entity_registry_enabled_by_default"
)
async def test_last_time_reachable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test the last time reachable is only exposed while the device is away."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (connected_state := hass.states.get(TRACKER_ENTITY_ID))
    assert connected_state.state == STATE_HOME
    assert ATTR_LAST_TIME_REACHABLE not in connected_state.attributes

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Scanning a connected device must not write a new state
    assert (state := hass.states.get(TRACKER_ENTITY_ID))
    assert state.last_updated == connected_state.last_updated
    last_time_reachable = dt_util.utcnow()

    attributes = deepcopy(MOCK_HOST_ATTRIBUTES_DATA)
    attributes[0]["Active"] = False
    fh_class_mock.get_hosts_attributes = MagicMock(return_value=attributes)

    freezer.tick(DEFAULT_CONSIDER_HOME)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(TRACKER_ENTITY_ID))
    assert state.state == STATE_NOT_HOME
    assert state.attributes[ATTR_LAST_TIME_REACHABLE] == last_time_reachable.isoformat(
        timespec="seconds"
    )

    fh_class_mock.get_hosts_attributes = MagicMock(
        return_value=MOCK_HOST_ATTRIBUTES_DATA
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(TRACKER_ENTITY_ID))
    assert state.state == STATE_HOME
    assert ATTR_LAST_TIME_REACHABLE not in state.attributes
