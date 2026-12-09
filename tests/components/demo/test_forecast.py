"""The tests for the demo forecast platform."""

from collections.abc import Generator
from datetime import datetime
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.components.demo import DOMAIN
from homeassistant.components.forecast import async_get_forecast, async_has_forecast
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

SENSOR_ENTITY_ID = "sensor.outside_temperature"
PROVIDER_ENTITY_ID = "forecast.outside_temperature_forecast"


@pytest.fixture(autouse=True)
def forecast_only() -> Generator[None]:
    """Enable only the sensor and forecast platforms."""
    with (
        patch(
            "homeassistant.components.demo.COMPONENTS_WITH_CONFIG_ENTRY_DEMO_PLATFORM",
            [Platform.SENSOR, Platform.FORECAST],
        ),
        patch("homeassistant.components.demo.COMPONENTS_WITH_DEMO_PLATFORM", []),
    ):
        yield


@pytest.fixture(autouse=True)
async def setup_demo(hass: HomeAssistant) -> None:
    """Set up the demo integration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-07T10:30:00+00:00")
async def test_forecast(hass: HomeAssistant) -> None:
    """Test the forecast of the outside temperature sensor."""
    assert async_has_forecast(hass, SENSOR_ENTITY_ID)
    assert not async_has_forecast(hass, "sensor.outside_humidity")

    forecast = await async_get_forecast(hass, SENSOR_ENTITY_ID)

    assert forecast.entity_id == SENSOR_ENTITY_ID
    assert forecast.provider == PROVIDER_ENTITY_ID
    assert forecast.unit_of_measurement == "°C"
    assert len(forecast.points) == 48
    assert forecast.points[0].datetime == datetime(2026, 12, 7, 11, tzinfo=dt_util.UTC)
    # 03:00 in the time zone of the test instance, the coldest hour of the cycle
    assert forecast.points[0].value == 10.6
    assert forecast.points[-1].datetime == datetime(2026, 12, 9, 10, tzinfo=dt_util.UTC)
    assert forecast.points[-1].value is None
    assert hass.states.get(PROVIDER_ENTITY_ID).state == "2026-12-07T10:30:00+00:00"


@pytest.mark.freeze_time("2026-12-07T10:30:00+00:00")
async def test_forecast_is_created_again_on_the_hour(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the forecast is kept until the hour changes."""
    freezer.move_to("2026-12-07T10:59:00+00:00")
    forecast = await async_get_forecast(hass, SENSOR_ENTITY_ID)

    assert forecast.points[0].datetime == datetime(2026, 12, 7, 11, tzinfo=dt_util.UTC)
    assert hass.states.get(PROVIDER_ENTITY_ID).state == "2026-12-07T10:30:00+00:00"

    freezer.move_to("2026-12-07T11:05:00+00:00")
    forecast = await async_get_forecast(hass, SENSOR_ENTITY_ID)

    assert len(forecast.points) == 48
    assert forecast.points[0].datetime == datetime(2026, 12, 7, 12, tzinfo=dt_util.UTC)
    assert hass.states.get(PROVIDER_ENTITY_ID).state == "2026-12-07T11:05:00+00:00"
