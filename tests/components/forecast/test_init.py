"""Tests for the forecast provider entity and the consumer functions."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.forecast import (
    Forecast,
    ForecastPoint,
    NoForecastError,
    NumericForecast,
    NumericForecastPoint,
    async_get_forecast,
    async_get_providers,
    async_get_targets,
    async_subscribe,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import make_points
from .conftest import (
    OTHER_PROVIDER_ENTITY_ID,
    OTHER_SENSOR_ENTITY_ID,
    PROVIDER_ENTITY_ID,
    SENSOR_ENTITY_ID,
    TEST_DOMAIN,
    TOTAL_SENSOR_ENTITY_ID,
    MockProvider,
)

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
START = NOW - timedelta(hours=2)
POINTS = make_points(START, [1.0, 2.0, 3.0, 4.0, None])

pytestmark = pytest.mark.freeze_time(NOW)


async def test_set_and_get_forecast(
    hass: HomeAssistant, provider: MockProvider, target_registry_id: str
) -> None:
    """Test a written series is returned from now on and sets the provider state."""
    assert hass.states.get(PROVIDER_ENTITY_ID).state == STATE_UNKNOWN

    provider.async_set_forecast(target_registry_id, POINTS, "°C")

    assert hass.states.get(PROVIDER_ENTITY_ID).state == NOW.isoformat()
    assert async_get_forecast(hass, SENSOR_ENTITY_ID) == NumericForecast(
        entity_id=SENSOR_ENTITY_ID,
        provider=PROVIDER_ENTITY_ID,
        unit_of_measurement=UnitOfTemperature.CELSIUS,
        points=tuple(POINTS[2:]),
        last_changed=NOW,
    )


@pytest.mark.parametrize(
    ("start_time", "end_time", "expected"),
    [
        pytest.param(START, None, POINTS, id="from_first_point"),
        pytest.param(START - timedelta(days=1), None, POINTS, id="before_first_point"),
        pytest.param(
            START + timedelta(minutes=1),
            None,
            POINTS[1:],
            id="point_in_effect_excluded",
        ),
        pytest.param(None, NOW + timedelta(hours=2), POINTS[2:4], id="end_exclusive"),
        pytest.param(NOW + timedelta(days=1), None, [], id="after_last_point"),
    ],
)
async def test_window(
    hass: HomeAssistant,
    provider: MockProvider,
    target_registry_id: str,
    start_time: datetime | None,
    end_time: datetime | None,
    expected: list[NumericForecastPoint],
) -> None:
    """Test a window has the points at or after its start and before its end."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")

    forecast = async_get_forecast(
        hass, SENSOR_ENTITY_ID, start_time=start_time, end_time=end_time
    )

    assert forecast.points == tuple(expected)


async def test_points_stored_in_utc(
    hass: HomeAssistant, provider: MockProvider, target_registry_id: str
) -> None:
    """Test datetimes of any zone are returned in UTC."""
    local_start = START.astimezone(ZoneInfo("Europe/Helsinki"))
    provider.async_set_forecast(
        target_registry_id, make_points(local_start, [1.0, 2.0]), "°C"
    )

    forecast = async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)

    assert [point.datetime.tzinfo for point in forecast.points] == [UTC, UTC]
    assert forecast.points == tuple(make_points(START, [1.0, 2.0]))


