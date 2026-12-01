"""Tests for the aerosmart sensor platform."""

from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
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


@pytest.mark.freeze_time("2026-01-05T12:00:00+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_heat_pump_status_end(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_heat_pump: MockModbusUnit,
) -> None:
    """Keep the deadline anchored to the poll that reported the countdown."""
    mock_modbus_unit_heat_pump.holding[1314] = [0, 7]  # Minimum runtime
    mock_modbus_unit_heat_pump.holding[1316] = [0, 150]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "sensor.aerosmart_heat_pump_status_end"
    expected_end = "2026-01-05T12:02:30+00:00"
    assert hass.states.get(entity_id).state == expected_end

    readings = mock_config_entry.runtime_data.readings
    freezer.tick(30)
    readings.async_update_listeners()
    assert hass.states.get(entity_id).state == expected_end

    mock_modbus_unit_heat_pump.holding[1316] = [0, 90]
    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == expected_end

    mock_modbus_unit_heat_pump.holding[1316] = [0, 0]
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN
