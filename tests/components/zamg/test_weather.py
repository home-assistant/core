"""Test the Zamg weather entity."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion
from zamg.exceptions import ZamgApiError

from homeassistant.components.weather import (
    DOMAIN as WEATHER_DOMAIN,
    WeatherEntityStateAttribute,
    WeatherService,
)
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import TEST_STATION_ID, TEST_STATION_LOCATION

pytestmark = pytest.mark.freeze_time("2026-12-15T13:30:00+00:00")

STATION_DATA = {
    TEST_STATION_ID: {
        "TLAM": {"data": 4.2},
        "P": {"data": 980.1},
        "RFAM": {"data": 75},
        "FFAM": {"data": 3.0},
        "DD": {"data": 220},
    }
}


async def _setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    zamg: MagicMock,
) -> str:
    """Set up the integration and return the weather entity id."""
    zamg.update.return_value = STATION_DATA
    zamg.last_update = None
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        WEATHER_DOMAIN, "zamg", TEST_STATION_ID
    )
    assert entity_id is not None
    return entity_id


async def test_weather_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    mock_nwp_client: MagicMock,
) -> None:
    """Test the condition comes from the forecast and the values from the station."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )

    mock_nwp_client.get_forecast.assert_called_once_with(
        latitude=TEST_STATION_LOCATION[0], longitude=TEST_STATION_LOCATION[1]
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "partlycloudy"
    assert state.attributes[WeatherEntityStateAttribute.CLOUD_COVERAGE] == 55.0
    assert state.attributes[WeatherEntityStateAttribute.TEMPERATURE] == 4.2
    assert state.attributes[WeatherEntityStateAttribute.PRESSURE] == 980.1
    assert state.attributes[WeatherEntityStateAttribute.HUMIDITY] == 75
    assert state.attributes[WeatherEntityStateAttribute.WIND_SPEED] == 10.8
    assert state.attributes[WeatherEntityStateAttribute.WIND_BEARING] == 220


async def test_forecast_service(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the hourly forecast starts with the hour in progress."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )

    response = await hass.services.async_call(
        WEATHER_DOMAIN,
        WeatherService.GET_FORECASTS,
        {"entity_id": entity_id, "type": "hourly"},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


async def test_condition_follows_the_hour(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
) -> None:
    """Test the condition moves to the next record when the hour changes."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )
    assert hass.states.get(entity_id).state == "partlycloudy"

    # The next station update writes the state with the record of 14:00.
    freezer.tick(timedelta(minutes=40))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "rainy"
    assert state.attributes[WeatherEntityStateAttribute.CLOUD_COVERAGE] == 90.0


@pytest.mark.freeze_time("2026-12-15T17:30:00+00:00")
async def test_clear_night(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
) -> None:
    """Test clear skies are a clear night when the forecast has no radiation."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )

    assert hass.states.get(entity_id).state == "clear-night"


async def test_forecast_failure_keeps_station_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    mock_nwp_client: MagicMock,
) -> None:
    """Test a failing forecast leaves the station data and recovers later."""
    mock_nwp_client.get_forecast.side_effect = ZamgApiError("Got status 503")
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
    assert state.attributes[WeatherEntityStateAttribute.TEMPERATURE] == 4.2
    assert WeatherEntityStateAttribute.CLOUD_COVERAGE not in state.attributes

    mock_nwp_client.get_forecast.side_effect = None
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "rainy"


async def test_forecast_subscription(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    mock_nwp_client: MagicMock,
) -> None:
    """Test subscribers get the hourly forecast and its updates."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "weather/subscribe_forecast",
            "forecast_type": "hourly",
            "entity_id": entity_id,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    subscription_id = msg["id"]

    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    forecast = msg["event"]["forecast"]
    assert [entry["datetime"] for entry in forecast] == [
        "2026-12-15T13:00:00+00:00",
        "2026-12-15T14:00:00+00:00",
        "2026-12-15T15:00:00+00:00",
        "2026-12-15T16:00:00+00:00",
        "2026-12-15T17:00:00+00:00",
    ]

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert mock_nwp_client.get_forecast.call_count == 2
    forecast = msg["event"]["forecast"]
    assert [entry["datetime"] for entry in forecast] == [
        "2026-12-15T14:00:00+00:00",
        "2026-12-15T15:00:00+00:00",
        "2026-12-15T16:00:00+00:00",
        "2026-12-15T17:00:00+00:00",
    ]


async def test_forecast_subscription_expires(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_access_token: str,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    mock_nwp_client: MagicMock,
) -> None:
    """Test subscribers lose the forecast when it could not be fetched for too long."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )
    refresh_token = hass.auth.async_validate_access_token(hass_access_token)
    assert refresh_token is not None
    mock_nwp_client.get_forecast.side_effect = ZamgApiError("Got status 503")
    for _ in range(2):
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # Consecutive failures don't notify, so only a timer can end the forecast.
    client = await hass_ws_client(
        hass, hass.auth.async_create_access_token(refresh_token)
    )
    await client.send_json_auto_id(
        {
            "type": "weather/subscribe_forecast",
            "forecast_type": "hourly",
            "entity_id": entity_id,
        }
    )
    assert (await client.receive_json())["success"]
    assert len((await client.receive_json())["event"]["forecast"]) == 3

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    msg = await client.receive_json()
    assert msg["event"]["forecast"] is None
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


async def test_forecast_expires(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_zamg_coordinator: MagicMock,
    mock_nwp_client: MagicMock,
) -> None:
    """Test forecast values are dropped when it could not be fetched for too long."""
    entity_id = await _setup(
        hass, entity_registry, mock_config_entry, mock_zamg_coordinator
    )
    mock_nwp_client.get_forecast.side_effect = ZamgApiError("Got status 503")

    freezer.tick(timedelta(hours=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "snowy"
    assert state.attributes[WeatherEntityStateAttribute.CLOUD_COVERAGE] == 100.0

    # The record of 17:00 has a condition, but the forecast is 4 hours old.
    freezer.tick(timedelta(hours=2, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
    assert WeatherEntityStateAttribute.CLOUD_COVERAGE not in state.attributes
    assert state.attributes[WeatherEntityStateAttribute.TEMPERATURE] == 4.2

    response = await hass.services.async_call(
        WEATHER_DOMAIN,
        WeatherService.GET_FORECASTS,
        {"entity_id": entity_id, "type": "hourly"},
        blocking=True,
        return_response=True,
    )
    assert response == {entity_id: {"forecast": []}}
