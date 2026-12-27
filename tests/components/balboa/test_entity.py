"""Tests for how Balboa entities follow the spa connection."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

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


async def test_command_raises_when_disconnected(
    hass: HomeAssistant, client: MagicMock, integration: MockConfigEntry
) -> None:
    """A command the spa cannot receive raises instead of being dropped."""
    # the socket has closed but the last status is still under 15 s old
    client.available = True
    client.connected = False
    client.host = "10.0.0.5"

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_CLIMATE,
                ClimateServiceArgument.TEMPERATURE: 35,
            },
            blocking=True,
        )
    assert err.value.translation_key == "not_connected"
    assert err.value.translation_placeholders == {"host": "10.0.0.5"}
    client.set_temperature.assert_not_called()


async def test_command_sent_when_connected(
    hass: HomeAssistant, client: MagicMock, integration: MockConfigEntry
) -> None:
    """A connected spa still receives commands."""
    client.available = True
    client.connected = True

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_CLIMATE, ClimateServiceArgument.TEMPERATURE: 35},
        blocking=True,
    )
    client.set_temperature.assert_awaited_once_with(35)
