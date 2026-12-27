"""Tests for how Balboa entities follow the spa connection."""

from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant

ENTITY_CLIMATE = "climate.fakespa"
ENTITY_FILTER = "binary_sensor.fakespa_filter_cycle_1"


async def test_entities_unavailable_while_spa_offline(
    hass: HomeAssistant, client: MagicMock, integration: MockConfigEntry
) -> None:
    """Entities go unavailable when the spa stops reporting, and come back."""
    client.available = True
    client.emit("update")
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_CLIMATE).state != STATE_UNAVAILABLE

    # pybalboa emits an update when its listener stops or times out
    client.available = False
    client.emit("update")
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_CLIMATE).state == STATE_UNAVAILABLE
    assert hass.states.get(ENTITY_FILTER).state == STATE_UNAVAILABLE

    client.available = True
    client.emit("update")
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_CLIMATE).state != STATE_UNAVAILABLE
    assert hass.states.get(ENTITY_FILTER).state != STATE_UNAVAILABLE


async def test_command_not_sent_while_unavailable(
    hass: HomeAssistant, client: MagicMock, integration: MockConfigEntry
) -> None:
    """Home Assistant skips an unavailable entity, so nothing reaches the spa."""
    client.available = False
    client.connected = False
    client.emit("update")
    await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_CLIMATE,
            ClimateServiceArgument.TEMPERATURE: 35,
        },
        blocking=True,
    )
    client.set_temperature.assert_not_called()
