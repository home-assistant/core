"""Common fixtures for the Foreca tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

from pyforeca import (
    AirQualityDailyForecast,
    AirQualityForecast,
    CurrentWeather,
    DailyForecast,
    FifteenMinuteForecast,
    HourlyForecast,
    Location,
    MinutelyForecast,
    MinutelyForecastList,
    Observation,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.foreca.const import DOMAIN, SUBENTRY_TYPE_LOCATION
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_API_KEY, CONF_LATITUDE, CONF_LONGITUDE

from . import load_observation, load_observations

CURRENT = CurrentWeather(
    time="2026-09-01T17:00+03:00",
    symbol="d200",
    symbol_phrase="partly cloudy",
    temperature=17.4,
    feels_like_temp=16.9,
    rel_humidity=62,
    dew_point=10.1,
    wind_speed=4.2,
    wind_dir=210,
    wind_gust=8.0,
    precip_prob=5,
    precip_rate=0.0,
    thunder_prob=8,
    cloudiness=40,
    uv_index=2,
    pressure=1013.2,
    visibility=20000,
)

HOURLY = [
    HourlyForecast(
        time="2026-09-01T18:00+03:00",
        symbol="d300",
        temperature=16.0,
        feels_like_temp=15.2,
        wind_speed=3.9,
        wind_gust=7.1,
        wind_dir=200,
        precip_prob=10,
        precip_accum=0.0,
        rel_humidity=70,
        cloudiness=60,
        uv_index=1,
        precip_type="rain",
        snow_accum=0.3,
        thunder_prob=12,
        visibility=24000,
        solar_radiation=141.0,
        snow_depth=2.0,
    )
]

DAILY = [
    DailyForecast(
        date="2026-09-02",
        symbol="d310",
        max_temp=18.0,
        min_temp=9.0,
        max_feels_like_temp=16.6,
        cloudiness=55,
        precip_accum=1.2,
        precip_prob=40,
        max_wind_speed=6.0,
        max_wind_gust=11.0,
        wind_dir=225,
        uv_index=3,
        min_feels_like_temp=7.4,
        max_rel_humidity=93,
        min_rel_humidity=51,
        min_dew_point=4.6,
        min_visibility=8000,
        snow_accum=1.5,
        snow_depth=4.0,
        sunhours=6.4,
        solar_radiation_sum=2875,
        sunrise_epoch=1788318000,
        sunset_epoch=1788368400,
        confidence="g",
        max_temp_ensemble={
            "p000": 16.4,
            "p025": 17.5,
            "p050": 18.1,
            "p075": 18.6,
            "p100": 19.9,
        },
        min_temp_ensemble={
            "p000": 7.2,
            "p025": 8.4,
            "p050": 9.1,
            "p075": 9.6,
            "p100": 10.8,
        },
        precip_accum_ensemble={
            "p010": None,
            "p025": 0.3,
            "p050": 1.1,
            "p075": 2.4,
            "p090": 4.7,
        },
    ),
    DailyForecast(
        date="2026-09-03",
        symbol="d212",
        max_temp=12.0,
        min_temp=4.0,
        precip_accum=0.4,
        max_wind_speed=5.0,
        wind_dir=180,
    ),
]

MINUTELY = MinutelyForecastList(
    [
        MinutelyForecast(time="2026-09-01T17:01+03:00", precip_rate=0.0),
        MinutelyForecast(time="2026-09-01T17:02+03:00", precip_rate=0.4),
        MinutelyForecast(time="2026-09-01T17:03+03:00", precip_rate=1.27),
        MinutelyForecast(time="2026-09-01T17:04+03:00", precip_rate=None),
    ],
    resolution=1,
)

FIFTEEN_MINUTE = [
    FifteenMinuteForecast.from_api(
        {
            "time": "2026-11-06T11:00+02:00",
            "symbol": "d200",
            "symbolPhrase": "partly cloudy",
            "temperature": 3,
            "feelsLikeTemp": -1,
            "relHumidity": 77,
            "dewPoint": -1,
            "windDir": 325,
            "windSpeed": 5,
            "windGust": 8,
            "windDirString": "NW",
            "precipProb": 1,
            "snowRate": 0,
            "precipRate": 0,
            "cloudiness": 66,
            "thunderProb": 0,
            "uvIndex": 0,
            "pressure": 1026.04,
            "visibility": 10000,
            "precipType": "rain",
        }
    ),
    FifteenMinuteForecast.from_api(
        {
            "time": "2026-11-06T11:15+02:00",
            "symbol": "d322",
            "symbolPhrase": "partly cloudy",
            "temperature": 3,
            "feelsLikeTemp": -1,
            "relHumidity": 76,
            "dewPoint": -1,
            "windDir": 324,
            "windSpeed": 4,
            "windGust": 8,
            "windDirString": "NW",
            "precipProb": 70,
            "snowRate": 0.8,
            "precipRate": 1.2,
            "cloudiness": 49,
            "thunderProb": 0,
            "uvIndex": 0,
            "pressure": 1026.03,
            "visibility": 11620,
            "precipType": "snow",
        }
    ),
]

LOCATION = Location(
    id=100658225,
    name="Helsinki",
    country="Finland",
    timezone="Europe/Helsinki",
    lon=24.94,
    lat=60.17,
)


AIR_QUALITY = AirQualityForecast.from_api(
    {
        "time": "2026-11-05T10:00+02:00",
        "pollutant": "Ozone",
        "pollutantPhrase": "Ozone",
        "AQI": 31,
        "AQI_CO": 1,
        "AQI_NO2": 3,
        "AQI_O3": 31,
        "AQI_SO2": 0,
        "AQI_PM10": 4,
        "AQI_PM2P5": 8,
    }
)

AIR_QUALITY_DAILY = AirQualityDailyForecast.from_api(
    {
        "date": "2026-11-06",
        "AQI": 26,
        "pollutant": "Ozone",
        "pollutantPhrase": "Ozone",
        "AQI_CO": 2,
        "AQI_NO2": 6,
        "AQI_GO3": 26,
        "AQI_SO2": 0,
        "AQI_PM2P5": 8,
        "AQI_PM10": 5,
    }
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.foreca.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def precipitation_totals() -> Observation | None:
    """Return the observation that a request for station totals gets."""
    return load_observation("observation_precipitation_totals_helsinki.json")


@pytest.fixture
def mock_foreca_client(
    precipitation_totals: Observation | None,
) -> Generator[MagicMock]:
    """Mock the Foreca API client."""

    async def observation_latest(
        location: str,
        *,
        precipitation: str | None = None,
        rounding: int | None = None,
    ) -> Any:
        """Answer a request for station totals; leave the others to return_value."""
        if precipitation == "latest":
            return precipitation_totals
        return DEFAULT

    async def observations_latest(
        location: str,
        *,
        stations: int | None = None,
        precipitation: str | None = None,
        rounding: int | None = None,
    ) -> Any:
        """Answer with every station of the recorded response."""
        if precipitation == "latest":
            return load_observations("observation_precipitation_totals_helsinki.json")
        return DEFAULT

    with (
        patch(
            "homeassistant.components.foreca.ForecaApiClient",
            autospec=True,
        ) as client_cls,
        patch(
            "homeassistant.components.foreca.config_flow.ForecaApiClient",
            new=client_cls,
        ),
    ):
        client = client_cls.return_value
        client.location_info = AsyncMock(return_value=LOCATION)
        client.current = AsyncMock(return_value=CURRENT)
        client.forecast_hourly = AsyncMock(return_value=HOURLY)
        client.forecast_daily = AsyncMock(return_value=DAILY)
        client.forecast_3hourly = AsyncMock(
            return_value=[
                HourlyForecast.from_api(step)
                for step in load_json_object_fixture("forecast_3hourly.json", DOMAIN)[
                    "forecast"
                ]
            ]
        )
        client.forecast_minutely = AsyncMock(return_value=MINUTELY)
        client.forecast_15minutely = AsyncMock(return_value=FIFTEEN_MINUTE)
        client.observation_latest = AsyncMock(
            side_effect=observation_latest,
            return_value=load_observation(
                "observation_hourly_precipitation_helsinki.json"
            ),
        )
        client.observations_latest = AsyncMock(
            side_effect=observations_latest,
            return_value=load_observations(
                "observation_hourly_precipitation_helsinki.json"
            ),
        )
        client.air_quality_hourly = AsyncMock(return_value=[AIR_QUALITY])
        client.air_quality_daily = AsyncMock(return_value=[AIR_QUALITY_DAILY])
        yield client


@pytest.fixture
def location_data() -> dict[str, Any]:
    """Return the data of the config entry's location."""
    return {CONF_LATITUDE: 60.17, CONF_LONGITUDE: 24.94}


@pytest.fixture
def mock_config_entry(location_data: dict[str, Any]) -> MockConfigEntry:
    """Return a mock config entry with one location subentry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Foreca Weather",
        entry_id="01JZ4Q1F0RECA0000000000000",
        data={CONF_API_KEY: "test-key"},
        subentries_data=[
            ConfigSubentryData(
                data=location_data,
                subentry_id="01JZ4Q1F0RECALOCATION000001",
                subentry_type=SUBENTRY_TYPE_LOCATION,
                title="Helsinki",
                unique_id="60.17-24.94",
            )
        ],
    )