@pytest.mark.parametrize(
    ("points", "changed"),
    [
        pytest.param(POINTS, False, id="same"),
        pytest.param(POINTS[1:], False, id="past_points_dropped"),
        pytest.param(POINTS[3:], True, id="future_points_dropped"),
        pytest.param(POINTS[:-1], True, id="last_point_dropped"),
        pytest.param([], True, id="cleared"),
        pytest.param(
            make_points(START, [1.0, 2.0, 3.0, 5.0, None]), True, id="revised"
        ),
    ],
)
async def test_write_follows_content(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    provider: MockProvider,
    target_registry_id: str,
    points: list[NumericForecastPoint],
    changed: bool,
) -> None:
    """Test only a write that changes the points is a change."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    freezer.tick(60)
    provider.async_set_forecast(target_registry_id, points, "°C")

    forecast = async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)
    assert (forecast.last_changed != NOW) is changed
    assert (hass.states.get(PROVIDER_ENTITY_ID).state != NOW.isoformat()) is changed
    assert forecasts == [forecast] * changed
    assert forecast.points == tuple(points if changed else POINTS)


async def test_add_target(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, provider: MockProvider
) -> None:
    """Test an added target has an empty forecast and is not a publication."""
    registry_id = entity_registry.entities[SENSOR_ENTITY_ID].id
    assert provider.target_registry_ids == frozenset()
    assert async_get_providers(hass, SENSOR_ENTITY_ID) == []

    provider.async_add_target(registry_id)
    provider.async_add_target(registry_id)
    provider.async_set_forecast(registry_id, [], "°C")

    assert provider.target_registry_ids == {registry_id}
    assert async_get_providers(hass, SENSOR_ENTITY_ID) == [PROVIDER_ENTITY_ID]
    forecast = async_get_forecast(hass, SENSOR_ENTITY_ID)
    assert forecast.points == ()
    assert forecast.last_changed == NOW
    assert hass.states.get(PROVIDER_ENTITY_ID).state == STATE_UNKNOWN


async def test_set_forecast_requires_added_target(
    entity_registry: er.EntityRegistry, provider: MockProvider
) -> None:
    """Test writing to a target that was not added raises."""
    with pytest.raises(KeyError):
        provider.async_set_forecast(
            entity_registry.entities[SENSOR_ENTITY_ID].id, POINTS, "°C"
        )


async def test_written_unit_is_a_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test writing the same points in another unit is a change."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    freezer.tick(60)
    provider.async_set_forecast(target_registry_id, POINTS, "K")

    forecast = async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)
    assert forecasts == [forecast]
    assert forecast.last_changed == NOW + timedelta(seconds=60)
    assert forecast.points[0].value == pytest.approx(-272.15)


async def test_written_unit_conversion(
    hass: HomeAssistant, provider: MockProvider, target_registry_id: str
) -> None:
    """Test points written in another unit than the sensor has are converted."""
    provider.async_set_forecast(
        target_registry_id, make_points(NOW, [32.0, 212.0, None]), "°F"
    )

    forecast = async_get_forecast(hass, SENSOR_ENTITY_ID)
    assert forecast.unit_of_measurement == "°C"
    assert forecast.points == tuple(make_points(NOW, [0.0, 100.0, None]))


async def test_written_unit_not_convertible(
    hass: HomeAssistant, provider: MockProvider, target_registry_id: str
) -> None:
    """Test a series in a unit the sensor can not have is not served."""
    provider.async_set_forecast(target_registry_id, POINTS, "kWh")

    assert async_get_providers(hass, SENSOR_ENTITY_ID) == []
    with pytest.raises(NoForecastError):
        async_get_forecast(hass, SENSOR_ENTITY_ID)


async def test_unit_conversion(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test points are converted to the unit of the state of the sensor."""
    provider.async_set_forecast(
        target_registry_id, make_points(NOW, [0.0, 100.0, None]), "°C"
    )
    assert async_get_forecast(hass, SENSOR_ENTITY_ID).unit_of_measurement == "°C"

    entity_registry.async_update_entity_options(
        SENSOR_ENTITY_ID, SENSOR_DOMAIN, {"unit_of_measurement": "°F"}
    )
    await hass.async_block_till_done()

    forecast = async_get_forecast(hass, SENSOR_ENTITY_ID)
    assert (
        forecast.unit_of_measurement
        == hass.states.get(SENSOR_ENTITY_ID).attributes["unit_of_measurement"]
    )
    assert forecast.unit_of_measurement == "°F"
    assert forecast.points == tuple(make_points(NOW, [32.0, 212.0, None]))
    assert forecast.last_changed == NOW


