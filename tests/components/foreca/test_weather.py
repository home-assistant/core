"""Test the Foreca weather platform."""

from datetime import date
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyforeca import (
    AirQualityDailyForecast,
    AirQualityForecast,
    DailyForecast,
    FifteenMinuteForecast,
    ForecaConnectionError,
    ForecaError,
    HourlyForecast,
    MinutelyForecast,
    MinutelyForecastList,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.foreca.const import DOMAIN, UPDATE_INTERVAL
from homeassistant.components.foreca.services import (
    ForecaService,
    ForecaServiceArgument,
)
from homeassistant.components.weather import DOMAIN as WEATHER_DOMAIN, WeatherService
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import init_integration

ENTITY_ID = "weather.helsinki"


@pytest.mark.usefixtures("mock_foreca_client")
async def test_weather(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the state of the weather entity."""
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_weather_data_is_not_rounded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the current weather and the forecasts are requested with decimals."""
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    for method in (
        mock_foreca_client.current,
        mock_foreca_client.forecast_hourly,
        mock_foreca_client.forecast_daily,
    ):
        assert method.await_args.kwargs["rounding"] == 0


@pytest.mark.usefixtures("mock_foreca_client")
@pytest.mark.parametrize("forecast_type", ["daily", "hourly"])
async def test_forecast(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    forecast_type: str,
) -> None:
    """Test the daily and hourly forecasts."""
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        WEATHER_DOMAIN,
        WeatherService.GET_FORECASTS,
        {TargetKey.ENTITY_ID: ENTITY_ID, "type": forecast_type},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


@pytest.mark.parametrize(
    ("forecast_type", "mocked_method", "undated"),
    [
        ("daily", "forecast_daily", [DailyForecast(date=None)]),
        ("hourly", "forecast_hourly", [HourlyForecast(time=None)]),
    ],
)
async def test_forecast_without_a_time_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    forecast_type: str,
    mocked_method: str,
    undated: list[DailyForecast] | list[HourlyForecast],
) -> None:
    """Test that a forecast entry without a date or time is left out."""
    getattr(mock_foreca_client, mocked_method).return_value = undated
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        WEATHER_DOMAIN,
        WeatherService.GET_FORECASTS,
        {TargetKey.ENTITY_ID: ENTITY_ID, "type": forecast_type},
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY_ID: {"forecast": []}}


@pytest.mark.usefixtures("mock_foreca_client")
async def test_daily_forecast_lands_on_the_right_local_day(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a daily forecast keeps its date in a timezone west of UTC.

    Anchoring to midnight UTC would put the forecast on the previous day for
    anyone west of it.
    """
    await hass.config.async_set_time_zone("America/Los_Angeles")
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        WEATHER_DOMAIN,
        WeatherService.GET_FORECASTS,
        {TargetKey.ENTITY_ID: ENTITY_ID, "type": "daily"},
        blocking=True,
        return_response=True,
    )
    first = response[ENTITY_ID]["forecast"][0]
    timestamp = dt_util.parse_datetime(first["datetime"])
    assert timestamp is not None
    # The date has to survive being rendered where Home Assistant is, which is
    # what midnight UTC would break.
    assert dt_util.as_local(timestamp).date() == date(2026, 9, 2)


@pytest.mark.usefixtures("mock_foreca_client")
@pytest.mark.parametrize("forecast_type", ["daily", "hourly"])
@pytest.mark.parametrize(
    "unit_system",
    [
        pytest.param(METRIC_SYSTEM, id="metric"),
        pytest.param(US_CUSTOMARY_SYSTEM, id="us_customary"),
    ],
)
async def test_forecasts_extra(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    forecast_type: str,
    unit_system: UnitSystem,
) -> None:
    """Test the extra forecast values in the entity's units."""
    hass.config.units = unit_system
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_FORECASTS_EXTRA,
        {TargetKey.ENTITY_ID: ENTITY_ID, ForecaServiceArgument.TYPE: forecast_type},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


@pytest.mark.parametrize(
    ("forecast_type", "mocked_method", "undated"),
    [
        ("daily", "forecast_daily", [DailyForecast(date=None)]),
        ("hourly", "forecast_hourly", [HourlyForecast(time=None)]),
    ],
)
async def test_forecasts_extra_without_a_time_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    forecast_type: str,
    mocked_method: str,
    undated: list[DailyForecast] | list[HourlyForecast],
) -> None:
    """Test that a forecast entry without a date or time is left out."""
    getattr(mock_foreca_client, mocked_method).return_value = undated
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_FORECASTS_EXTRA,
        {TargetKey.ENTITY_ID: ENTITY_ID, ForecaServiceArgument.TYPE: forecast_type},
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY_ID: {"forecast": []}}


