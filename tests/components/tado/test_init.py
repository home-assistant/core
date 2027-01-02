"""Test the Tado integration."""

import asyncio
from collections import Counter
from datetime import timedelta
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from PyTado.http import Http
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_array_fixture,
    async_load_json_object_fixture,
)
from requests.exceptions import ReadTimeout
import requests_mock

from homeassistant.components.tado import CONF_REFRESH_TOKEN, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

API = "https://my.tado.com/api/v2"
CLIMATE = "climate.baseboard_heater_baseboard_heater"
# Settings in the fixtures: 2 temperature offsets, 6 default overlays
SETTINGS_CALLS = 8
CALLS_PER_REFRESH = 4


def _gets(mocker: requests_mock.Mocker) -> Counter[str]:
    """Count the GET requests by path, after the API base."""
    return Counter(
        request.url.removeprefix(API).rstrip("/")
        for request in mocker.request_history
        if request.method == "GET" and request.url.startswith(API)
    )


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move the clock and run what is due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _refresh_at(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, now: str, remaining: int
) -> None:
    """Let the scheduled refresh run at a time, with this many API calls left."""
    freezer.move_to(now)
    with patch(
        "PyTado.interface.Tado.rate_limit_info",
        return_value={"per-day": "1000", "remaining": str(remaining)},
    ):
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


async def _assert_next_refresh_after(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mocker: requests_mock.Mocker,
    interval: timedelta,
) -> None:
    """Assert the next refresh runs after this interval, not a minute before."""
    mocker.reset_mock()
    await _tick(hass, freezer, interval - timedelta(minutes=1))
    assert _gets(mocker)["/homes/1/zoneStates"] == 0
    await _tick(hass, freezer, timedelta(minutes=2))
    assert _gets(mocker)["/homes/1/zoneStates"] == 1


