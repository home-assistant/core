"""The tests for Electric Kiwi sensors."""

from datetime import datetime
from unittest.mock import AsyncMock, patch
import zoneinfo

from electrickiwi_api.model import AccountSummary
from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_value_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.electric_kiwi.const import DOMAIN
from homeassistant.components.electric_kiwi.sensor import _check_and_move_time
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_registry import EntityRegistry
from homeassistant.util import dt as dt_util

from . import init_integration

DEFAULT_TIME_ZONE = dt_util.get_default_time_zone()
TEST_TZ_NAME = "Pacific/Auckland"
TEST_TIMEZONE = zoneinfo.ZoneInfo(TEST_TZ_NAME)


@pytest.fixture(autouse=True)
def restore_timezone():
    """Restore default timezone."""
    yield

    dt_util.set_default_time_zone(DEFAULT_TIME_ZONE)


@pytest.mark.freeze_time("2025-01-10 12:00:00+00:00")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    electrickiwi_api: AsyncMock,
    ek_auth: AsyncMock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test sensors for the Electric Kiwi integration."""
    with patch("homeassistant.components.electric_kiwi.PLATFORMS", [Platform.SENSOR]):
        await init_integration(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_hop_percentage_without_power_connections(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    electrickiwi_api: AsyncMock,
    ek_auth: AsyncMock,
) -> None:
    """Test the hour of power savings sensor when the account has no connections.

    An account that migrated to another provider keeps returning account data,
    but without any power connections, so the sensor falls back to 0.
    """
    electrickiwi_api.get_account_summary.return_value = AccountSummary.from_dict(
        load_json_value_fixture("account_summary_no_connections.json", DOMAIN)
    )

    await init_integration(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("sensor.hour_of_power_savings")
    assert state
    assert state.state == "0.0"


async def test_check_and_move_time(electrickiwi_api: AsyncMock) -> None:
    """Test correct time is returned depending on time of day."""
    hop = await electrickiwi_api.get_hop()

    test_time = datetime(2023, 6, 21, 18, 0, 0, tzinfo=TEST_TIMEZONE)
    dt_util.set_default_time_zone(TEST_TIMEZONE)

    with freeze_time(test_time):
        value = _check_and_move_time(hop, "4:00 PM")
        assert str(value) == "2023-06-22 16:00:00+12:00"

    test_time = test_time.replace(hour=10)

    with freeze_time(test_time):
        value = _check_and_move_time(hop, "4:00 PM")
        assert str(value) == "2023-06-21 16:00:00+12:00"
