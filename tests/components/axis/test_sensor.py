"""Axis sensor platform tests."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import ConfigEntryFactoryType, RtspEventMock

AIR_QUALITY_METADATA = {
    "topic": "tnsaxis:AirQualityMonitor/Metadata",
    "source_name": "sensor_name",
    "source_idx": "D6310",
    "data_type": "Temperature",
    "data_value": "21.084999",
}

AIR_QUALITY_VALUES = {
    "AQI": "8",
    "CO2": "501",
    "HeatIndex": "20",
    "Humidex": "20",
    "Humidity": "30.879999",
    "NOx": "1.000000",
    "PM1.0": "0.300000",
    "PM2.5": "0.800000",
    "PM4.0": "1.100000",
    "PM10.0": "1.300000",
    "VOC": "124.000000",
}


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the sensor platform."""
    with patch("homeassistant.components.axis.PLATFORMS", [Platform.SENSOR]):
        yield


async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry_factory: ConfigEntryFactoryType,
    mock_rtsp_event: RtspEventMock,
) -> None:
    """Test that air quality values are loaded as sensors."""
    config_entry = await config_entry_factory()
    mock_rtsp_event(**AIR_QUALITY_METADATA, extra_data=AIR_QUALITY_VALUES)
    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_only_reported_values_create_sensors(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    mock_rtsp_event: RtspEventMock,
) -> None:
    """Test that only values reported by the device create sensors."""
    await config_entry_factory()
    mock_rtsp_event(**AIR_QUALITY_METADATA)
    await hass.async_block_till_done()
    assert hass.states.async_entity_ids("sensor") == ["sensor.home_temperature"]


async def test_sensor_update(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    mock_rtsp_event: RtspEventMock,
) -> None:
    """Test that sensors only update when the value changes."""
    await config_entry_factory()
    mock_rtsp_event(**AIR_QUALITY_METADATA)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.home_temperature")
    assert state.state == "21.08"
    last_reported = state.last_reported

    mock_rtsp_event(
        **AIR_QUALITY_METADATA | {"operation": "Changed", "data_value": "21.084998"}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.home_temperature").last_reported == last_reported

    mock_rtsp_event(
        **AIR_QUALITY_METADATA | {"operation": "Changed", "data_value": "22.5"}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.home_temperature").state == "22.5"


@pytest.mark.parametrize("data_value", ["", "NaN", "INF", "-inf"])
async def test_sensor_invalid_value(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    mock_rtsp_event: RtspEventMock,
    data_value: str,
) -> None:
    """Test that a value that is not a finite number gives an unknown state."""
    await config_entry_factory()
    mock_rtsp_event(**AIR_QUALITY_METADATA)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.home_temperature").state == "21.08"

    mock_rtsp_event(
        **AIR_QUALITY_METADATA | {"operation": "Changed", "data_value": data_value}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.home_temperature").state == STATE_UNKNOWN
