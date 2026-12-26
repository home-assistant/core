"""Tests for Xiaomi Weather air quality observations."""

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from xiaomi_weather import parse_weather

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

AQI_ENTITY_ID = "sensor.beijing_air_quality_index"
PM25_ENTITY_ID = "sensor.beijing_pm2_5"


@pytest.fixture
def air_quality() -> dict[str, str]:
    """Return a complete set of readings from the monitoring network."""
    return {
        "src": "中国环境监测总站",
        "aqi": "19",
        "pm25": "10",
        "pm10": "13",
        "co": "0.55",
        "no2": "21",
        "o3": "56",
        "so2": "3",
    }


async def test_air_quality_sensors(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    payload: dict[str, Any],
    air_quality: dict[str, str],
) -> None:
    """Expose the monitoring network's AQI and pollutant concentrations."""
    payload["aqi"] = air_quality
    client.get_weather.return_value = parse_weather(payload)
    entry.add_to_hass(hass)
    with patch("homeassistant.components.xiaomi_weather.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
    client.get_weather.assert_awaited_once()


@pytest.mark.parametrize(
    ("field", "entity_id"),
    [
        pytest.param("aqi", AQI_ENTITY_ID, id="aqi"),
        pytest.param("pm25", PM25_ENTITY_ID, id="pm25"),
        pytest.param("pm10", "sensor.beijing_pm10", id="pm10"),
        pytest.param("co", "sensor.beijing_carbon_monoxide", id="co"),
        pytest.param("no2", "sensor.beijing_nitrogen_dioxide", id="no2"),
        pytest.param("o3", "sensor.beijing_ozone", id="o3"),
        pytest.param("so2", "sensor.beijing_sulphur_dioxide", id="so2"),
    ],
)
async def test_missing_measurement(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    payload: dict[str, Any],
    air_quality: dict[str, str],
    freezer: FrozenDateTimeFactory,
    field: str,
    entity_id: str,
) -> None:
    """A missing reading leaves only its sensor in the unknown state."""
    payload["aqi"] = air_quality
    client.get_weather.return_value = parse_weather(payload)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    initial = {s.entity_id: s.state for s in hass.states.async_all(Platform.SENSOR)}
    assert len(initial) == 7
    assert not {STATE_UNAVAILABLE, STATE_UNKNOWN}.intersection(initial.values())

    del air_quality[field]
    client.get_weather.return_value = parse_weather(payload)
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert {s.entity_id: s.state for s in hass.states.async_all(Platform.SENSOR)} == {
        **initial,
        entity_id: STATE_UNKNOWN,
    }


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
    assert hass.states.is_state(AQI_ENTITY_ID, "13.0")
    assert hass.states.get(PM25_ENTITY_ID) is None

    payload.pop("aqi")
    client.get_weather.return_value = parse_weather(payload)
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(AQI_ENTITY_ID, STATE_UNKNOWN)
    assert hass.states.is_state("weather.beijing", "partlycloudy")

    payload["aqi"] = {"src": "中国环境监测总站", "aqi": 10, "pm25": 0}
    client.get_weather.return_value = parse_weather(payload)
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(AQI_ENTITY_ID, "10.0")
    assert hass.states.get(PM25_ENTITY_ID) is None
    assert client.get_weather.await_count == 3

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert {s.entity_id: s.state for s in hass.states.async_all(Platform.SENSOR)} == {
        AQI_ENTITY_ID: "10.0",
        PM25_ENTITY_ID: "0.0",
    }


async def test_no_air_quality_at_setup(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    payload: dict[str, Any],
) -> None:
    """Skip air quality sensors when the location has no readings."""
    payload.pop("aqi")
    client.get_weather.return_value = parse_weather(payload)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.states.async_all(Platform.SENSOR)
