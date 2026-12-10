"""Regression tests for cloud devices alongside the optional local controls."""

from datetime import timedelta
from unittest.mock import AsyncMock

from mill import Heater
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("recorder_mock")
async def test_cloud_platforms(
    hass: HomeAssistant,
    mock_cloud_api: AsyncMock,
    mock_cloud_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Keep cloud climate, number, sensors and room service working."""
    mock_cloud_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_cloud_entry.entry_id)
    await hass.async_block_till_done()
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_cloud_entry.entry_id
    )
    assert sorted((entry.entity_id, entry.unique_id) for entry in entries) == snapshot
    assert hass.states.get("number.cloud_heater_power").state == "700"
    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {ATTR_ENTITY_ID: "number.cloud_heater_power", "value": 800},
        blocking=True,
    )
    mock_cloud_api.max_heating_power.assert_awaited_once_with("panel", 800)
    await hass.services.async_call(
        "mill",
        "set_room_temperature",
        {
            "room_name": "Living room",
            "sleep_temp": 17,
            "comfort_temp": 22,
            "away_temp": 10,
        },
        blocking=True,
    )
    mock_cloud_api.set_room_temperatures_by_name.assert_awaited_once_with(
        "Living room", 17, 22, 10
    )
    heater: Heater = mock_cloud_api.devices["panel"]
    heater.available = False
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert hass.states.get("number.cloud_heater_power").state == STATE_UNAVAILABLE
    assert hass.states.get("climate.cloud_heater").state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload(mock_cloud_entry.entry_id)


async def test_local_weekly_program(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
) -> None:
    """Retain weekly-program climate control and status with optional platforms."""
    mock_local_api.fetch_heater_and_sensor_data.return_value = {
        **mock_local_api.fetch_heater_and_sensor_data.return_value,
        "operation_mode": "Weekly program",
        "current_power": 300,
    }
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        "set_hvac_mode",
        {
            ATTR_ENTITY_ID: "climate.mill_heatergen3panel",
            ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_local_api.set_operation_mode_weekly_program.assert_awaited_once()
    assert hass.states.get("climate.mill_heatergen3panel").state == HVACMode.AUTO
