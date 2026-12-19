"""Tests for LG webOS TV sensor platform."""

from unittest.mock import AsyncMock

import pytest

from homeassistant.components.sensor import (
    ATTR_OPTIONS,
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
)
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_webostv
from .const import FAKE_UUID

SENSOR_ENTITY_ID = f"{SENSOR_DOMAIN}.lg_webos_tv_model_screen_state"


async def test_screen_state_sensor_setup(
    hass: HomeAssistant,
    client: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the screen state sensor is registered but disabled."""
    await setup_webostv(hass)

    entry = entity_registry.async_get(SENSOR_ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{FAKE_UUID}_screen_state"
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    assert hass.states.get(SENSOR_ENTITY_ID) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_screen_state_sensor_updates(
    hass: HomeAssistant,
    client: AsyncMock,
) -> None:
    """Test the screen state sensor follows the TV power state."""
    await setup_webostv(hass)

    # No power state reported yet
    state = hass.states.get(SENSOR_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    for tv_state, expected in (
        ("Active", "active"),
        ("Screen Saver", "screen_saver"),
        ("Screen Off", "screen_off"),
        ("Something New", STATE_UNKNOWN),
    ):
        client.tv_state.power_state = {"state": tv_state}
        await client.mock_state_update()
        await hass.async_block_till_done()

        state = hass.states.get(SENSOR_ENTITY_ID)
        assert state is not None
        assert state.state == expected

    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[ATTR_OPTIONS] == ["active", "screen_saver", "screen_off"]

    client.tv_state.is_on = False
    client.tv_state.power_state = {"state": "Suspend"}
    await client.mock_state_update()
    await hass.async_block_till_done()

    state = hass.states.get(SENSOR_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
