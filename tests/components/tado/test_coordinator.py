"""Test the Tado data update coordinator."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
import requests_mock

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
