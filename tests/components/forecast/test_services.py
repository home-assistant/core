"""Tests for the forecast actions."""

from datetime import UTC, datetime, timedelta

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from homeassistant.components.forecast import (
    DOMAIN,
    ForecastService,
    ForecastServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)

from . import make_series
from .conftest import (
    OTHER_SENSOR_ENTITY_ID,
    PROVIDER_ENTITY_ID,
    SENSOR_ENTITY_ID,
    MockProvider,
)

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)

pytestmark = pytest.mark.freeze_time(NOW)


async def test_get_forecast(hass: HomeAssistant, provider: MockProvider) -> None:
    """Test the action returns the forecast of the sensor by its entity ID."""
    provider.forecasts["temperature"] = make_series(
        NOW - timedelta(hours=1), [1.0, 2.5, None]
    )

    response = await hass.services.async_call(
        DOMAIN,
        ForecastService.GET_FORECAST,
        {ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID},
        blocking=True,
        return_response=True,
    )

    assert response == {
        SENSOR_ENTITY_ID: {
            "forecast": {
                "entity_id": SENSOR_ENTITY_ID,
                "provider": PROVIDER_ENTITY_ID,
                "unit_of_measurement": "°C",
                "created_at": "2026-11-12T11:45:00+00:00",
                "points": [
                    {"datetime": "2026-12-04T12:00:00+00:00", "value": 2.5},
                    {"datetime": "2026-12-04T13:00:00+00:00", "value": None},
                ],
            }
        }
    }


async def test_get_forecast_window(hass: HomeAssistant, provider: MockProvider) -> None:
    """Test the action with a window."""
    provider.forecasts["temperature"] = make_series(
        NOW - timedelta(hours=2), [5.0, 6.0, 7.0, 8.0]
    )

    response = await hass.services.async_call(
        DOMAIN,
        ForecastService.GET_FORECAST,
        {
            ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID,
            ForecastServiceArgument.START_TIME: "2026-12-04T11:00:00+00:00",
            ForecastServiceArgument.END_TIME: "2026-12-04T13:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )

    assert response[SENSOR_ENTITY_ID]["forecast"]["points"] == [
        {"datetime": "2026-12-04T11:00:00+00:00", "value": 6.0},
        {"datetime": "2026-12-04T12:00:00+00:00", "value": 7.0},
    ]


async def test_get_forecast_no_forecast(
    hass: HomeAssistant, provider: MockProvider
) -> None:
    """Test the action raises when the sensor has no forecast."""
    provider.forecasts["temperature"] = make_series(NOW, [1.0])

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            ForecastService.GET_FORECAST,
            {ForecastServiceArgument.ENTITY_ID: OTHER_SENSOR_ENTITY_ID},
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "no_forecast"
    assert err.value.translation_placeholders == {"entity_id": OTHER_SENSOR_ENTITY_ID}


async def test_get_forecast_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry, provider: MockProvider
) -> None:
    """Test the action raises when the provider of the sensor is not loaded."""
    provider.forecasts["temperature"] = make_series(NOW, [1.0])
    await hass.services.async_call(
        DOMAIN,
        ForecastService.GET_FORECAST,
        {ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            ForecastService.GET_FORECAST,
            {ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID},
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == "forecast_unavailable"
    assert err.value.translation_placeholders == {"entity_id": SENSOR_ENTITY_ID}


async def test_get_forecast_user_allowed(
    hass: HomeAssistant, provider: MockProvider, hass_admin_user: MockUser
) -> None:
    """Test the action for a user that can read the sensor."""
    provider.forecasts["temperature"] = make_series(NOW, [1.0])
    hass_admin_user.mock_policy({"entities": {"entity_ids": {SENSOR_ENTITY_ID: True}}})

    response = await hass.services.async_call(
        DOMAIN,
        ForecastService.GET_FORECAST,
        {ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID},
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )

    assert response[SENSOR_ENTITY_ID]["forecast"]["points"] == [
        {"datetime": "2026-12-04T12:00:00+00:00", "value": 1.0},
    ]


async def test_get_forecast_user_denied(
    hass: HomeAssistant, provider: MockProvider, hass_admin_user: MockUser
) -> None:
    """Test the action for a user that cannot read the sensor."""
    provider.forecasts["temperature"] = make_series(NOW, [1.0])
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {OTHER_SENSOR_ENTITY_ID: True}}}
    )

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            ForecastService.GET_FORECAST,
            {ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID},
            blocking=True,
            return_response=True,
            context=Context(user_id=hass_admin_user.id),
        )

    # The provider was not read
    assert hass.states.get(PROVIDER_ENTITY_ID).state == STATE_UNKNOWN


async def test_get_forecast_unknown_user(
    hass: HomeAssistant, provider: MockProvider
) -> None:
    """Test the action for a user that does not exist."""
    provider.forecasts["temperature"] = make_series(NOW, [1.0])

    with pytest.raises(UnknownUser):
        await hass.services.async_call(
            DOMAIN,
            ForecastService.GET_FORECAST,
            {ForecastServiceArgument.ENTITY_ID: SENSOR_ENTITY_ID},
            blocking=True,
            return_response=True,
            context=Context(user_id="unknown"),
        )

    # The provider was not read
    assert hass.states.get(PROVIDER_ENTITY_ID).state == STATE_UNKNOWN