async def test_providers_and_targets(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    other_provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test the providers of a sensor, primary first, and the targets of a provider."""
    other_target_registry_id = entity_registry.entities[OTHER_SENSOR_ENTITY_ID].id
    other_provider.async_add_target(target_registry_id)
    other_provider.async_add_target(other_target_registry_id)

    other_provider.async_set_forecast(target_registry_id, make_points(NOW, [5.0]), "°C")
    other_provider.async_set_forecast(
        other_target_registry_id, make_points(NOW, [50.0]), "%"
    )
    provider.async_set_forecast(target_registry_id, make_points(NOW, [1.0]), "°C")

    assert async_get_providers(hass, SENSOR_ENTITY_ID) == [
        PROVIDER_ENTITY_ID,
        OTHER_PROVIDER_ENTITY_ID,
    ]
    assert async_get_providers(hass, OTHER_SENSOR_ENTITY_ID) == [
        OTHER_PROVIDER_ENTITY_ID
    ]
    assert async_get_targets(hass, PROVIDER_ENTITY_ID) == [SENSOR_ENTITY_ID]
    assert set(async_get_targets(hass, OTHER_PROVIDER_ENTITY_ID)) == {
        SENSOR_ENTITY_ID,
        OTHER_SENSOR_ENTITY_ID,
    }
    assert async_get_targets(hass, "forecast.unknown") == []

    assert async_get_forecast(hass, SENSOR_ENTITY_ID).provider == PROVIDER_ENTITY_ID
    forecast = async_get_forecast(
        hass, SENSOR_ENTITY_ID, provider=OTHER_PROVIDER_ENTITY_ID
    )
    assert forecast.provider == OTHER_PROVIDER_ENTITY_ID
    assert forecast.points == tuple(make_points(NOW, [5.0]))


async def test_primary_provider(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    other_provider: MockProvider,
) -> None:
    """Test the provider that added a sensor as primary comes first."""
    registry_id = entity_registry.entities[SENSOR_ENTITY_ID].id
    provider.async_add_target(registry_id)
    other_provider.async_add_target(registry_id, primary=True)
    provider.async_set_forecast(registry_id, make_points(NOW, [1.0]), "°C")

    # The primary provider can not forecast in a unit the sensor can not have
    other_provider.async_set_forecast(registry_id, make_points(NOW, [5.0]), "kWh")
    assert async_get_providers(hass, SENSOR_ENTITY_ID) == [PROVIDER_ENTITY_ID]

    other_provider.async_set_forecast(registry_id, make_points(NOW, [5.0]), "°C")
    assert async_get_providers(hass, SENSOR_ENTITY_ID) == [
        OTHER_PROVIDER_ENTITY_ID,
        PROVIDER_ENTITY_ID,
    ]
    assert (
        async_get_forecast(hass, SENSOR_ENTITY_ID).provider == OTHER_PROVIDER_ENTITY_ID
    )


async def test_second_primary_provider(
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    other_provider: MockProvider,
) -> None:
    """Test a sensor can not have a second primary provider."""
    registry_id = entity_registry.entities[SENSOR_ENTITY_ID].id
    other_provider.async_add_target(registry_id, primary=True)

    with pytest.raises(HomeAssistantError) as err:
        provider.async_add_target(registry_id, primary=True)

    assert err.value.translation_key == "target_has_primary"
    assert provider.target_registry_ids == frozenset()


@pytest.mark.parametrize(
    ("entity_id", "provider_id"),
    [
        pytest.param(OTHER_SENSOR_ENTITY_ID, None, id="no_provider"),
        pytest.param("sensor.unknown", None, id="unknown_sensor"),
        pytest.param(TOTAL_SENSOR_ENTITY_ID, None, id="not_a_measurement"),
        pytest.param(SENSOR_ENTITY_ID, OTHER_PROVIDER_ENTITY_ID, id="other_provider"),
        pytest.param(SENSOR_ENTITY_ID, "forecast.unknown", id="unknown_provider"),
    ],
)
async def test_no_forecast(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    target_registry_id: str,
    entity_id: str,
    provider_id: str | None,
) -> None:
    """Test getting raises when the provider does not serve the sensor."""
    total_registry_id = entity_registry.entities[TOTAL_SENSOR_ENTITY_ID].id
    provider.async_add_target(total_registry_id)
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    provider.async_set_forecast(total_registry_id, POINTS, "kWh")

    with pytest.raises(NoForecastError):
        async_get_forecast(hass, entity_id, provider=provider_id)


async def test_add_target_of_other_config_entry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, provider: MockProvider
) -> None:
    """Test a provider can not add a sensor of another config entry."""
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    target_entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN, "other", "1", config_entry=other_entry
    )

    with pytest.raises(HomeAssistantError) as err:
        provider.async_add_target(target_entry.id)

    assert err.value.translation_key == "target_not_owned"
    assert provider.target_registry_ids == frozenset()


async def test_add_unknown_target(provider: MockProvider) -> None:
    """Test a provider can not add a registry id that does not exist."""
    with pytest.raises(HomeAssistantError):
        provider.async_add_target("unknown")


@pytest.mark.parametrize("platforms", [[Platform.FORECAST]])
async def test_target_not_loaded_not_served(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, provider: MockProvider
) -> None:
    """Test a provider does not serve a sensor whose entity is not loaded."""
    target_entry = entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        TEST_DOMAIN,
        "temperature",
        config_entry=hass.config_entries.async_entries(TEST_DOMAIN)[0],
    )

    provider.async_add_target(target_entry.id)
    provider.async_set_forecast(target_entry.id, POINTS, "°C")

    assert async_get_providers(hass, target_entry.entity_id) == []


async def test_subscribe(
    hass: HomeAssistant, provider: MockProvider, target_registry_id: str
) -> None:
    """Test a subscriber gets the whole series on every change."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    assert not provider.has_subscribers(target_registry_id)

    unsub = async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)
    other_unsub = async_subscribe(hass, SENSOR_ENTITY_ID, lambda forecast: None)

    assert provider.has_subscribers(target_registry_id)
    assert provider.subscription_events == [("started", target_registry_id)]
    assert forecasts == []

    revised = make_points(START, [9.0, 8.0, None])
    provider.async_set_forecast(target_registry_id, revised, "°C")

    assert len(forecasts) == 1
    assert forecasts[0].points == tuple(revised)

    unsub()
    assert provider.has_subscribers(target_registry_id)
    other_unsub()
    assert not provider.has_subscribers(target_registry_id)
    assert provider.subscription_events == [
        ("started", target_registry_id),
        ("ended", target_registry_id),
    ]

    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    assert len(forecasts) == 1


