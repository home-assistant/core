"""Test the solar surplus sensors of the ENGIE Belgium integration."""

from datetime import datetime, timedelta
from functools import partial
from unittest.mock import MagicMock, patch

from aioengiebelgium import (
    EngieBeAuthenticationError,
    EngieBeCommunicationError,
    FeatureFlag,
    FeatureFlagKey,
    SolarSurplusForecasts,
    bare_ean,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.engie_be.const import (
    BRUSSELS_TIME_ZONE,
    DOMAIN,
    RELATIONS_SCAN_INTERVAL,
    SOLAR_SURPLUS_SCAN_INTERVAL,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import (
    BAN,
    OFFTAKE_INJECTION_EAN,
    OFFTAKE_ONLY_EAN,
    advance_time,
    build_service_points,
    build_solar_forecasts,
    get_entity_id,
    get_state,
    setup_entry,
)

KEYS = (
    "solar_surplus_forecast",
    "solar_surplus_current_hour",
    "solar_surplus_next_hour",
    "solar_surplus_today_total",
    "solar_surplus_today_peak",
)
UNIQUE_IDS = tuple(f"{BAN}_{OFFTAKE_INJECTION_EAN}_{key}" for key in KEYS)


def _set_enabled(client: MagicMock, enabled: bool) -> None:
    """Turn the solar surplus feature flag on or off."""
    client.async_get_feature_flag.side_effect = lambda _ban, flag: FeatureFlag(
        value=enabled and flag is FeatureFlagKey.SOLAR_SURPLUS_SHOWN_DASHBOARD
    )


@pytest.fixture
def solar_client(mock_engie_client: MagicMock) -> MagicMock:
    """Return a client of a household with solar surplus forecasts."""
    client = mock_engie_client.return_value
    _set_enabled(client, True)
    client.async_get_solar_surplus_forecasts.return_value = build_solar_forecasts()
    return client


def _registered(entity_registry: er.EntityRegistry) -> int:
    """Return the number of registered solar surplus sensors."""
    return sum(
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        is not None
        for unique_id in UNIQUE_IDS
    )


def _states(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> list[str]:
    """Return the states of the solar surplus sensors."""
    return [
        get_state(hass, entity_registry, Platform.SENSOR, unique_id).state
        for unique_id in UNIQUE_IDS
    ]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors are created on the electricity meter only."""
    await setup_entry(hass, mock_config_entry)

    for unique_id in UNIQUE_IDS:
        entity_id = get_entity_id(entity_registry, Platform.SENSOR, unique_id)
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry == snapshot(name=f"{unique_id}-entry")
        assert hass.states.get(entity_id) == snapshot(name=f"{unique_id}-state")
    solar_client.async_get_solar_surplus_forecasts.assert_called_once_with(
        BAN, OFFTAKE_INJECTION_EAN
    )


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        pytest.param(
            (0.2, None, 1.25),
            ["0.2", STATE_UNKNOWN, "1.45", "1.25"],
            id="one_hour_missing",
        ),
        pytest.param(
            (None, None),
            [STATE_UNKNOWN] * 4,
            id="all_hours_missing",
        ),
    ],
)
async def test_solar_surplus_missing_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    values: tuple[float | None, ...],
    expected: list[str],
) -> None:
    """Test hours without a value are left out of the total and peak."""
    solar_client.async_get_solar_surplus_forecasts.return_value = build_solar_forecasts(
        values=values, start=datetime(2026, 10, 3, 14, tzinfo=BRUSSELS_TIME_ZONE)
    )
    await setup_entry(hass, mock_config_entry)

    assert _states(hass, entity_registry)[1:] == expected


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_hourly_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the hourly sensors move to the next slot on the full hour."""
    freezer.tick(timedelta(minutes=30))
    await setup_entry(hass, mock_config_entry)
    assert _states(hass, entity_registry)[1:3] == ["0.5", "1.25"]

    await advance_time(hass, freezer, timedelta(minutes=30))

    assert _states(hass, entity_registry)[1:3] == ["1.25", "0.75"]
    assert solar_client.async_get_solar_surplus_forecasts.call_count == 1


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    "forecasts",
    [
        pytest.param(SolarSurplusForecasts(), id="empty"),
        pytest.param(build_solar_forecasts(level="no_data"), id="no_data"),
    ],
)
async def test_solar_surplus_added_once_meter_has_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    forecasts: SolarSurplusForecasts,
) -> None:
    """Test the sensors appear once ENGIE has solar data for the meter."""
    solar_client.async_get_solar_surplus_forecasts.return_value = forecasts
    await setup_entry(hass, mock_config_entry)
    assert _registered(entity_registry) == 0

    solar_client.async_get_solar_surplus_forecasts.return_value = (
        build_solar_forecasts()
    )
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)

    assert _registered(entity_registry) == len(KEYS)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_keeps_sensors_without_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test existing sensors show unknown when the forecast has no data."""
    await setup_entry(hass, mock_config_entry)

    solar_client.async_get_solar_surplus_forecasts.return_value = (
        SolarSurplusForecasts()
    )
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)

    assert _states(hass, entity_registry) == [STATE_UNKNOWN] * len(KEYS)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_disabled_and_enabled_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensors follow the feature flag."""
    await setup_entry(hass, mock_config_entry)
    assert _registered(entity_registry) == len(KEYS)

    _set_enabled(solar_client, False)
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)
    assert _registered(entity_registry) == 0

    _set_enabled(solar_client, True)
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)
    assert _registered(entity_registry) == len(KEYS)


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    "service_points_error",
    [
        pytest.param(None, id="meters_known"),
        pytest.param(EngieBeCommunicationError("boom"), id="meter_list_failed"),
    ],
)
async def test_solar_surplus_stale_sensors_removed_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    service_points_error: Exception | None,
) -> None:
    """Test sensors left from a previous run are removed when disabled."""
    service_points = mock_engie_client.return_value.async_get_service_points
    service_points.side_effect = service_points_error or service_points.side_effect
    mock_config_entry.add_to_hass(hass)
    for unique_id in UNIQUE_IDS:
        entity_registry.async_get_or_create(
            Platform.SENSOR, DOMAIN, unique_id, config_entry=mock_config_entry
        )

    await setup_entry(hass, mock_config_entry)

    assert _registered(entity_registry) == 0
    mock_engie_client.return_value.async_get_solar_surplus_forecasts.assert_not_called()


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    ("failing_method", "error", "forecast_logs"),
    [
        pytest.param(
            "async_get_feature_flag",
            EngieBeCommunicationError("boom"),
            0,
            id="feature_flag",
        ),
        pytest.param(
            "async_get_solar_surplus_forecasts",
            EngieBeCommunicationError("boom"),
            2,
            id="forecasts",
        ),
        pytest.param(
            "async_get_solar_surplus_forecasts",
            RuntimeError("boom"),
            0,
            id="unexpected_error",
        ),
    ],
)
async def test_solar_surplus_fetch_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    failing_method: str,
    error: Exception,
    forecast_logs: int,
) -> None:
    """Test a failed fetch makes the sensors unavailable until it succeeds."""
    await setup_entry(hass, mock_config_entry)
    method = getattr(solar_client, failing_method)
    working = method.side_effect

    method.side_effect = error
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)
    assert _states(hass, entity_registry) == [STATE_UNAVAILABLE] * len(KEYS)

    method.side_effect = working
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)

    assert STATE_UNAVAILABLE not in _states(hass, entity_registry)
    assert caplog.text.count("Solar surplus forecast for") == forecast_logs


