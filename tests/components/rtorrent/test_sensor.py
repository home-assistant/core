"""Tests for the rtorrent sensor platform."""

from datetime import timedelta
from unittest.mock import MagicMock
import xmlrpc.client

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_IDLE, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

ENTITY_ID = "sensor.rtorrent_status"
PASSWORD = "s3cr3t"
CONFIG = {
    SENSOR_DOMAIN: {
        "platform": "rtorrent",
        "url": f"https://user:{PASSWORD}@rtorrent.local/RPC2",
        "monitored_variables": ["current_status"],
    }
}


async def poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the sensor poll rtorrent once."""
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        pytest.param(
            # Built like xmlrpc.client does, from the host and path of the URL
            xmlrpc.client.ProtocolError(
                f"user:{PASSWORD}@rtorrent.local/RPC2", 401, "Unauthorized", {}
            ),
            "Connection to rtorrent failed (HTTP 401 Unauthorized)",
            id="protocol_error",
        ),
        pytest.param(
            ConnectionRefusedError(111, "Connection refused"),
            "Connection to rtorrent failed ([Errno 111] Connection refused)",
            id="connection_refused",
        ),
    ],
)
async def test_update_error(
    hass: HomeAssistant,
    mock_rtorrent_request: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    message: str,
) -> None:
    """Test a failed poll makes the sensor unavailable and never logs the password."""
    assert await async_setup_component(hass, SENSOR_DOMAIN, CONFIG)
    await hass.async_block_till_done()

    await poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_IDLE

    mock_rtorrent_request.side_effect = exception
    await poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert message in caplog.text
    assert PASSWORD not in caplog.text
