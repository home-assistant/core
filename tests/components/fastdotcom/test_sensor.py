"""Test the Fast.com sensors."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import MOCK_DATA


@pytest.mark.usefixtures("mock_fast_com")
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all sensors, including the download unique ID that must not change."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("measurement", "entity_id"),
    [
        ("upload_speed", "sensor.fast_com_upload"),
        ("unloaded_ping", "sensor.fast_com_unloaded_ping"),
        ("loaded_ping", "sensor.fast_com_loaded_ping"),
    ],
)
async def test_failed_measurement(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_fast_com: MagicMock,
    measurement: str,
    entity_id: str,
) -> None:
    """Test a failed measurement is unknown and does not affect the download."""
    mock_fast_com.return_value = MOCK_DATA | {measurement: 0}
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNKNOWN
    assert hass.states.get("sensor.fast_com_download").state == "100.0"
