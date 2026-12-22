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


@pytest.mark.parametrize("ping", ["unloaded_ping", "loaded_ping"])
async def test_failed_ping(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_fast_com: MagicMock,
    ping: str,
) -> None:
    """Test a failed ping is unknown and does not affect the speed sensors."""
    mock_fast_com.return_value = MOCK_DATA | {ping: 0}
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(f"sensor.fast_com_{ping}").state == STATE_UNKNOWN
    assert hass.states.get("sensor.fast_com_download").state == "100.0"
    assert hass.states.get("sensor.fast_com_upload").state == "50.0"
