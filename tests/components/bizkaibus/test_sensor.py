"""Tests for the Bizkaibus sensor platform."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from bizkaibus import (
    BizkaibusConnectionError,
    BizkaibusLanguages,
    BizkaibusParseError,
    BizkaibusStopNotFoundError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client
from homeassistant.setup import async_setup_component

ENTITY_ID = "sensor.next_bus"
CONFIG = {
    SENSOR_DOMAIN: {
        "platform": "bizkaibus",
        "stopid": "0105",
        "route": "A3411",
    }
}


async def setup_platform(hass: HomeAssistant) -> None:
    """Set up the Bizkaibus sensor platform."""
    assert await async_setup_component(hass, SENSOR_DOMAIN, CONFIG)
    await hass.async_block_till_done()


async def test_sensor(
    hass: HomeAssistant,
    mock_bizkaibus_api_class: MagicMock,
    mock_bizkaibus_api: AsyncMock,
) -> None:
    """Test the sensor reports the minutes until the next bus."""
    await setup_platform(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfTime.MINUTES
    )

    mock_bizkaibus_api_class.create.assert_awaited_once_with(
        BizkaibusLanguages.ES,
        "0105",
        session=aiohttp_client.async_get_clientsession(hass),
    )
    mock_bizkaibus_api.get_next_arrivals.assert_awaited_with("A3411")


@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_custom_name(hass: HomeAssistant) -> None:
    """Test the sensor uses the configured name."""
    assert await async_setup_component(
        hass,
        SENSOR_DOMAIN,
        {SENSOR_DOMAIN: {**CONFIG[SENSOR_DOMAIN], "name": "Bus to Bilbao"}},
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.bus_to_bilbao") is not None


async def test_no_arrival(hass: HomeAssistant, mock_bizkaibus_api: AsyncMock) -> None:
    """Test the sensor is unknown when the route has no upcoming arrival."""
    mock_bizkaibus_api.get_next_arrivals.return_value = None

    await setup_platform(hass)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_stop_not_found(
    hass: HomeAssistant,
    mock_bizkaibus_api_class: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no sensor is created when the stop does not exist."""
    mock_bizkaibus_api_class.create.side_effect = BizkaibusStopNotFoundError("0105")

    await setup_platform(hass)

    assert hass.states.get(ENTITY_ID) is None
    assert "Bizkaibus stop 0105 does not exist" in caplog.text


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(BizkaibusConnectionError, id="connection_error"),
        pytest.param(BizkaibusParseError, id="parse_error"),
    ],
)
async def test_setup_not_ready(
    hass: HomeAssistant,
    mock_bizkaibus_api_class: MagicMock,
    freezer: FrozenDateTimeFactory,
    exception: type[Exception],
) -> None:
    """Test the platform setup is retried when the API cannot be reached."""
    mock_bizkaibus_api_class.create.side_effect = exception

    await setup_platform(hass)

    assert hass.states.get(ENTITY_ID) is None

    mock_bizkaibus_api_class.create.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "5"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(BizkaibusConnectionError, id="connection_error"),
        pytest.param(BizkaibusParseError, id="parse_error"),
    ],
)
async def test_update_error(
    hass: HomeAssistant,
    mock_bizkaibus_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    exception: type[Exception],
) -> None:
    """Test the sensor becomes unavailable on update errors and recovers."""
    await setup_platform(hass)

    mock_bizkaibus_api.get_next_arrivals.side_effect = exception
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_bizkaibus_api.get_next_arrivals.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "5"
