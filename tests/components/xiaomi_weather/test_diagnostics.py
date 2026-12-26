"""Test Xiaomi Weather diagnostics."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from xiaomi_weather import WeatherAlert, XiaomiWeatherError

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
    # Alerts name the location, so they must not end up in the snapshot.
    client.get_weather.return_value = replace(
        client.get_weather.return_value,
        alerts=(
            WeatherAlert(
                alert_id="1",
                location_key="weathercn:101010100",
                pub_time=None,
                title="北京市大风蓝色预警",
                type="大风",
                level="蓝色",
                detail=None,
                defense=(),
            ),
        ),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state

    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == snapshot
