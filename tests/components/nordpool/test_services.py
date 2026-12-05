"""Test services in Nord Pool."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from pynordpool import (
    API,
    NordPoolAuthenticationError,
    NordPoolEmptyResponseError,
    NordPoolError,
)
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.nordpool.const import DOMAIN
from homeassistant.components.nordpool.services import (
    ATTR_AREAS,
    ATTR_CONFIG_ENTRY,
    ATTR_CURRENCY,
    ATTR_DURATION_MINUTES,
    ATTR_RESOLUTION,
    ATTR_WINDOW_END,
    ATTR_WINDOW_START,
    SERVICE_GET_CHEAPEST_PERIOD,
    SERVICE_GET_PRICE_INDICES_FOR_DATE,
    SERVICE_GET_PRICES_FOR_DATE,
)
from homeassistant.const import ATTR_DATE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from tests.common import MockConfigEntry, async_load_json_object_fixture
from tests.test_util.aiohttp import AiohttpClientMocker

TEST_SERVICE_DATA = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "EUR",
}
TEST_SERVICE_DATA2 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "se3",
    ATTR_CURRENCY: "eur",
}
TEST_SERVICE_DATA3 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: ["SE3", "SE4"],
    ATTR_CURRENCY: "EUR",
}
TEST_SERVICE_DATA_USE_DEFAULTS = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
}
TEST_SERVICE_INDICES_DATA_60 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "SEK",
    ATTR_RESOLUTION: 60,
}
TEST_SERVICE_INDICES_DATA_15 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "SEK",
    ATTR_RESOLUTION: 15,
}
TEST_SERVICE_CHEAPEST_PERIOD = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "SEK",
    ATTR_DURATION_MINUTES: 60,
}

UTC_17 = datetime(2025, 10, 1, 17, tzinfo=UTC)


def _entries(
    start: datetime, minutes: int, prices_per_mwh: list[float | None]
) -> list[SimpleNamespace]:
    """Build synthetic price entries for SE3 from a start time."""
    return [
        SimpleNamespace(
            start=start + timedelta(minutes=index * minutes),
            end=start + timedelta(minutes=(index + 1) * minutes),
            entry={"SE3": price},
        )
        for index, price in enumerate(prices_per_mwh)
    ]


def _api_result(day: Any) -> Any:
    """Return an exception unchanged, or wrap price entries as an API result."""
    if isinstance(day, Exception) or (
        isinstance(day, type) and issubclass(day, Exception)
    ):
        return day
    return SimpleNamespace(entries=day)


async def _call_cheapest(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    days: list[Any],
    **overrides: Any,
) -> tuple[Any, Any]:
    """Call the action with one mocked API result per requested day."""
    service_data = {
        **TEST_SERVICE_CHEAPEST_PERIOD,
        ATTR_CONFIG_ENTRY: entry.entry_id,
        **overrides,
    }
    with patch(
        "homeassistant.components.nordpool.coordinator.NordPoolClient.async_get_delivery_period",
        side_effect=[_api_result(day) for day in days],
    ) as mock_call:
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_CHEAPEST_PERIOD,
            service_data,
            blocking=True,
            return_response=True,
        )
    return response, mock_call


@pytest.mark.parametrize(
    "test_config",
    [
        (TEST_SERVICE_DATA),
        (TEST_SERVICE_DATA2),
        (TEST_SERVICE_DATA3),
    ],
    ids=[
        "single_area_uppercase_currency_uppercase",
        "single_area_lowercase_currency_lowercase",
        "multiple_areas_uppercase_currency_uppercase",
    ],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
    test_config: dict[str, Any],
) -> None:
    """Test get_prices_for_date service call."""

    service_data = test_config.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response == snapshot


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_use_defaults(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get_prices_for_date service call using default values."""

    service_data = TEST_SERVICE_DATA_USE_DEFAULTS.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert "SE3" in response


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (NordPoolAuthenticationError, "authentication_error"),
        (NordPoolError, "connection_error"),
        (TimeoutError, "connection_error"),
    ],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_failures(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    error: Exception,
    key: str,
) -> None:
    """Test get_prices_for_date service call when it fails."""
    service_data = TEST_SERVICE_DATA.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id

    with (
        patch(
            "homeassistant.components.nordpool.coordinator.NordPoolClient.async_get_delivery_period",
            side_effect=error,
        ),
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == key


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_empty_response_returns_empty_list(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get_prices_for_date service call return empty list for empty response."""
    service_data = TEST_SERVICE_DATA.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id

    with (
        patch(
            "homeassistant.components.nordpool.coordinator.NordPoolClient.async_get_delivery_period",
            side_effect=NordPoolEmptyResponseError,
        ),
    ):
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert response == snapshot


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_config_entry_bad_state(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Test get_prices_for_date service call when config entry bad state."""

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            TEST_SERVICE_DATA,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "service_config_entry_not_found"

    service_data = TEST_SERVICE_DATA.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    await hass.config_entries.async_unload(load_int.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "service_config_entry_not_loaded"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_for_price_indices(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test get_price_indices_for_date service call."""

    fixture_60 = await async_load_json_object_fixture(hass, "indices_60.json", DOMAIN)
    fixture_15 = await async_load_json_object_fixture(hass, "indices_15.json", DOMAIN)

    aioclient_mock.request(
        "GET",
        url=API + "/DayAheadPriceIndices",
        params={
            "date": "2025-10-01",
            "market": "DayAhead",
            "indexNames": "SE3",
            "currency": "SEK",
            "resolutionInMinutes": "60",
        },
        json=fixture_60,
    )

    aioclient_mock.request(
        "GET",
        url=API + "/DayAheadPriceIndices",
        params={
            "date": "2025-10-01",
            "market": "DayAhead",
            "indexNames": "SE3",
            "currency": "SEK",
            "resolutionInMinutes": "15",
        },
        json=fixture_15,
    )

    service_data = TEST_SERVICE_INDICES_DATA_60.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICE_INDICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response == snapshot(name="get_price_indices_for_date_60")

    service_data = TEST_SERVICE_INDICES_DATA_15.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICE_INDICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response == snapshot(name="get_price_indices_for_date_15")


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_get_cheapest_period_ac1(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Test AC1: hourly prices 3, 1, 1, 4 SEK/kWh and a 2 hour duration."""
    entries = _entries(UTC_17, 60, [3000, 1000, 1000, 4000])

    response, _ = await _call_cheapest(hass, load_int, [entries], duration_minutes=120)

    assert response["area"] == "SE3"
    assert response["start"] == "2025-10-01T18:00:00+00:00"
    assert response["end"] == "2025-10-01T20:00:00+00:00"
    assert response["average_price"] == pytest.approx(1.0)
    assert response["unit"] == "SEK/kWh"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_get_cheapest_period_service(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    load_json: list[dict[str, Any]],
) -> None:
    """Test cheapest period service returns the expected period."""

    aioclient_mock.request(
        "GET",
        url=API + "/DayAheadPrices",
        params={
            "date": "2025-10-01",
            "market": "DayAhead",
            "deliveryArea": "SE3",
            "currency": "SEK",
        },
        json=load_json[0],
    )

    service_data = TEST_SERVICE_CHEAPEST_PERIOD.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_CHEAPEST_PERIOD,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response["area"] == "SE3"
    assert response["unit"] == "SEK/kWh"
    assert response["start"] == "2025-10-01T01:15:00+00:00"
    assert response["end"] == "2025-10-01T02:15:00+00:00"
    assert response["average_price"] == pytest.approx(0.442015)


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (NordPoolAuthenticationError, "authentication_error"),
        (NordPoolError, "connection_error"),
        (TimeoutError, "connection_error"),
        (NordPoolEmptyResponseError, "no_cheapest_period"),
    ],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_get_cheapest_period_failures(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    error: type[Exception],
    key: str,
) -> None:
    """Test cheapest period service maps API failures to service errors."""
    service_data = TEST_SERVICE_CHEAPEST_PERIOD.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id

    with (
        patch(
            "homeassistant.components.nordpool.coordinator.NordPoolClient.async_get_delivery_period",
            side_effect=error,
        ),
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_CHEAPEST_PERIOD,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == key


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_get_cheapest_period_duration_too_long(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    load_json: list[dict[str, Any]],
) -> None:
    """Test a duration longer than the available prices is rejected."""
    aioclient_mock.request(
        "GET",
        url=API + "/DayAheadPrices",
        params={
            "date": "2025-10-01",
            "market": "DayAhead",
            "deliveryArea": "SE3",
            "currency": "SEK",
        },
        json=load_json[0],
    )

    service_data = TEST_SERVICE_CHEAPEST_PERIOD.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    service_data[ATTR_DURATION_MINUTES] = 2000

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_CHEAPEST_PERIOD,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "no_cheapest_period"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_get_cheapest_period_requires_single_area(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Test that more than one area is rejected."""
    service_data = TEST_SERVICE_CHEAPEST_PERIOD.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    service_data[ATTR_AREAS] = ["SE3", "SE4"]

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_CHEAPEST_PERIOD,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "single_area_required"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_window_excludes_cheapest_slot(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """AC3: entries outside the window are never used."""
    entries = _entries(UTC_17, 60, [3000, 1000, 1000, 4000])

    response, _ = await _call_cheapest(
        hass,
        load_int,
        [entries],
        duration_minutes=120,
        **{
            ATTR_WINDOW_START: "2025-10-01T19:00:00+00:00",
            ATTR_WINDOW_END: "2025-10-01T21:00:00+00:00",
        },
    )

    assert response["start"] == "2025-10-01T19:00:00+00:00"
    assert response["end"] == "2025-10-01T21:00:00+00:00"
    assert response["average_price"] == pytest.approx(2.5)


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_window_across_midnight(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """A window crossing Oslo midnight fetches both delivery days."""
    day1 = _entries(datetime(2025, 10, 1, 20, tzinfo=UTC), 60, [5000, 1000])
    day2 = _entries(datetime(2025, 10, 1, 22, tzinfo=UTC), 60, [1000, 5000, 5000, 5000])

    response, mock_call = await _call_cheapest(
        hass,
        load_int,
        [day1, day2],
        duration_minutes=120,
        **{
            ATTR_WINDOW_START: "2025-10-01T22:00:00+02:00",
            ATTR_WINDOW_END: "2025-10-02T02:00:00+02:00",
        },
    )

    assert [call.args[0].date() for call in mock_call.call_args_list] == [
        date(2025, 10, 1),
        date(2025, 10, 2),
    ]
    assert response["start"] == "2025-10-01T21:00:00+00:00"
    assert response["end"] == "2025-10-01T23:00:00+00:00"
    assert response["average_price"] == pytest.approx(1.0)


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_daylight_saving_fall_back(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Elapsed time is used across the repeated local hour."""
    entries = _entries(
        datetime(2026, 10, 24, 22, tzinfo=UTC),
        60,
        [5000, 5000, 1000, 1000, 5000, 5000, 5000],
    )

    response, _ = await _call_cheapest(
        hass,
        load_int,
        [entries],
        duration_minutes=120,
        **{
            ATTR_WINDOW_START: "2026-10-25T00:00:00+02:00",
            ATTR_WINDOW_END: "2026-10-25T06:00:00+01:00",
        },
    )

    assert response["start"] == "2026-10-25T00:00:00+00:00"
    assert response["end"] == "2026-10-25T02:00:00+00:00"
    assert response["average_price"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    "window",
    [
        {ATTR_WINDOW_START: "2025-10-01T17:00:00+00:00"},
        {ATTR_WINDOW_END: "2025-10-01T21:00:00+00:00"},
        {
            ATTR_WINDOW_START: "2025-10-01T21:00:00+00:00",
            ATTR_WINDOW_END: "2025-10-01T21:00:00+00:00",
        },
        {
            ATTR_WINDOW_START: "2025-10-01T21:00:00+00:00",
            ATTR_WINDOW_END: "2025-10-01T17:00:00+00:00",
        },
        {
            ATTR_WINDOW_START: "2025-10-01T00:00:00+00:00",
            ATTR_WINDOW_END: "2025-10-04T00:00:00+00:00",
        },
    ],
    ids=["only-start", "only-end", "empty", "reversed", "too-long"],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_invalid_window(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    window: dict[str, str],
) -> None:
    """An unusable window is rejected before any API call."""
    with pytest.raises(ServiceValidationError) as err:
        await _call_cheapest(hass, load_int, [], **window)
    assert err.value.translation_key == "invalid_window"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_gap_is_never_crossed(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """AC4: a missing price leaves a gap, and no period spans it."""
    response, _ = await _call_cheapest(
        hass,
        load_int,
        [_entries(UTC_17, 60, [3000, None, 1000, 4000])],
        duration_minutes=120,
    )
    assert response["start"] == "2025-10-01T19:00:00+00:00"
    assert response["average_price"] == pytest.approx(2.5)

    with pytest.raises(ServiceValidationError) as err:
        await _call_cheapest(
            hass,
            load_int,
            [_entries(UTC_17, 60, [3000, None, 4000])],
            duration_minutes=120,
        )
    assert err.value.translation_key == "no_cheapest_period"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_overlap_and_duplicates(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Identical entries are merged. True overlaps are rejected."""
    entries = _entries(UTC_17, 60, [3000, 1000, 1000, 4000])

    response, _ = await _call_cheapest(
        hass, load_int, [entries + entries], duration_minutes=120
    )
    assert response["average_price"] == pytest.approx(1.0)

    overlapping = [
        SimpleNamespace(
            start=UTC_17, end=UTC_17 + timedelta(hours=1), entry={"SE3": 1000}
        ),
        SimpleNamespace(
            start=UTC_17 + timedelta(minutes=30),
            end=UTC_17 + timedelta(minutes=90),
            entry={"SE3": 1000},
        ),
    ]
    with pytest.raises(ServiceValidationError) as err:
        await _call_cheapest(hass, load_int, [overlapping], duration_minutes=60)
    assert err.value.translation_key == "no_cheapest_period"


@pytest.mark.parametrize(
    ("minutes", "prices", "duration", "expected_start"),
    [
        (60, [3000, 1000, 1000, 4000], 120, "2025-10-01T18:00:00+00:00"),
        (15, [4000, 1000, 1000, 3000], 30, "2025-10-01T17:15:00+00:00"),
        (30, [4000, 1000, 1000, 3000], 60, "2025-10-01T17:30:00+00:00"),
    ],
    ids=["hourly", "quarter-hour", "half-hour"],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_interval_resolutions(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    minutes: int,
    prices: list[float],
    duration: int,
    expected_start: str,
) -> None:
    """AC5 and QS1: hourly, 15 and 30 minute data work unchanged."""
    response, _ = await _call_cheapest(
        hass,
        load_int,
        [_entries(UTC_17, minutes, prices)],
        duration_minutes=duration,
    )
    assert response["start"] == expected_start
    assert response["average_price"] == pytest.approx(1.0)


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_duration_not_multiple_of_interval(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """A duration that needs a split interval is rejected, not rounded."""
    with pytest.raises(ServiceValidationError) as err:
        await _call_cheapest(
            hass,
            load_int,
            [_entries(UTC_17, 60, [3000, 1000, 1000, 4000])],
            duration_minutes=90,
        )
    assert err.value.translation_key == "no_cheapest_period"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_naive_window_uses_ha_time_zone(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """A window without a time zone behaves like the same instant in the HA zone."""
    zone = dt_util.get_default_time_zone()
    start = dt_util.as_utc(datetime(2025, 10, 1, 17))
    entries = _entries(start, 60, [3000, 1000, 1000, 4000])

    naive, _ = await _call_cheapest(
        hass,
        load_int,
        [entries],
        duration_minutes=120,
        **{
            ATTR_WINDOW_START: "2025-10-01T17:00:00",
            ATTR_WINDOW_END: "2025-10-01T21:00:00",
        },
    )
    aware, _ = await _call_cheapest(
        hass,
        load_int,
        [entries],
        duration_minutes=120,
        **{
            ATTR_WINDOW_START: datetime(2025, 10, 1, 17, tzinfo=zone).isoformat(),
            ATTR_WINDOW_END: datetime(2025, 10, 1, 21, tzinfo=zone).isoformat(),
        },
    )

    assert naive == aware
