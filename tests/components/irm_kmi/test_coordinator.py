"""Tests for the IRM KMI coordinator."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import UnitOfVolumetricFlux
from homeassistant.core import HomeAssistant

from . import setup_integration
from .const import RADAR_FORECAST


@pytest.mark.usefixtures("mock_get_forecasts_coord")
@pytest.mark.parametrize(
    "forecast_fixture", ["forecast.json", "forecast_nl_with_rain_on_radar.json"]
)
async def test_radar_forecast_in_millimeters_per_hour(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every radar rate the provider reports is converted to mm/h."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.runtime_data.weather.data.radar_forecast == snapshot


@pytest.mark.usefixtures("mock_irm_kmi_api")
async def test_radar_forecast_bounds_in_millimeters_per_hour(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the rain bounds of a radar frame are converted along with its rate."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.runtime_data.weather.data.radar_forecast[2] == {
        **RADAR_FORECAST[2],
        "native_precipitation": 2.4,
        "rain_forecast_max": 3.6,
        "rain_forecast_min": 1.2,
        "unit": UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR,
    }


async def test_config_entry_out_of_be_lux(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_irm_kmi_api: MagicMock,
) -> None:
    """Test setup fails with a ConfigEntryError outside Belgium/Luxembourg."""
    mock_irm_kmi_api.get_city.return_value = "Outside the Benelux (Brussels)"

    await setup_integration(hass, mock_config_entry)

    assert mock_irm_kmi_api.refresh_forecasts_coord.await_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "out_of_be_lux"
