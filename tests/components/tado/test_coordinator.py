"""Test the Tado data update coordinator."""

import asyncio
from collections import Counter
from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
import requests_mock

from homeassistant.components.tado.const import DOMAIN
from homeassistant.components.tado.coordinator import (
    CALLS_PER_REFRESH,
    SETTINGS_REFRESH_INTERVAL,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant

API = "https://my.tado.com/api/v2"
CLIMATE = "climate.baseboard_heater_baseboard_heater"
# Settings in the fixtures: /me, zones, 2 temperature offsets, 6 default overlays
SETTINGS_CALLS = 10


async def _refresh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the coordinator run its next scheduled refresh."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    freezer.tick(coordinator.update_interval + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _gets(mocker: requests_mock.Mocker) -> Counter[str]:
    """Count the GET requests by path, after the API base."""
    return Counter(
        request.url.removeprefix(API).rstrip("/")
        for request in mocker.request_history
        if request.method == "GET" and request.url.startswith(API)
    )


async def _refresh_at(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, now: str, remaining: int
) -> timedelta:
    """Let the scheduled refresh run at a time, with this many API calls left.

    Return the interval to the refresh after it.
    """
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    freezer.move_to(now)
    with patch(
        "PyTado.interface.Tado.rate_limit_info",
        return_value={"per-day": "1000", "remaining": str(remaining)},
    ):
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    return coordinator.update_interval


async def test_refresh_reuses_settings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a regular refresh only fetches the data that changes."""
    init_integration.reset_mock()

    await _refresh(hass, freezer)

    assert _gets(init_integration) == {
        "/homes/1/devices": 1,
        "/homes/1/zoneStates": 1,
        "/homes/1/weather": 1,
        "/homes/1/state": 1,
    }


async def test_settings_refresh_after_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the settings are fetched again once they are old."""
    init_integration.reset_mock()

    freezer.tick(SETTINGS_REFRESH_INTERVAL)
    await _refresh(hass, freezer)

    gets = _gets(init_integration)
    assert gets["/me"] == 1
    assert gets["/homes/1/zones"] == 1
    assert gets["/homes/1/devices"] == 1
    assert gets["/devices/WR1/temperatureOffset"] == 1
    assert gets["/homes/1/zones/1/defaultOverlay"] == 1
    assert gets["/homes/1/zones/6/defaultOverlay"] == 1


async def test_offset_refetched_after_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a temperature offset set from Home Assistant is fetched again."""
    init_integration.put(f"{API}/devices/WR4/temperatureOffset", json={})
    init_integration.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        "set_climate_temperature_offset",
        {ATTR_ENTITY_ID: CLIMATE, "offset": 1.0},
        blocking=True,
    )
    await _refresh(hass, freezer)

    gets = _gets(init_integration)
    assert gets["/devices/WR4/temperatureOffset"] >= 1
    assert gets["/devices/WR1/temperatureOffset"] == 0
    assert gets["/me"] == 0
    assert gets["/homes/1/zones/1/defaultOverlay"] == 0


async def test_offset_changed_during_fetch_is_not_kept(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test an offset fetched while it was being changed is fetched again."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    # requests_mock handles one request at a time, so the change itself is
    # stubbed; it runs while the fetch below is in flight.
    with patch("PyTado.interface.api.my_tado.Tado.set_temp_offset"):
        await coordinator.set_temperature_offset("WR4", 0.5)

        def offset_changed_during_fetch(request, context):
            asyncio.run_coroutine_threadsafe(
                coordinator.set_temperature_offset("WR4", 1.0), hass.loop
            ).result(timeout=5)
            return {"celsius": 0.5, "fahrenheit": 32.9}

        init_integration.get(
            f"{API}/devices/WR4/temperatureOffset", json=offset_changed_during_fetch
        )
        init_integration.reset_mock()
        await _refresh(hass, freezer)
        assert _gets(init_integration)["/devices/WR4/temperatureOffset"] == 1

    # The offset fetched during the change was not kept: the next refresh
    # fetches it again.
    init_integration.get(
        f"{API}/devices/WR4/temperatureOffset",
        json={"celsius": 1.0, "fahrenheit": 33.8},
    )
    init_integration.reset_mock()
    await _refresh(hass, freezer)
    assert _gets(init_integration)["/devices/WR4/temperatureOffset"] == 1

    # And then it is kept.
    init_integration.reset_mock()
    await _refresh(hass, freezer)
    assert _gets(init_integration)["/devices/WR4/temperatureOffset"] == 0


@pytest.mark.usefixtures("init_integration")
async def test_interval_reserves_settings_refresh_before_reset(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a settings refresh due before the reset is paid for in full."""
    # Settings fetched at 04:01 are due again at 10:01, before the 12:00 reset.
    await _refresh_at(hass, freezer, "2027-01-01 04:01:00+01:00", 999)

    interval = await _refresh_at(hass, freezer, "2027-01-01 10:00:00+01:00", 20)

    # 18 usable calls: 10 for the settings refresh, 8 for 2 polls in 2 hours.
    usable = 20 * 0.9
    polls = (usable - SETTINGS_CALLS) / CALLS_PER_REFRESH
    assert interval.total_seconds() == pytest.approx(2 * 3600 / polls)


@pytest.mark.usefixtures("init_integration")
async def test_interval_polls_before_reset_when_settings_are_costly(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test polling is not postponed to the reset to save every settings refresh."""
    # Fresh settings just after the reset: 3 settings refreshes are due before
    # the next one, and the calls left can't cover them all.
    remaining = 3 * SETTINGS_CALLS
    interval = await _refresh_at(hass, freezer, "2027-01-01 12:01:00+01:00", remaining)

    until_reset = timedelta(hours=23, minutes=59).total_seconds()
    polls = remaining * 0.9 / (CALLS_PER_REFRESH + SETTINGS_CALLS)
    assert interval.total_seconds() == pytest.approx(until_reset / polls)
    assert interval.total_seconds() < until_reset


async def test_interval_capped_at_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the coordinator never waits past the quota reset."""
    # Barely more calls left than the settings refresh due at noon needs.
    interval = await _refresh_at(hass, freezer, "2027-01-01 06:00:00+01:00", 12)
    assert interval == timedelta(hours=6)

    init_integration.reset_mock()
    freezer.tick(interval - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _gets(init_integration)["/homes/1/zoneStates"] == 0

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _gets(init_integration)["/homes/1/zoneStates"] == 1
