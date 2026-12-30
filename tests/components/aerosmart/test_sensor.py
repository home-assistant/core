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

ACTIVE_FAN_LEVEL = "sensor.aerosmart_active_fan_level"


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

    # Keep the original timestamp when the next estimate only drifts by one second.
    mock_modbus_unit_heat_pump.holding[1316] = [0, 91]
    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == expected_end

    mock_modbus_unit_heat_pump.holding[1316] = [0, 0]
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    mock_modbus_unit_heat_pump.holding[1316] = [0, 3600]
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2026-01-05T13:03:00+00:00"

    mock_modbus_unit_heat_pump.holding[1316] = [0, 3601]
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.freeze_time("2026-01-05T12:00:00+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_heat_pump_status_end_resets_variance(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_heat_pump: MockModbusUnit,
) -> None:
    """Reset timestamp filtering for status changes and expired deadlines."""
    mock_modbus_unit_heat_pump.holding[1314] = [0, 7]  # Minimum runtime
    mock_modbus_unit_heat_pump.holding[1316] = [0, 150]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "sensor.aerosmart_heat_pump_status_end"
    assert hass.states.get(entity_id).state == "2026-01-05T12:02:30+00:00"

    mock_modbus_unit_heat_pump.holding[1314] = [0, 8]  # On
    mock_modbus_unit_heat_pump.holding[1316] = [0, 91]
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2026-01-05T12:02:31+00:00"

    mock_modbus_unit_heat_pump.holding[1316] = [0, 20]
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2026-01-05T12:02:31+00:00"

    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2026-01-05T12:03:20+00:00"


async def test_active_fan_level(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reported active fan level."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ACTIVE_FAN_LEVEL)
    assert state is not None
    assert state.state == "2"

    metadata = mock_config_entry.runtime_data.device.ventilation.require_metadata_for(
        "aktive_luefterstufe"
    )
    assert metadata.value_kind == "number"
    assert metadata.writable is False