@pytest.mark.usefixtures("frozen_afternoon", "mock_engie_client")
async def test_solar_surplus_removal_keeps_other_entries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test turning the feature off keeps the sensors of another config entry."""
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other-account")
    other_entry.add_to_hass(hass)
    for unique_id in UNIQUE_IDS:
        entity_registry.async_get_or_create(
            Platform.SENSOR, DOMAIN, unique_id, config_entry=other_entry
        )

    await setup_entry(hass, mock_config_entry)

    assert _registered(entity_registry) == len(KEYS)


@pytest.mark.usefixtures("frozen_afternoon")
@pytest.mark.parametrize(
    "failing_method",
    [
        pytest.param("async_get_feature_flag", id="feature_flag"),
        pytest.param("async_get_solar_surplus_forecasts", id="forecasts"),
    ],
)
async def test_solar_surplus_auth_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    failing_method: str,
) -> None:
    """Test an authentication error starts a reauth flow."""
    await setup_entry(hass, mock_config_entry)

    getattr(solar_client, failing_method).side_effect = EngieBeAuthenticationError(
        "expired"
    )
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_meter_removed_and_returned(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensors follow their meter."""
    await setup_entry(hass, mock_config_entry)

    solar_client.async_get_service_points.side_effect = None
    solar_client.async_get_service_points.return_value = build_service_points(
        BAN, OFFTAKE_ONLY_EAN
    )
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)
    assert _registered(entity_registry) == 0

    solar_client.async_get_service_points.return_value = build_service_points(BAN)
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert _registered(entity_registry) == len(KEYS)


