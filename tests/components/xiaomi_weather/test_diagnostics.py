"""Test Xiaomi Weather diagnostics."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from xiaomi_weather import XiaomiWeatherError

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


@pytest.mark.parametrize(
    ("failure", "state"),
    [
        pytest.param(None, ConfigEntryState.LOADED, id="loaded"),
        pytest.param(
            XiaomiWeatherError, ConfigEntryState.SETUP_RETRY, id="setup_retry"
        ),
    ],
)
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    client: MagicMock,
    entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    failure: type[XiaomiWeatherError] | None,
    state: ConfigEntryState,
) -> None:
    """Test diagnostics with and without weather data."""
    client.get_weather.side_effect = failure
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state

    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == snapshot
