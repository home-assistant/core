"""The tests for Radarr binary sensor platform."""

import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import STATE_ON, EntityStateAttribute
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.mark.freeze_time("2021-12-03 00:00:00+00:00")
async def test_binary_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test for binary sensor values."""
    await setup_integration(hass, aioclient_mock)

    state = hass.states.get("binary_sensor.mock_title_health")
    assert state.state == STATE_ON
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.PROBLEM
    )
