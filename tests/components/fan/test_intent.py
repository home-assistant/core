"""Intent tests for the fan platform."""

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.fan import (
    DOMAIN,
    FanService,
    FanServiceArgument,
    intent as fan_intent,
)
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent


async def test_set_speed_intent(hass: HomeAssistant) -> None:
    """Test set speed intent for fans."""
    await fan_intent.async_setup_intents(hass)

    entity_id = f"{DOMAIN}.test_fan"
    hass.states.async_set(entity_id, STATE_OFF)
    calls = async_mock_service(hass, DOMAIN, FanService.TURN_ON)

    response = await intent.async_handle(
        hass,
        "test",
        fan_intent.INTENT_FAN_SET_SPEED,
        {"name": {"value": "test fan"}, FanServiceArgument.PERCENTAGE: {"value": 50}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == DOMAIN
    assert call.service == FanService.TURN_ON
    assert call.data == {"entity_id": entity_id, "percentage": 50}


@pytest.mark.parametrize("slots", [{}, {"preferred_area_id": {"value": "kitchen"}}])
async def test_set_speed_intent_requires_target(
    hass: HomeAssistant, slots: dict[str, dict[str, str]]
) -> None:
    """Test that a call without a target does not set the speed of all fans."""
    await fan_intent.async_setup_intents(hass)

    hass.states.async_set(f"{DOMAIN}.test_fan", STATE_OFF)
    calls = async_mock_service(hass, DOMAIN, FanService.TURN_ON)

    with pytest.raises(intent.IntentHandleError, match="Cannot target all devices"):
        await intent.async_handle(
            hass,
            "test",
            fan_intent.INTENT_FAN_SET_SPEED,
            {FanServiceArgument.PERCENTAGE: {"value": 50}} | slots,
        )
    await hass.async_block_till_done()

    assert len(calls) == 0
