"""Tests for the Homematic sensor platform."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.homematic.const import (
    ATTR_VALUE,
    DOMAIN,
    HomematicService,
)
from homeassistant.const import ATTR_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

ENTITY_ID = "sensor.ccu2_service_messages"


@pytest.fixture(autouse=True)
async def setup_homematic(hass: HomeAssistant, mock_hm_connection: MagicMock) -> None:
    """Set up the homematic component with one hub."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"hosts": {"ccu2": {"host": "127.0.0.1"}}}}
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_hub_sensor(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the hub sensor has the service messages and the system variables."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "2"
    assert state.attributes["presence"] is True
    assert state.attributes["level"] == 2.0
    assert state.attributes["friendly_name"] == "ccu2 service messages"

    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == "ccu2_service_messages"

    assert hass.states.get("homematic.ccu2") is None


async def test_hub_sensor_update(
    hass: HomeAssistant,
    mock_hm_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the hub sensor updates when the hub is polled."""
    mock_hm_connection.getServiceMessages.return_value = []
    mock_hm_connection.getAllSystemVariables.return_value = {
        "presence": False,
        "level": 2.0,
    }

    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "0"
    assert state.attributes["presence"] is False


async def test_hub_sensor_set_variable_value(
    hass: HomeAssistant, mock_hm_connection: MagicMock
) -> None:
    """Test the hub sensor updates when a system variable is set."""
    await hass.services.async_call(
        DOMAIN,
        HomematicService.SET_VARIABLE_VALUE,
        {ATTR_NAME: "level", ATTR_VALUE: 5},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_hm_connection.setSystemVariable.assert_called_once_with("ccu2", "level", 5.0)
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes["level"] == 5.0
