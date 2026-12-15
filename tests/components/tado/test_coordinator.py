"""Test the Tado data update coordinator."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import async_fire_time_changed
import requests_mock

from homeassistant.components.tado.const import DOMAIN
from homeassistant.core import HomeAssistant


async def test_refresh_fetches_devices_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a refresh fetches the device list only once."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    init_integration.reset_mock()

    freezer.tick(coordinator.update_interval + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        request.url
        for request in init_integration.request_history
        if request.url.rstrip("/").endswith("/homes/1/devices")
    ] == ["https://my.tado.com/api/v2/homes/1/devices"]
