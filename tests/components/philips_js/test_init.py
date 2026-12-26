"""Test the Philips TV integration setup."""

import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from haphilipsjs import PhilipsTV
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.philips_js import async_setup_entry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_HOST,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import MOCK_ENTITY_ID, MOCK_REMOTE_ENTITY_ID, async_poll, set_reachable

UNREACHABLE_LOG = (
    "homeassistant.components.philips_js.coordinator",
    logging.INFO,
    "philips_js is unavailable: TV is off or unreachable",
)


async def test_reconfigure_loaded_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring a loaded entry reloads it once with the new host."""
    with patch(
        "homeassistant.components.philips_js.async_setup_entry",
        wraps=async_setup_entry,
    ) as mock_setup_entry:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        result = await mock_config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "2.2.2.2", CONF_API_VERSION: "1"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "2.2.2.2"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # Initial setup plus a single reload by the update listener
    assert mock_setup_entry.await_count == 2


@pytest.mark.parametrize("entity_id", [MOCK_ENTITY_ID, MOCK_REMOTE_ENTITY_ID])
async def test_unreachable(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    entity_id: str,
) -> None:
    """Test an unreachable TV is unavailable, and logged once until it is back."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    set_reachable(mock_tv, False)
    await async_poll(hass, freezer)
    await async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert caplog.record_tuples.count(UNREACHABLE_LOG) == 1

    set_reachable(mock_tv, True)
    await async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_setup_unreachable(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreachable TV is off until automations had a chance to attach."""
    set_reachable(mock_tv, False)
    hass.set_state(CoreState.starting)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await async_poll(hass, freezer)
    assert hass.states.get(MOCK_ENTITY_ID).state == STATE_OFF

    hass.set_state(CoreState.running)
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MOCK_ENTITY_ID).state == STATE_OFF
    assert UNREACHABLE_LOG not in caplog.record_tuples

    await async_poll(hass, freezer)
    assert hass.states.get(MOCK_ENTITY_ID).state == STATE_UNAVAILABLE