async def test_forecasts_extra_fails_while_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the action raises instead of returning stale data after a failed update."""
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    mock_foreca_client.current.side_effect = ForecaConnectionError
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ForecaService.GET_FORECASTS_EXTRA,
            {TargetKey.ENTITY_ID: ENTITY_ID, ForecaServiceArgument.TYPE: "daily"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize(
    "unit_system",
    [
        pytest.param(METRIC_SYSTEM, id="metric"),
        pytest.param(US_CUSTOMARY_SYSTEM, id="us_customary"),
    ],
)
async def test_3_hour_forecast(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    unit_system: UnitSystem,
) -> None:
    """Test the 3-hour forecast covers 14 days in the entity's units."""
    hass.config.units = unit_system
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_3_HOUR_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot
    assert mock_foreca_client.forecast_3hourly.await_args.kwargs == {
        "periods": 112,
        "dataset": "full",
        "rounding": 0,
    }


async def test_3_hour_forecast_without_a_time_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test that a 3-hour step without a time is left out."""
    mock_foreca_client.forecast_3hourly.return_value = [HourlyForecast(time=None)]
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_3_HOUR_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY_ID: {"forecast": []}}


async def test_3_hour_forecast_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test a failed 3-hour forecast request raises a translated error."""
    mock_foreca_client.forecast_3hourly.side_effect = ForecaError("timeout")
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ForecaService.GET_3_HOUR_FORECAST,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "three_hour_forecast_error"
    assert str(exc_info.value) == "Error fetching the 3-hour forecast"


@pytest.mark.usefixtures("mock_foreca_client")
@pytest.mark.parametrize(
    "unit_system",
    [
        pytest.param(METRIC_SYSTEM, id="metric"),
        pytest.param(US_CUSTOMARY_SYSTEM, id="us_customary"),
    ],
)
async def test_minute_forecast(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    unit_system: UnitSystem,
) -> None:
    """Test the minute forecast is returned in the entity's precipitation unit."""
    hass.config.units = unit_system
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_MINUTE_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


async def test_minute_forecast_without_a_time_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test that a minute without a time is left out."""
    mock_foreca_client.forecast_minutely.return_value = MinutelyForecastList(
        [MinutelyForecast(time=None, precip_rate=0.4)], resolution=60
    )
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_MINUTE_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY_ID: {"resolution": 60, "forecast": []}}


async def test_minute_forecast_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test a failed minute forecast request raises a translated error."""
    mock_foreca_client.forecast_minutely.side_effect = ForecaError("timeout")
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ForecaService.GET_MINUTE_FORECAST,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "minute_forecast_error"
    assert str(exc_info.value) == "Error fetching the minute forecast"


@pytest.mark.parametrize(
    "unit_system",
    [
        pytest.param(METRIC_SYSTEM, id="metric"),
        pytest.param(US_CUSTOMARY_SYSTEM, id="us_customary"),
    ],
)
async def test_15_minute_forecast(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    unit_system: UnitSystem,
) -> None:
    """Test the 15-minute forecast covers three hours in the entity's units."""
    hass.config.units = unit_system
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_15_MINUTE_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot
    assert mock_foreca_client.forecast_15minutely.await_args.kwargs == {
        "periods": 12,
        "dataset": "full",
        "rounding": 0,
    }


async def test_15_minute_forecast_without_a_time_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test that a 15-minute step without a time is left out."""
    mock_foreca_client.forecast_15minutely.return_value = [
        FifteenMinuteForecast(time=None, temperature=3.0)
    ]
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_15_MINUTE_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY_ID: {"forecast": []}}


async def test_15_minute_forecast_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test a failed 15-minute forecast request raises a translated error."""
    mock_foreca_client.forecast_15minutely.side_effect = ForecaError("timeout")
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ForecaService.GET_15_MINUTE_FORECAST,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "fifteen_minute_forecast_error"
    assert str(exc_info.value) == "Error fetching the 15-minute forecast"


@pytest.mark.usefixtures("mock_foreca_client")
@pytest.mark.parametrize("forecast_type", ["daily", "hourly"])
async def test_air_quality_forecast(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    forecast_type: str,
) -> None:
    """Test the hourly and daily air quality forecasts."""
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_AIR_QUALITY_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID, ForecaServiceArgument.TYPE: forecast_type},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


@pytest.mark.parametrize(
    ("forecast_type", "mocked_method", "undated"),
    [
        ("daily", "air_quality_daily", [AirQualityDailyForecast(date=None)]),
        ("hourly", "air_quality_hourly", [AirQualityForecast(time=None)]),
    ],
)
async def test_air_quality_forecast_without_a_time_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    forecast_type: str,
    mocked_method: str,
    undated: list[AirQualityDailyForecast] | list[AirQualityForecast],
) -> None:
    """Test that an air quality step without a date or time is left out."""
    getattr(mock_foreca_client, mocked_method).return_value = undated
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        ForecaService.GET_AIR_QUALITY_FORECAST,
        {TargetKey.ENTITY_ID: ENTITY_ID, ForecaServiceArgument.TYPE: forecast_type},
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY_ID: {"forecast": []}}


async def test_air_quality_forecast_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test a failed air quality request raises a translated error."""
    mock_foreca_client.air_quality_daily.side_effect = ForecaError("timeout")
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ForecaService.GET_AIR_QUALITY_FORECAST,
            {TargetKey.ENTITY_ID: ENTITY_ID, ForecaServiceArgument.TYPE: "daily"},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "air_quality_forecast_error"
    assert str(exc_info.value) == "Error fetching the air quality forecast"