async def test_v1_migration(hass: HomeAssistant) -> None:
    """Test migration from v1 to v2 config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "test",
            CONF_PASSWORD: "test",
        },
        unique_id="1",
        version=1,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert CONF_USERNAME not in entry.data


@pytest.mark.usefixtures("init_integration")
async def test_device_via_device_links(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that child devices link to the bridge via via_device_id."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    bridge_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "IB1234"), config_entry.entry_id
    )
    assert bridge_device is not None

    child_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "WR1"), config_entry.entry_id
    )
    assert child_device is not None
    assert child_device.via_device_id == bridge_device.id


async def test_refresh_token_threading_lock(hass: HomeAssistant) -> None:
    """Test that threading.Lock in Http._refresh_token serializes concurrent calls."""

    timestamps: list[tuple[str, float]] = []
    lock = threading.Lock()

    def fake_refresh_token(*args, **kwargs) -> bool:
        """Simulate the refresh token process with a threading lock."""
        with lock:
            timestamps.append(("start", time.monotonic()))
            time.sleep(0.2)
            timestamps.append(("end", time.monotonic()))
            return True

    with (
        patch("PyTado.http.Http._refresh_token", side_effect=fake_refresh_token),
        patch("PyTado.http.Http.__init__", return_value=None),
    ):
        http_instance = Http()

        # Run two concurrent refresh token calls, should do the trick
        await asyncio.gather(
            hass.async_add_executor_job(http_instance._refresh_token),
            hass.async_add_executor_job(http_instance._refresh_token),
        )

    end1 = timestamps[1][1]
    start2 = timestamps[2][1]

    assert start2 >= end1, (
        f"Second refresh started before first ended: start2={start2}, end1={end1}."
    )


async def test_tado_x_home_is_rejected_error(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a Tado X (LINE_X generation) home aborts setup with a clear error."""
    mock_tado_api.get_me.return_value = {
        "homes": [{"name": "x home", "id": 1, "generation": "LINE_X"}]
    }
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_tado_x_rooms_are_rejected_error(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a Tado X home is detected from its rooms when /me has no generation."""
    mock_tado_api.get_zones.return_value = await async_load_json_array_fixture(
        hass, "tadox_rooms.json", DOMAIN
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_tado_api.get_heating_circuits.assert_not_called()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_rotated_refresh_token_is_saved(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a refresh token rotated by PyTado is saved even if setup then fails."""

    def create_tado(*args, token_update_callback, **kwargs) -> MagicMock:
        token_update_callback("new-refresh")
        return mock_tado_api

    mock_tado_api.get_me.return_value = {
        "homes": [{"name": "x home", "id": 1, "generation": "LINE_X"}]
    }
    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.tado.Tado", side_effect=create_tado):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "new-refresh"


# Shortly before the rate limit resets at noon in Berlin, a refresh runs every 5 minutes.
@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
async def test_refresh_fetches_devices_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a refresh fetches the device list only once."""
    init_integration.reset_mock()

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        request.url
        for request in init_integration.request_history
        if request.url.rstrip("/").endswith("/homes/1/devices")
    ] == ["https://my.tado.com/api/v2/homes/1/devices"]


@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
async def test_refresh_does_not_fetch_home_and_zones(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the home and its zones are only fetched during setup."""
    init_integration.reset_mock()

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    urls = {request.url for request in init_integration.request_history}
    assert "https://my.tado.com/api/v2/homes/1/zoneStates" in urls
    assert "https://my.tado.com/api/v2/me" not in urls
    assert "https://my.tado.com/api/v2/homes/1/zones" not in urls


# With 100 calls left and most of the day to go, the calls per refresh and the settings
# refreshes still due before the reset set the interval.
@pytest.mark.freeze_time("2026-01-15 12:30:00+00:00")
async def test_refresh_interval_spreads_remaining_calls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the remaining calls are spread over the time until the reset."""
    # The fixture's first poll ran about 21 hours before the reset. 90 usable
    # calls, 24 of them for the 3 settings refreshes due by then: 16.5 polls,
    # one every 77 minutes.
    await _assert_next_refresh_after(
        hass, freezer, init_integration, timedelta(minutes=77)
    )


@pytest.mark.freeze_time("2026-01-15 12:30:00+00:00")
async def test_refresh_interval_counts_added_zone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a zone added after setup counts towards the update interval."""
    zone_states = await async_load_json_object_fixture(hass, "zone_states.json", DOMAIN)
    zone_states["zoneStates"]["7"] = zone_states["zoneStates"]["1"]
    init_integration.get(
        "https://my.tado.com/api/v2/homes/1/zoneStates", json=zone_states
    )
    init_integration.get(
        "https://my.tado.com/api/v2/homes/1/zones/7/defaultOverlay",
        json={"terminationCondition": {"type": "MANUAL"}},
    )

    await _tick(hass, freezer, timedelta(hours=2, minutes=37))

    # The new zone's default overlay adds a call to each of the 3 settings
    # refreshes due before the reset: 71 minutes instead of 67 with six zones.
    await _assert_next_refresh_after(
        hass, freezer, init_integration, timedelta(minutes=71)
    )


async def test_setup_retries_when_zones_fetch_fails(
    hass: HomeAssistant, init_integration: requests_mock.Mocker
) -> None:
    """Test setup is retried when the zones can't be fetched."""
    init_integration.get(
        "https://my.tado.com/api/v2/homes/1/zones", exc=ReadTimeout("timed out")
    )
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == "Error during Tado setup: timed out"


@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
@pytest.mark.parametrize(
    ("response", "remaining", "error"),
    [
        pytest.param(
            {"exc": ReadTimeout("timed out")},
            "100",
            "Error during Tado setup: timed out",
            id="timeout",
        ),
        pytest.param(
            {"status_code": 429}, "0", "Tado API rate limit reached", id="rate_limit"
        ),
    ],
)
async def test_refresh_fails_when_devices_fetch_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
    caplog: pytest.LogCaptureFixture,
    response: dict[str, Any],
    remaining: str,
    error: str,
) -> None:
    """Test sensors become unavailable when the devices can't be fetched."""
    entity_id = "sensor.air_conditioning_air_conditioning_temperature"
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE
    init_integration.get("https://my.tado.com/api/v2/homes/1/devices", **response)

    with patch(
        "PyTado.interface.Tado.rate_limit_info", return_value={"remaining": remaining}
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert f"Error fetching tado data: {error}" in caplog.text


# Shortly before the rate limit resets at noon in Berlin, a refresh runs every 5 minutes.
@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
async def test_refresh_reuses_settings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a regular refresh only fetches the data that changes."""
    init_integration.reset_mock()

    await _tick(hass, freezer, timedelta(minutes=5))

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
    """Test the settings are fetched again once they are 6 hours old."""
    init_integration.reset_mock()

    await _tick(hass, freezer, timedelta(hours=6))

    gets = _gets(init_integration)
    assert gets["/homes/1/devices"] == 1
    assert gets["/devices/WR1/temperatureOffset"] == 1
    assert gets["/homes/1/zones/1/defaultOverlay"] == 1
    assert gets["/homes/1/zones/6/defaultOverlay"] == 1
    # The home and its zones are only fetched during setup.
    assert gets["/me"] == 0
    assert gets["/homes/1/zones"] == 0


async def test_settings_kept_after_home_fetch_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a failing weather fetch does not make the settings be fetched again."""
    weather = await async_load_fixture(hass, "weather.json", DOMAIN)
    failed = False

    def weather_fails_once(request, context):
        nonlocal failed
        if not failed:
            failed = True
            raise ReadTimeout
        return weather

    init_integration.get(f"{API}/homes/1/weather", text=weather_fails_once)
    init_integration.reset_mock()

    # The settings are due, and the weather fails after they are fetched.
    await _tick(hass, freezer, timedelta(hours=6))
    assert failed
    gets = _gets(init_integration)
    assert gets["/devices/WR1/temperatureOffset"] == 1
    assert gets["/homes/1/zones/1/defaultOverlay"] == 1

    # The next refresh recovers without fetching the settings again.
    init_integration.reset_mock()
    for _ in range(36):
        await _tick(hass, freezer, timedelta(minutes=10))
        if _gets(init_integration)["/homes/1/weather"]:
            break
    gets = _gets(init_integration)
    assert gets["/homes/1/weather"] == 1
    assert gets["/devices/WR1/temperatureOffset"] == 0
    assert gets["/homes/1/zones/1/defaultOverlay"] == 0


@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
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
    await _tick(hass, freezer, timedelta(minutes=5))

    gets = _gets(init_integration)
    assert gets["/devices/WR4/temperatureOffset"] >= 1
    assert gets["/devices/WR1/temperatureOffset"] == 0
    assert gets["/homes/1/zones/1/defaultOverlay"] == 0


@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
async def test_offset_changed_during_fetch_is_not_kept(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test an offset fetched while it was being changed is fetched again."""

    async def set_offset(offset: float) -> None:
        await hass.services.async_call(
            DOMAIN,
            "set_climate_temperature_offset",
            {ATTR_ENTITY_ID: CLIMATE, "offset": offset},
            blocking=True,
        )

    changed = False

    def offset_changed_during_fetch(request, context):
        # The second change lands while the refresh after the first one is
        # still fetching the offset.
        nonlocal changed
        if not changed:
            changed = True
            asyncio.run_coroutine_threadsafe(set_offset(1.0), hass.loop).result(
                timeout=5
            )
        return {"celsius": 0.5, "fahrenheit": 32.9}

    # requests_mock handles one request at a time, so the change itself is
    # stubbed. The racing fetch is in place before the first change, so it
    # answers whichever refresh fetches the offset first.
    init_integration.get(
        f"{API}/devices/WR4/temperatureOffset", json=offset_changed_during_fetch
    )
    init_integration.reset_mock()
    with patch("PyTado.interface.api.my_tado.Tado.set_temp_offset"):
        await set_offset(0.5)
        await _tick(hass, freezer, timedelta(minutes=5))
    assert changed
    assert _gets(init_integration)["/devices/WR4/temperatureOffset"] == 1

    # The offset fetched during the change was not kept: the next refresh
    # fetches it again.
    init_integration.get(
        f"{API}/devices/WR4/temperatureOffset",
        json={"celsius": 1.0, "fahrenheit": 33.8},
    )
    init_integration.reset_mock()
    await _tick(hass, freezer, timedelta(minutes=5))
    assert _gets(init_integration)["/devices/WR4/temperatureOffset"] == 1

    # And then it is kept.
    init_integration.reset_mock()
    await _tick(hass, freezer, timedelta(minutes=5))
    assert _gets(init_integration)["/devices/WR4/temperatureOffset"] == 0


@pytest.mark.freeze_time("2026-01-14 12:30:00+00:00")
async def test_interval_reserves_settings_refresh_before_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a settings refresh due before the reset is paid for in full."""
    # Settings fetched at 04:01 are due again at 10:01, before the 12:00 reset.
    await _refresh_at(hass, freezer, "2026-01-15 04:01:00+01:00", 999)

    await _refresh_at(hass, freezer, "2026-01-15 10:00:00+01:00", 20)

    # 18 usable calls: 8 for the settings refresh, 10 for 2.5 polls in 2 hours.
    await _assert_next_refresh_after(
        hass, freezer, init_integration, timedelta(minutes=48)
    )


@pytest.mark.freeze_time("2026-01-14 12:30:00+00:00")
async def test_interval_ignores_settings_refresh_at_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a settings refresh due at the reset is left to the next quota."""
    # Settings fetched at 06:00 are due again at the 12:00 reset.
    await _refresh_at(hass, freezer, "2026-01-15 06:00:00+01:00", 12)

    # 10.8 usable calls, all for polls: 2.7 polls in 6 hours.
    await _assert_next_refresh_after(
        hass, freezer, init_integration, timedelta(hours=2, minutes=14)
    )


@pytest.mark.freeze_time("2026-01-14 12:30:00+00:00")
async def test_interval_counts_offset_retries(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a temperature offset that couldn't be fetched is paid for on every poll."""
    init_integration.get(
        f"{API}/devices/WR1/temperatureOffset", exc=ReadTimeout("timed out")
    )
    # Fresh settings at 10:00, not due again before the reset; WR1's offset
    # fails, so every poll retries it.
    await _refresh_at(hass, freezer, "2026-01-15 10:00:00+01:00", 20)

    # 18 usable calls at 5 calls a poll: 3.6 polls in 2 hours.
    await _assert_next_refresh_after(
        hass, freezer, init_integration, timedelta(minutes=34)
    )
    assert _gets(init_integration)["/devices/WR1/temperatureOffset"] == 1


@pytest.mark.freeze_time("2026-01-14 12:30:00+00:00")
async def test_interval_polls_before_reset_when_settings_are_costly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test polling is not postponed to the reset to save every settings refresh."""
    # Fresh settings just after the reset: 3 settings refreshes are due before
    # the next one, and the calls left can't cover them all.
    remaining = 3 * SETTINGS_CALLS
    await _refresh_at(hass, freezer, "2026-01-15 12:01:00+01:00", remaining)

    until_reset = timedelta(hours=23, minutes=59)
    polls = remaining * 0.9 / (CALLS_PER_REFRESH + SETTINGS_CALLS)
    await _assert_next_refresh_after(
        hass, freezer, init_integration, until_reset / polls
    )


@pytest.mark.freeze_time("2026-01-14 12:30:00+00:00")
async def test_interval_capped_at_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the coordinator never waits past the quota reset."""
    # Fewer calls left than one poll needs.
    await _refresh_at(hass, freezer, "2026-01-15 06:00:00+01:00", 3)

    await _assert_next_refresh_after(
        hass, freezer, init_integration, timedelta(hours=6)
    )
