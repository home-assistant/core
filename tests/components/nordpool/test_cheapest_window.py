"""Tests for the cheapest window extension of the Nord Pool integration."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import probatio
from pynordpool import DeliveryPeriodEntry
import pytest

from homeassistant.components.nordpool.cheapest_window import (
    ATTR_CONFIG_ENTRY,
    ATTR_DURATION,
    ATTR_HORIZON,
    SERVICE_GET_CHEAPEST_WINDOW,
    find_cheapest_window,
)
from homeassistant.components.nordpool.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from tests.common import MockConfigEntry

CHEAPEST_WINDOW_SE3 = "sensor.nord_pool_se3_cheapest_window"
CHEAPEST_WINDOW_SE4 = "sensor.nord_pool_se4_cheapest_window"


async def submit_request(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    duration: int,
    horizon: int,
) -> dict[str, Any]:
    """Submit a cheapest window request."""
    response: dict[str, Any] | None = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_CHEAPEST_WINDOW,
        {
            ATTR_CONFIG_ENTRY: entry.entry_id,
            ATTR_DURATION: duration,
            ATTR_HORIZON: horizon,
        },
        blocking=True,
        return_response=True,
    )
    assert response is not None
    return response


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_request_updates_sensor(
    hass: HomeAssistant, load_int: MockConfigEntry
) -> None:
    """Test a request is carried through to the sensor of each area."""
    response = await submit_request(hass, load_int, 3, 12)
    await hass.async_block_till_done()

    assert response["SE3"] == {
        "average_price": pytest.approx(0.7249825),
        "currency": "SEK",
        "start": "2025-10-01T23:30:00+00:00",
        "end": "2025-10-02T02:30:00+00:00",
        "search_start": "2025-10-01T18:00:00+00:00",
        "search_end": "2025-10-02T06:00:00+00:00",
    }
    # Each area uses its own prices.
    assert response["SE4"]["average_price"] == pytest.approx(0.8224366666666667)

    state = hass.states.get(CHEAPEST_WINDOW_SE3)
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "SEK/kWh"
    assert float(state.state) == pytest.approx(response["SE3"]["average_price"])
    assert state.attributes["start"] == "2025-10-01T23:30:00+00:00"
    assert state.attributes["end"] == "2025-10-02T02:30:00+00:00"
    assert state.attributes["search_start"] == "2025-10-01T18:00:00+00:00"
    assert state.attributes["search_end"] == "2025-10-02T06:00:00+00:00"

    state_se4 = hass.states.get(CHEAPEST_WINDOW_SE4)
    assert state_se4 is not None
    assert float(state_se4.state) == pytest.approx(response["SE4"]["average_price"])


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_request_updates_when_price_coverage_becomes_available(
    hass: HomeAssistant, load_int: MockConfigEntry
) -> None:
    """Test a stored request updates when complete prices become available."""
    coordinator = load_int.runtime_data
    complete_data = coordinator.data
    coordinator.async_set_updated_data(
        replace(
            complete_data,
            entries={
                day: data
                for day, data in complete_data.entries.items()
                if day != date(2025, 10, 2)
            },
        )
    )
    state = hass.states.get(CHEAPEST_WINDOW_SE3)

    assert state is not None
    assert state.state == STATE_UNKNOWN

    response = await submit_request(hass, load_int, 3, 12)
    await hass.async_block_till_done()

    assert response["SE3"] is None
    state = hass.states.get(CHEAPEST_WINDOW_SE3)
    assert state is not None
    assert state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)

    coordinator.async_set_updated_data(complete_data)
    await hass.async_block_till_done()

    state = hass.states.get(CHEAPEST_WINDOW_SE3)
    assert state is not None
    assert float(state.state) == pytest.approx(0.7249825)
    assert state.attributes["start"] == "2025-10-01T23:30:00+00:00"
    assert state.attributes["end"] == "2025-10-02T02:30:00+00:00"
    assert state.attributes["search_start"] == "2025-10-01T18:00:00+00:00"
    assert state.attributes["search_end"] == "2025-10-02T06:00:00+00:00"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_new_request_replaces_previous(
    hass: HomeAssistant, load_int: MockConfigEntry
) -> None:
    """Test a new request replaces the previous one."""
    await submit_request(hass, load_int, 3, 12)
    first = hass.states.get(CHEAPEST_WINDOW_SE3)
    assert first is not None
    assert first.attributes["start"] == "2025-10-01T23:30:00+00:00"

    await submit_request(hass, load_int, 1, 1)
    await hass.async_block_till_done()

    state = hass.states.get(CHEAPEST_WINDOW_SE3)
    assert state is not None
    assert float(state.state) == pytest.approx(1.4272375)
    assert state.attributes["start"] == "2025-10-01T18:00:00+00:00"
    assert state.attributes["end"] == "2025-10-01T19:00:00+00:00"
    assert state.attributes["search_start"] == "2025-10-01T18:00:00+00:00"
    assert state.attributes["search_end"] == "2025-10-01T19:00:00+00:00"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_window_spans_delivery_periods(
    hass: HomeAssistant, load_int: MockConfigEntry
) -> None:
    """Test the cheapest window spans prices of consecutive delivery periods."""
    response = await submit_request(hass, load_int, 6, 12)

    start = datetime.fromisoformat(response["SE3"]["start"])
    end = datetime.fromisoformat(response["SE3"]["end"])

    # Nord Pool delivery periods end and start at midnight in Europe/Oslo.
    assert start < datetime(2025, 10, 1, 22, 0, tzinfo=UTC) < end
    assert end - start == timedelta(hours=6)


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_request_longer_than_horizon(
    hass: HomeAssistant, load_int: MockConfigEntry
) -> None:
    """Test a window that does not fit the search horizon is rejected."""
    with pytest.raises(ServiceValidationError) as err:
        await submit_request(hass, load_int, 5, 3)

    assert err.value.translation_key == "window_longer_than_horizon"

    state = hass.states.get(CHEAPEST_WINDOW_SE3)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("duration", "horizon"),
    [(0, 12), (25, 24), (3, 0), (3, 25)],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_request_out_of_range(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    duration: int,
    horizon: int,
) -> None:
    """Test durations and horizons outside the supported range are rejected."""
    with pytest.raises(probatio.Invalid):
        await submit_request(hass, load_int, duration, horizon)


def test_cheapest_window_requires_full_coverage() -> None:
    """Test no window is returned when prices do not cover the search interval."""
    search_start = datetime(2025, 10, 1, 12, 0, tzinfo=UTC)
    entries = [
        DeliveryPeriodEntry(
            start=search_start,
            end=search_start + timedelta(hours=1),
            entry={"SE3": 500.0},
        )
    ]

    assert (
        find_cheapest_window(
            entries,
            "SE3",
            search_start,
            search_start + timedelta(hours=2),
            timedelta(hours=1),
        )
        is None
    )


@pytest.mark.parametrize(
    ("search_start", "search_end", "prices", "expected_start"),
    [
        pytest.param(
            datetime(2025, 10, 25, 22, 0, tzinfo=UTC),
            datetime(2025, 10, 26, 23, 0, tzinfo=UTC),
            [1000.0] * 8 + [100.0] * 4 + [300.0] * 4 + [1000.0] * 84,
            datetime(2025, 10, 26, 0, 0, tzinfo=UTC),
            id="autumn_repeated_hour",
        ),
        pytest.param(
            datetime(2025, 10, 25, 22, 0, tzinfo=UTC),
            datetime(2025, 10, 26, 23, 0, tzinfo=UTC),
            [1000.0] * 92 + [100.0] * 4 + [300.0] * 4,
            datetime(2025, 10, 26, 21, 0, tzinfo=UTC),
            id="autumn_end_of_day",
        ),
        pytest.param(
            datetime(2025, 3, 29, 23, 0, tzinfo=UTC),
            datetime(2025, 3, 30, 22, 0, tzinfo=UTC),
            [1000.0] * 4 + [100.0] * 4 + [300.0] * 4 + [1000.0] * 80,
            datetime(2025, 3, 30, 0, 0, tzinfo=UTC),
            id="spring_skipped_hour",
        ),
    ],
)
def test_cheapest_window_dst(
    search_start: datetime,
    search_end: datetime,
    prices: list[float],
    expected_start: datetime,
) -> None:
    """Test cheapest windows during daylight saving time changes."""
    entries = [
        DeliveryPeriodEntry(
            start=search_start + timedelta(minutes=15 * index),
            end=search_start + timedelta(minutes=15 * (index + 1)),
            entry={"SE3": price},
        )
        for index, price in enumerate(prices)
    ]

    window = find_cheapest_window(
        entries,
        "SE3",
        search_start,
        search_end,
        timedelta(hours=2),
    )

    assert window is not None
    assert window.start == expected_start
    assert window.end == expected_start + timedelta(hours=2)
    assert window.end - window.start == timedelta(hours=2)
    assert window.average_price == pytest.approx(0.2)


@pytest.mark.parametrize(
    ("search_start", "search_end", "interval_count", "missing_index"),
    [
        pytest.param(
            datetime(2025, 10, 25, 22, 0, tzinfo=UTC),
            datetime(2025, 10, 26, 23, 0, tzinfo=UTC),
            100,
            12,
            id="autumn-dst",
        ),
        pytest.param(
            datetime(2025, 3, 29, 23, 0, tzinfo=UTC),
            datetime(2025, 3, 30, 22, 0, tzinfo=UTC),
            92,
            4,
            id="spring-dst",
        ),
    ],
)
def test_cheapest_window_dst_requires_full_coverage(
    search_start: datetime,
    search_end: datetime,
    interval_count: int,
    missing_index: int,
) -> None:
    """Test that missing price intervals invalidate DST transition days."""
    entries = [
        DeliveryPeriodEntry(
            start=search_start + timedelta(minutes=15 * index),
            end=search_start + timedelta(minutes=15 * (index + 1)),
            entry={"SE3": 100.0},
        )
        for index in range(interval_count)
        if index != missing_index
    ]

    assert search_end - search_start == timedelta(minutes=15 * interval_count)
    assert len(entries) == interval_count - 1

    window = find_cheapest_window(
        entries,
        "SE3",
        search_start,
        search_end,
        timedelta(hours=2),
    )

    assert window is None


def test_cheapest_window_tie_takes_earliest() -> None:
    """Test the earliest of equally priced windows is selected."""
    search_start = datetime(2025, 10, 1, 12, 0, tzinfo=UTC)
    prices = [200.0, 900.0, 200.0, 900.0, 900.0, 900.0]
    entries = [
        DeliveryPeriodEntry(
            start=search_start + timedelta(hours=index),
            end=search_start + timedelta(hours=index + 1),
            entry={"SE3": price},
        )
        for index, price in enumerate(prices)
    ]

    window = find_cheapest_window(
        entries,
        "SE3",
        search_start,
        search_start + timedelta(hours=6),
        timedelta(hours=1),
    )

    assert window is not None
    assert window.start == search_start
    assert window.end == search_start + timedelta(hours=1)
    assert window.average_price == pytest.approx(0.2)
