"""Tests for the EnOcean light platform."""

from typing import Any
from unittest.mock import Mock

from enocean_async import BaseAddress
from enocean_async.protocol.erp1.rorg import RORG
from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest

from homeassistant.components.enocean import DOMAIN
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import STATE_ON, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import TelegramReceiver

LIGHT_CONFIG = {
    LIGHT_DOMAIN: [
        {
            "platform": DOMAIN,
            "id": [0xFF, 0x80, 0x00, 0x02],
            "sender_id": [0xFF, 0x80, 0x00, 0x01],
            "name": "dimmer",
        }
    ]
}


async def test_dimmer_status(
    hass: HomeAssistant, receive_telegram: TelegramReceiver
) -> None:
    """Test that a dimming telegram from a base address updates the light."""
    assert await async_setup_component(hass, LIGHT_DOMAIN, LIGHT_CONFIG)
    await hass.async_block_till_done()

    await receive_telegram(
        ERP1Telegram(
            RORG.RORG_4BS, bytes.fromhex("02320009"), BaseAddress("FF:80:00:02")
        )
    )

    state = hass.states.get("light.dimmer")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128


@pytest.mark.usefixtures("receive_telegram")
@pytest.mark.parametrize(
    ("service", "service_data", "expected_data"),
    [
        pytest.param(
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 128},
            "a502320109ff80000100",
            id="turn_on",
        ),
        pytest.param(LightService.TURN_OFF, {}, "a502000108ff80000100", id="turn_off"),
    ],
)
async def test_dimmer_command(
    hass: HomeAssistant,
    mock_gateway: Mock,
    service: str,
    service_data: dict[str, Any],
    expected_data: str,
) -> None:
    """Test that the light sends the dimming command of A5-38-08.

    DB0 bit 0 is the switching command: 1 switches the dimmer on, 0 off.
    """
    assert await async_setup_component(hass, LIGHT_DOMAIN, LIGHT_CONFIG)
    await hass.async_block_till_done()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "light.dimmer", **service_data},
        blocking=True,
    )
    await hass.async_block_till_done()

    packet = mock_gateway.send_esp3_packet.call_args.args[0]
    assert packet.data == bytes.fromhex(expected_data)
