"""Tests for the Forecast integration."""

from datetime import datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.forecast import (
    Forecast,
    NoForecastError,
    async_get_forecast,
    async_has_forecast,
)
from homeassistant.const import STATE_UNKNOWN, UnitOfReactivePower, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import CREATED_AT, make_points, make_series
from .conftest import (
    ALIAS_UNIT_SENSOR_ENTITY_ID,
    OTHER_ENTRY_SENSOR_ENTITY_ID,
    OTHER_SENSOR_ENTITY_ID,
    PROVIDER_ENTITY_ID,
    SENSOR_ENTITY_ID,
    TOTAL_SENSOR_ENTITY_ID,
    MockProvider,
)

NOW = datetime(2026, 11, 13, 10, 30, tzinfo=dt_util.UTC)
START = datetime(2026, 11, 13, 9, tzinfo=dt_util.UTC)


@pytest.fixture(autouse=True)
def set_time(freezer: FrozenDateTimeFactory) -> None:
    """Freeze the time."""
    freezer.move_to(NOW)


async def test_get_forecast(hass: HomeAssistant, provider: MockProvider) -> None:
    """Test a forecast has the points from now on."""
    provider.forecasts["temperature"] = make_series(START, [1, 2, 3, None])

    assert async_has_forecast(hass, SENSOR_ENTITY_ID)
    forecast = await async_get_forecast(hass, SENSOR_ENTITY_ID)

    assert forecast == Forecast(
        entity_id=SENSOR_ENTITY_ID,
        provider=PROVIDER_ENTITY_ID,
        unit_of_measurement=UnitOfTemperature.CELSIUS,
        created_at=CREATED_AT,
        points=tuple(make_points(START + timedelta(hours=2), [3, None])),
    )
    assert forecast.as_dict() == {
        "entity_id": SENSOR_ENTITY_ID,
        "provider": PROVIDER_ENTITY_ID,
        "unit_of_measurement": "°C",
        "created_at": "2026-11-12T11:45:00+00:00",
        "points": [
            {"datetime": "2026-11-13T11:00:00+00:00", "value": 3},
            {"datetime": "2026-11-13T12:00:00+00:00", "value": None},
        ],
    }


@pytest.mark.parametrize(
    ("start_time", "end_time", "expected"),
    [
        pytest.param(START, None, [1, 2, 3, None], id="whole series"),
        pytest.param(START - timedelta(days=1), None, [1, 2, 3, None], id="earlier"),
        pytest.param(
            START + timedelta(minutes=1), None, [2, 3, None], id="in effect excluded"
        ),
        pytest.param(START, START + timedelta(hours=2), [1, 2], id="end excluded"),
        pytest.param(
            START + timedelta(hours=1),
            START + timedelta(hours=2, minutes=1),
            [2, 3],
            id="start and end",
        ),
        pytest.param(START + timedelta(days=1), None, [], id="after the series"),
    ],
)
async def test_get_forecast_window(
    hass: HomeAssistant,
    provider: MockProvider,
    start_time: datetime,
    end_time: datetime | None,
    expected: list[float | None],
) -> None:
    """Test the window has the points at or after its start and before its end."""
    provider.forecasts["temperature"] = make_series(START, [1, 2, 3, None])

    forecast = await async_get_forecast(
        hass, SENSOR_ENTITY_ID, start_time=start_time, end_time=end_time
    )

    assert [point.value for point in forecast.points] == expected


async def test_get_forecast_returns_points_of_provider(
    hass: HomeAssistant, provider: MockProvider
) -> None:
    """Test the points of the provider are returned as they are."""
    series = provider.forecasts["temperature"] = make_series(START, [1, 2])

    forecast = await async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)

    assert forecast.points[0] is series.points[0]
    assert forecast.points[1] is series.points[1]


async def test_get_forecast_converts_to_state_unit(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, provider: MockProvider
) -> None:
    """Test the points are converted to the unit of the sensor state."""
    provider.forecasts["temperature"] = make_series(START, [0, 100, None])
    entity_registry.async_update_entity_options(
        SENSOR_ENTITY_ID,
        "sensor",
        {"unit_of_measurement": UnitOfTemperature.FAHRENHEIT},
    )
    await hass.async_block_till_done()

    forecast = await async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)

    assert forecast.unit_of_measurement == UnitOfTemperature.FAHRENHEIT
    assert forecast.points == tuple(make_points(START, [32, 212, None]))


