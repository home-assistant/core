"""Tests for the Met Éireann diagnostics."""

from datetime import datetime
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.met_eireann.const import DOMAIN
from homeassistant.const import (
    CONF_ELEVATION,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


@pytest.mark.parametrize(
    "fetch_error",
    [
        pytest.param(None, id="update_succeeded"),
        pytest.param(Exception("API down"), id="update_failed"),
    ],
)
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_weather: MagicMock,
    snapshot: SnapshotAssertion,
    fetch_error: Exception | None,
) -> None:
    """Test diagnostics of a loaded entry."""
    mock_weather.fetching_data.side_effect = fetch_error
    mock_weather.get_forecast.return_value = [
        {
            "condition": "Cloud",
            "datetime": datetime(2026, 12, 16, 12, 0, tzinfo=dt_util.UTC),
            "temperature": 8,
            "templow": 4,
            "precipitation": 0.5,
            "wind_speed": 20,
            "wind_bearing": 180,
        }
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "Home",
            CONF_LOCATION: {CONF_LATITUDE: 53.35, CONF_LONGITUDE: -6.26},
            CONF_ELEVATION: 20,
        },
        version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == snapshot
