"""Tests for the IRM KMI coordinator."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.irm_kmi import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import UnitOfVolumetricFlux
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.issue_registry import IssueSeverity

from . import setup_integration
from .const import RADAR_FORECAST


@pytest.mark.usefixtures("mock_get_forecasts_coord")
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
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test setup fails with a ConfigEntryError outside Belgium/Luxembourg."""
    mock_irm_kmi_api.get_city.return_value = "Outside the Benelux (Brussels)"

    await setup_integration(hass, mock_config_entry)

    assert mock_irm_kmi_api.refresh_forecasts_coord.await_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "out_of_be_lux"

    # The fixable repair must be registered even though setup failed
    issue = issue_registry.async_get_issue(
        DOMAIN, f"out_of_be_lux_{mock_config_entry.unique_id}"
    )
    assert issue is not None
    assert issue.domain == DOMAIN
    assert issue.issue_domain == DOMAIN
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.is_fixable is True
    assert issue.severity is IssueSeverity.ERROR
    assert issue.translation_key == "out_of_be_lux"
    assert issue.translation_placeholders == {"location": mock_config_entry.title}
    assert issue.data == {
        "config_entry_id": mock_config_entry.entry_id,
        "location": mock_config_entry.title,
    }
