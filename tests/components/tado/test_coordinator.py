"""Test the Tado data update coordinator."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_load_json_object_fixture,
)
from requests.exceptions import ReadTimeout
import requests_mock

from homeassistant.components.tado.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant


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


# With 100 calls left and most of the day to go, the calls per refresh set the interval.
@pytest.mark.freeze_time("2026-01-15 12:30:00+00:00")
async def test_refresh_interval_spreads_remaining_calls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the remaining calls are spread over the time until the reset."""
    init_integration.reset_mock()

    freezer.tick(timedelta(hours=2, minutes=35))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not init_integration.request_history

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.request_history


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

    freezer.tick(timedelta(hours=2, minutes=37))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    init_integration.reset_mock()

    # The extra call makes the interval 11 minutes longer than with six zones.
    freezer.tick(timedelta(hours=2, minutes=25))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not init_integration.request_history

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.request_history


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
