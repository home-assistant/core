"""Tests for Xiaomi Weather air quality observations."""

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from xiaomi_weather import parse_weather

from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


async def test_air_quality_sensors(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    payload: dict[str, Any],
) -> None:
    """Expose the monitoring network's AQI and pollutant concentrations."""
    payload["aqi"] = {
        "src": "中国环境监测总站",
        "aqi": "19",
        "pm25": "10",
        "pm10": "13",
        "co": "0.55",
        "no2": "21",
        "o3": "56",
        "so2": "3",
    }
    client.get_weather.return_value = parse_weather(payload)
    entry.add_to_hass(hass)
    with patch("homeassistant.components.xiaomi_weather.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    client.get_weather.assert_awaited_once()


async def test_missing_air_quality_and_recovery(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    payload: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A location shares one poll and keeps weather available through AQI gaps."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    aqi = "sensor.beijing_air_quality_index"
    pm25 = "sensor.beijing_pm2_5"
    assert hass.states.is_state(aqi, "13.0")
    assert hass.states.is_state(pm25, STATE_UNAVAILABLE)

    payload.pop("aqi")
    client.get_weather.return_value = parse_weather(payload)
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(aqi, STATE_UNAVAILABLE)
    assert hass.states.is_state("weather.beijing", "partlycloudy")

    payload["aqi"] = {"src": "中国环境监测总站", "aqi": 10, "pm25": 0}
    client.get_weather.return_value = parse_weather(payload)
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(aqi, "10.0")
    assert hass.states.is_state(pm25, "0.0")
    assert client.get_weather.await_count == 3