@pytest.mark.usefixtures("frozen_afternoon")
@patch(
    "homeassistant.components.engie_be.coordinator.SOLAR_SURPLUS_SCAN_INTERVAL",
    timedelta(days=1),
)
async def test_solar_surplus_new_meter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a meter added after setup gets its sensors without a solar poll."""
    solar_client.async_get_service_points.side_effect = None
    solar_client.async_get_service_points.return_value = build_service_points(
        BAN, OFFTAKE_ONLY_EAN
    )
    await setup_entry(hass, mock_config_entry)
    assert _registered(entity_registry) == 0

    solar_client.async_get_service_points.return_value = build_service_points(BAN)
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert _registered(entity_registry) == len(KEYS)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_one_meter_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing meter leaves the sensors of the other meter available."""
    solar_client.async_get_service_points.side_effect = partial(
        build_service_points, divisions={bare_ean(OFFTAKE_ONLY_EAN): "ELECTRICITY"}
    )
    await setup_entry(hass, mock_config_entry)

    def _forecasts(_ban: str, ean: str) -> SolarSurplusForecasts:
        if ean == OFFTAKE_ONLY_EAN:
            raise EngieBeCommunicationError("boom")
        return build_solar_forecasts()

    solar_client.async_get_solar_surplus_forecasts.side_effect = _forecasts
    await advance_time(hass, freezer, SOLAR_SURPLUS_SCAN_INTERVAL)

    failing = get_state(
        hass,
        entity_registry,
        Platform.SENSOR,
        f"{BAN}_{OFFTAKE_ONLY_EAN}_solar_surplus_forecast",
    )
    assert failing.state == STATE_UNAVAILABLE
    assert STATE_UNAVAILABLE not in _states(hass, entity_registry)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_day_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the day sensors move to the next day at midnight in Brussels."""
    tomorrow = build_solar_forecasts(
        level="high_surplus",
        values=(2.0, 3.0),
        start=datetime(2026, 10, 4, 13, tzinfo=BRUSSELS_TIME_ZONE),
    )
    solar_client.async_get_solar_surplus_forecasts.return_value = SolarSurplusForecasts(
        forecasts=build_solar_forecasts().forecasts + tomorrow.forecasts
    )
    await setup_entry(hass, mock_config_entry)
    states = _states(hass, entity_registry)
    assert [states[0], *states[3:]] == ["low_surplus", "2.7", "1.25"]

    await advance_time(hass, freezer, timedelta(hours=10))

    states = _states(hass, entity_registry)
    assert [states[0], *states[3:]] == ["high_surplus", "5.0", "3.0"]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_solar_surplus_meter_without_division(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solar_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the price data identifies an electricity meter without a division."""
    solar_client.async_get_service_points.side_effect = partial(
        build_service_points,
        divisions=dict.fromkeys(
            (bare_ean(OFFTAKE_ONLY_EAN), bare_ean(OFFTAKE_INJECTION_EAN))
        ),
    )
    await setup_entry(hass, mock_config_entry)

    assert _registered(entity_registry) == len(KEYS)
    solar_client.async_get_solar_surplus_forecasts.assert_called_once_with(
        BAN, OFFTAKE_INJECTION_EAN
    )
