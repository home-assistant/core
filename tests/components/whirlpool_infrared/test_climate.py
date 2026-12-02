"""Tests for the Whirlpool Infrared climate platform."""

from infrared_protocols.commands.whirlpool_wlp import (
    WhirlpoolWlpCommand,
    WhirlpoolWlpMode,
    WhirlpoolWlpSwingV,
)
import pytest
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)

from homeassistant.components.climate import (
    ATTR_FAN_MODE,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    ATTR_SWING_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_BOOST,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_SWING_MODE,
    SERVICE_SET_TEMPERATURE,
    SWING_VERTICAL,
    HVACMode,
)
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant

_CLIMATE_ENTITY_ID = "climate.whirlpool_ac"


@pytest.mark.usefixtures("init_integration")
async def test_climate_commands_and_receiver_sync(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Climate service calls emit valid WLP frames and receiver signals sync state."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: _CLIMATE_ENTITY_ID, ATTR_HVAC_MODE: HVACMode.COOL},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: _CLIMATE_ENTITY_ID, ATTR_TEMPERATURE: 25},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_FAN_MODE,
        {ATTR_ENTITY_ID: _CLIMATE_ENTITY_ID, ATTR_FAN_MODE: "quiet"},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_SWING_MODE,
        {ATTR_ENTITY_ID: _CLIMATE_ENTITY_ID, ATTR_SWING_MODE: SWING_VERTICAL},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: _CLIMATE_ENTITY_ID, ATTR_PRESET_MODE: PRESET_BOOST},
        blocking=True,
    )

    last_sent = mock_infrared_emitter_entity.send_command_calls[-1]
    decoded = WhirlpoolWlpCommand.from_raw_timings(last_sent.get_raw_timings())
    assert decoded is not None
    assert decoded.state.power is True
    assert decoded.state.mode is WhirlpoolWlpMode.COOL
    assert decoded.state.temperature == 25
    assert decoded.state.silent is True
    assert decoded.state.swing_v is WhirlpoolWlpSwingV.SWING
    assert decoded.state.turbo is True

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=WhirlpoolWlpCommand(
                power=False, mode=None, temperature=24
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