async def test_subscription_outlasts_target(
    hass: HomeAssistant, provider: MockProvider, target_registry_id: str
) -> None:
    """Test a subscriber gets None without a forecast and the next forecast again."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    unsub = async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    provider.async_remove_target(target_registry_id)

    assert forecasts == [None]
    assert not provider.has_subscribers(target_registry_id)
    assert async_get_providers(hass, SENSOR_ENTITY_ID) == []

    provider.async_add_target(target_registry_id)
    provider.async_set_forecast(target_registry_id, POINTS, "°C")

    assert forecasts[1:] == [
        async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)
    ]
    assert provider.has_subscribers(target_registry_id)
    unsub()
    assert provider.subscription_events == [
        ("started", target_registry_id),
        ("ended", target_registry_id),
        ("started", target_registry_id),
        ("ended", target_registry_id),
    ]


async def test_subscribe_before_forecast(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    other_provider: MockProvider,
) -> None:
    """Test subscribing to a sensor or a provider that has no forecast yet."""
    registry_id = entity_registry.entities[SENSOR_ENTITY_ID].id
    forecasts: list[Forecast[ForecastPoint] | None] = []
    other_forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)
    async_subscribe(
        hass,
        SENSOR_ENTITY_ID,
        other_forecasts.append,
        provider=OTHER_PROVIDER_ENTITY_ID,
    )

    provider.async_add_target(registry_id)
    provider.async_set_forecast(registry_id, POINTS, "°C")

    assert forecasts == [async_get_forecast(hass, SENSOR_ENTITY_ID, start_time=START)]
    assert forecasts[0].provider == PROVIDER_ENTITY_ID
    assert other_forecasts == []

    other_provider.async_add_target(registry_id)
    other_provider.async_set_forecast(registry_id, POINTS, "°C")

    assert [forecast.provider for forecast in other_forecasts] == [
        OTHER_PROVIDER_ENTITY_ID
    ]
    assert len(forecasts) == 1


async def test_subscription_follows_primary(
    hass: HomeAssistant,
    provider: MockProvider,
    other_provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test a subscriber without a provider gets the forecast of the primary one."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    other_provider.async_add_target(target_registry_id, primary=True)
    other_provider.async_set_forecast(target_registry_id, POINTS, "°C")

    assert [forecast.provider for forecast in forecasts] == [OTHER_PROVIDER_ENTITY_ID]
    assert not provider.has_subscribers(target_registry_id)
    assert other_provider.has_subscribers(target_registry_id)

    other_provider.async_remove_target(target_registry_id)

    assert [forecast.provider for forecast in forecasts] == [
        OTHER_PROVIDER_ENTITY_ID,
        PROVIDER_ENTITY_ID,
    ]
    assert provider.has_subscribers(target_registry_id)


async def test_subscription_gets_unit_change(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test a subscriber gets the series again when the unit of the sensor changes."""
    provider.async_set_forecast(
        target_registry_id, make_points(NOW, [0.0, 100.0, None]), "°C"
    )
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    entity_registry.async_update_entity_options(
        SENSOR_ENTITY_ID, SENSOR_DOMAIN, {"unit_of_measurement": "°F"}
    )
    await hass.async_block_till_done()

    assert [forecast.points for forecast in forecasts] == [
        tuple(make_points(NOW, [32.0, 212.0, None]))
    ]


async def test_subscription_gets_none_on_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test a subscriber gets None when the provider is removed."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    await hass.config_entries.async_unload(config_entry.entry_id)

    assert forecasts == [None]
    assert provider.target_registry_ids == frozenset()


async def test_subscription_gets_none_on_target_renamed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test a rename leaves the old entity id without a forecast."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    entity_registry.async_update_entity(
        SENSOR_ENTITY_ID, new_entity_id="sensor.renamed"
    )
    await hass.async_block_till_done()

    assert forecasts == [None]
    assert async_get_forecast(hass, "sensor.renamed").entity_id == "sensor.renamed"


async def test_series_dropped_on_target_registry_removal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    provider: MockProvider,
    target_registry_id: str,
) -> None:
    """Test removing the sensor from the registry drops its series."""
    provider.async_set_forecast(target_registry_id, POINTS, "°C")
    forecasts: list[Forecast[ForecastPoint] | None] = []
    async_subscribe(hass, SENSOR_ENTITY_ID, forecasts.append)

    entity_registry.async_remove(SENSOR_ENTITY_ID)
    await hass.async_block_till_done()

    assert forecasts == [None]
    assert provider.target_registry_ids == frozenset()
