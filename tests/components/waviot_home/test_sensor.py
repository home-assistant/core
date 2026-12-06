"""Test the WAVIoT HOME sensors."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from aiowaviot_home import WaviotApiError, WaviotSessionExpiredError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.waviot_home.const import UPDATE_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("mock_account")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test all sensors against the snapshot."""
    with patch("homeassistant.components.waviot_home.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_offline_device_is_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_account: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device missing from a poll becomes unavailable."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("sensor.electricity_meter_1001_energy").state == "1234.5"

    statuses = dict(mock_account.async_get_statuses.return_value)
    del statuses["1001"]
    mock_account.async_get_statuses.return_value = statuses
    freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.electricity_meter_1001_energy").state
        == STATE_UNAVAILABLE
    )
    assert hass.states.get("sensor.charger_1003_power").state == "7.2"


async def test_update_failure_makes_entities_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_account: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed poll makes all entities unavailable."""
    await setup_integration(hass, mock_config_entry)

    mock_account.async_get_statuses.side_effect = WaviotApiError(500, "boom")
    freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.electricity_meter_1001_energy").state
        == STATE_UNAVAILABLE
    )


async def test_rejected_session_makes_entities_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_account: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a rejected session after setup makes all entities unavailable."""
    await setup_integration(hass, mock_config_entry)

    mock_account.async_get_statuses.side_effect = WaviotSessionExpiredError
    freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.electricity_meter_1001_energy").state == (
        STATE_UNAVAILABLE
    )