async def test_get_forecast_with_alias_of_native_unit(
    hass: HomeAssistant, provider: MockProvider
) -> None:
    """Test a sensor whose native unit is an alias of the unit of its state."""
    series = provider.forecasts["reactive power"] = make_series(START, [1, 2])

    forecast = await async_get_forecast(
        hass, ALIAS_UNIT_SENSOR_ENTITY_ID, start_time=START
    )

    assert forecast.unit_of_measurement == UnitOfReactivePower.VOLT_AMPERE_REACTIVE
    assert forecast.points == series.points


async def test_provider_state(hass: HomeAssistant, provider: MockProvider) -> None:
    """Test the state of the provider is the newest created_at it has delivered."""
    newer = CREATED_AT + timedelta(hours=1)
    provider.forecasts["temperature"] = make_series(START, [1])
    provider.forecasts["humidity"] = make_series(START, [1], newer)
    assert hass.states.get(PROVIDER_ENTITY_ID).state == STATE_UNKNOWN

    await async_get_forecast(hass, SENSOR_ENTITY_ID)
    state = hass.states.get(PROVIDER_ENTITY_ID)
    assert state.state == CREATED_AT.isoformat()

    await async_get_forecast(hass, SENSOR_ENTITY_ID)
    assert hass.states.get(PROVIDER_ENTITY_ID) is state

    await async_get_forecast(hass, OTHER_SENSOR_ENTITY_ID)
    assert hass.states.get(PROVIDER_ENTITY_ID).state == newer.isoformat()

    # An older series of another sensor does not move the state back
    await async_get_forecast(hass, SENSOR_ENTITY_ID)
    assert hass.states.get(PROVIDER_ENTITY_ID).state == newer.isoformat()


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(OTHER_SENSOR_ENTITY_ID, id="not forecast by the provider"),
        pytest.param(TOTAL_SENSOR_ENTITY_ID, id="not a measurement"),
        pytest.param(OTHER_ENTRY_SENSOR_ENTITY_ID, id="other config entry"),
        pytest.param(PROVIDER_ENTITY_ID, id="not a sensor"),
        pytest.param("sensor.unknown", id="unknown entity"),
    ],
)
async def test_no_forecast(
    hass: HomeAssistant, provider: MockProvider, entity_id: str
) -> None:
    """Test entities without a forecast."""
    provider.forecasts |= {
        "temperature": make_series(START, [1]),
        "energy": make_series(START, [1]),
        "outdoor temperature": make_series(START, [1]),
        "provider": make_series(START, [1]),
    }

    assert not async_has_forecast(hass, entity_id)
    with pytest.raises(NoForecastError) as exc_info:
        await async_get_forecast(hass, entity_id)

    assert exc_info.value.translation_key == "no_forecast"
    assert exc_info.value.translation_placeholders == {"entity_id": entity_id}


async def test_provider_has_no_forecast_now(
    hass: HomeAssistant, provider: MockProvider
) -> None:
    """Test a provider that has no forecast now for a sensor it forecasts."""
    provider.forecasts["temperature"] = make_series(START, [])

    assert async_has_forecast(hass, SENSOR_ENTITY_ID)
    assert await async_get_forecast(hass, SENSOR_ENTITY_ID) == Forecast(
        entity_id=SENSOR_ENTITY_ID,
        provider=PROVIDER_ENTITY_ID,
        unit_of_measurement=UnitOfTemperature.CELSIUS,
        created_at=CREATED_AT,
        points=(),
    )


async def test_provider_does_not_forecast_sensor(
    hass: HomeAssistant, provider: MockProvider
) -> None:
    """Test a provider that returns no series for a sensor."""
    provider.forecasts["temperature"] = None

    with pytest.raises(NoForecastError):
        await async_get_forecast(hass, SENSOR_ENTITY_ID)


async def test_no_forecast_when_sensor_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    provider: MockProvider,
) -> None:
    """Test a sensor that is not loaded has no forecast."""
    provider.forecasts["temperature"] = make_series(START, [1])
    entity_registry.async_update_entity(
        SENSOR_ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert not async_has_forecast(hass, SENSOR_ENTITY_ID)


async def test_no_forecast_when_provider_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
) -> None:
    """Test disabling the provider leaves its sensors without a forecast."""
    provider.forecasts["temperature"] = make_series(START, [1])
    entity_registry.async_update_entity(
        PROVIDER_ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert not async_has_forecast(hass, SENSOR_ENTITY_ID)


async def test_no_forecast_after_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry, provider: MockProvider
) -> None:
    """Test unloading the config entry leaves its sensors without a forecast."""
    provider.forecasts["temperature"] = make_series(START, [1])

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert not async_has_forecast(hass, SENSOR_ENTITY_ID)
