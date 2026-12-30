"""Tests for the nuki integration setup."""

from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from requests.exceptions import ConnectionError as RequestsConnectionError
import requests_mock

from homeassistant.components.nuki.coordinator import UPDATE_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import init_integration


async def test_webhook_timeout(
    hass: HomeAssistant,
    mock_nuki_requests: requests_mock.Mocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a webhook registration timeout doesn't fail setup."""
    with patch(
        "homeassistant.components.nuki._register_webhook",
        side_effect=TimeoutError,
    ):
        entry = await init_integration(hass, mock_nuki_requests)

    assert entry.state is ConfigEntryState.LOADED
    assert "Error registering HomeAssistant webhook" in caplog.text

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_update_stops_on_connection_error(
    hass: HomeAssistant,
    mock_nuki_requests: requests_mock.Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the update stops polling when the bridge is unreachable."""
    entry = await init_integration(hass, mock_nuki_requests)
    assert hass.states.get("lock.home").state != STATE_UNAVAILABLE

    mock_nuki_requests.get("http://1.1.1.1:8080/list", exc=RequestsConnectionError)
    mock_nuki_requests.get("http://1.1.1.1:8080/lockState", exc=RequestsConnectionError)
    calls = mock_nuki_requests.call_count

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_nuki_requests.call_count == calls + 1
    assert hass.states.get("lock.home").state == STATE_UNAVAILABLE

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
