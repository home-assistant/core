"""Test the flume sensor."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from requests_mock.mocker import Mocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


@pytest.fixture(autouse=True)
def platforms_fixture():
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.flume.PLATFORMS", [Platform.SENSOR]):
        yield


@pytest.mark.freeze_time("2026-12-17 17:00:00")
@pytest.mark.usefixtures("access_token", "device_list")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    requests_mock: Mocker,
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

    usage = requests_mock.post(
        "https://api.flumewater.com/users/test-user-id/devices/1234/query",
        json={
            "data": [{key: [{"value": value}] for key, value in flume_values.items()}]
        },
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    queries = {
        query["request_id"]: query for query in usage.last_request.json()["queries"]
    }
    assert queries.keys() == flume_values.keys()
    assert queries["current_interval"]["since_datetime"] == "2026-12-17 11:59:00"
    assert queries["current_interval"]["until_datetime"] == "2026-12-17 12:00:00"
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)
