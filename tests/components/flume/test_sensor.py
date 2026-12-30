"""Test the flume sensor."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from pyflumeng import UsageSummary
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


@pytest.fixture(autouse=True)
def platforms_fixture():
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.flume.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.freeze_time("2026-12-17 17:00:00")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test sensors."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    flume_values = {
        "current_interval": 1.23,
        "month_to_date": 100.1,
        "week_to_date": 50.5,
        "today": 10.2,
        "last_60_min": 5.5,
        "last_24_hrs": 20.4,
        "last_30_days": 150.8,
    }

    mock_client.get_usage_summary.return_value = UsageSummary(flume_values)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.get_usage_summary.assert_awaited_once_with(
        "1234", "America/New_York", scan_interval=timedelta(minutes=1)
    )
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_usage_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """A failed first query leaves usage unavailable without losing the entry."""
    mock_client.get_usage_summary.side_effect = TimeoutError
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.is_state(
        "sensor.flume_sensor_sensor_location_current", STATE_UNAVAILABLE
    )
