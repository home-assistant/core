"""Test the Philips TV integration setup."""

import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from haphilipsjs import GeneralFailure, PhilipsTV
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
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import MOCK_ENTITY_ID, MOCK_REMOTE_ENTITY_ID, async_poll, set_reachable

UNREACHABLE_LOG = (
    "homeassistant.components.philips_js.coordinator",
    logging.INFO,
    "philips_js is unavailable: TV is off or unreachable",
)
RECOVERED_LOG = (
    "homeassistant.components.philips_js.coordinator",
    logging.INFO,
    "Fetching philips_js data recovered",
)


def coordinator_logs(caplog: pytest.LogCaptureFixture) -> list[tuple[str, int, str]]:
    """Return what the coordinator logged, ignoring debug messages."""
    return [
        record
        for record in caplog.record_tuples
        if record[0] == "homeassistant.components.philips_js.coordinator"
        and record[1] > logging.DEBUG
    ]


def assert_states(hass: HomeAssistant, expected_state: str) -> None:
    """Assert the state of the entities that can turn on the TV."""
    assert hass.states.get(MOCK_ENTITY_ID).state == expected_state
    assert hass.states.get(MOCK_REMOTE_ENTITY_ID).state == expected_state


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


async def test_unreachable(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreachable TV is off, and logged once until it is back."""
    mock_tv.json_feature_supported.return_value = False
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert_states(hass, STATE_ON)

    set_reachable(mock_tv, False)
    await async_poll(hass, freezer)
    assert_states(hass, STATE_OFF)
    await async_poll(hass, freezer)
    assert_states(hass, STATE_OFF)
    assert coordinator_logs(caplog) == [UNREACHABLE_LOG]

    set_reachable(mock_tv, True)
    await async_poll(hass, freezer)
    assert_states(hass, STATE_ON)
    await async_poll(hass, freezer)
    assert coordinator_logs(caplog) == [UNREACHABLE_LOG, RECOVERED_LOG]


async def test_setup_unreachable(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test entities are set up while the TV is unreachable."""
    mock_tv.json_feature_supported.return_value = False
    set_reachable(mock_tv, False)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert_states(hass, STATE_OFF)
    assert coordinator_logs(caplog) == [UNREACHABLE_LOG]

    set_reachable(mock_tv, True)
    await async_poll(hass, freezer)
    assert_states(hass, STATE_ON)


async def test_unreachable_between_other_failures(
    hass: HomeAssistant,
    mock_tv: PhilipsTV,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only an unreachable TV is off, other failures are unavailable."""
    mock_tv.json_feature_supported.return_value = False
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_tv.update.side_effect = GeneralFailure
    await async_poll(hass, freezer)
    assert_states(hass, STATE_UNAVAILABLE)

    mock_tv.update.side_effect = None
    set_reachable(mock_tv, False)
    await async_poll(hass, freezer)
    assert_states(hass, STATE_OFF)

    mock_tv.update.side_effect = GeneralFailure
    await async_poll(hass, freezer)
    assert_states(hass, STATE_UNAVAILABLE)
