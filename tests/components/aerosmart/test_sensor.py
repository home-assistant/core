"""Tests for the aerosmart sensor platform."""

from unittest.mock import patch

from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test all sensor entities."""
    with patch("homeassistant.components.aerosmart.PLATFORMS", [Platform.SENSOR]):
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("raw_date", "raw_time", "expected"),
    [
        (5_012_026, 0, "2026-01-04T23:00:00+00:00"),
        (31_022_026, 10509, STATE_UNKNOWN),
        (25_102_026, 23000, STATE_UNKNOWN),
    ],
    ids=["midnight", "invalid-date", "ambiguous-local-time"],
)
async def test_controller_clock(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_ventilation: MockModbusUnit,
    raw_date: int,
    raw_time: int,
    expected: str,
) -> None:
    """Interpret the controller's clock in Home Assistant's local time zone."""
    hass.config.time_zone = "Europe/Berlin"
    mock_modbus_unit_ventilation.holding[5210] = list(divmod(raw_date, 1 << 16))
    mock_modbus_unit_ventilation.holding[5212] = list(divmod(raw_time, 1 << 16))
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.aerosmart_controller_clock")
    assert state is not None
    assert state.state == expected
