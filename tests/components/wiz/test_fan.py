"""Tests for fan platform."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from pywizlight import BulbType
from pywizlight.exceptions import WizLightConnectionError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    DOMAIN as FAN_DOMAIN,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.wiz.fan import PRESET_MODE_BREEZE
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    FAKE_DIMMABLE_FAN,
    FAKE_DIMMABLE_FAN_2,
    FAKE_MAC,
    _mocked_wizlight,
    async_push_update,
    async_setup_integration,
)

ENTITY_ID = "fan.mock_title"

INITIAL_PARAMS = {
    "mac": FAKE_MAC,
    "fanState": 0,
    "fanMode": 1,
    "fanSpeed": 1,
    "fanRevrs": 0,
}


@pytest.mark.parametrize("bulb_type", [FAKE_DIMMABLE_FAN, FAKE_DIMMABLE_FAN_2])
@patch("homeassistant.components.wiz.PLATFORMS", [Platform.FAN])
async def test_entity(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    bulb_type: BulbType,
) -> None:
    """Test the fan entity."""
    entry = (await async_setup_integration(hass, bulb_type=bulb_type))[1]
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


def _update_params(
    params: dict[str, Any],
    state: int | None = None,
    mode: int | None = None,
    speed: int | None = None,
    reverse: int | None = None,
) -> dict[str, Any]:
    """Get the parameters for the update."""
    if state is not None:
        params["fanState"] = state
    if mode is not None:
        params["fanMode"] = mode
    if speed is not None:
        params["fanSpeed"] = speed
    if reverse is not None:
        params["fanRevrs"] = reverse
    return params


async def test_command_fails(hass: HomeAssistant) -> None:
    """Test a fan command raises HomeAssistantError when the device does not answer."""
    device, _ = await async_setup_integration(hass, bulb_type=FAKE_DIMMABLE_FAN)

    device.fan_turn_on.side_effect = WizLightConnectionError("Network is unreachable")
    with pytest.raises(
        HomeAssistantError, match="Error while communicating with the WiZ device"
    ):
        await hass.services.async_call(
            FAN_DOMAIN,
            FanService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


async def test_turn_on_off(hass: HomeAssistant) -> None:
    """Test turning the fan on and off."""
    device, _ = await async_setup_integration(hass, bulb_type=FAKE_DIMMABLE_FAN)

    params = INITIAL_PARAMS.copy()

    await hass.services.async_call(
        FAN_DOMAIN, FanService.TURN_ON, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    calls = device.fan_turn_on.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"mode": None, "speed": None}
    await async_push_update(hass, device, _update_params(params, state=1, **args))
    device.fan_turn_on.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PRESET_MODE: PRESET_MODE_BREEZE,
        },
        blocking=True,
    )
    calls = device.fan_turn_on.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"mode": 2, "speed": None}
    await async_push_update(hass, device, _update_params(params, state=1, **args))
    device.fan_turn_on.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] == PRESET_MODE_BREEZE

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 50},
        blocking=True,
    )
    calls = device.fan_turn_on.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"mode": 1, "speed": 3}
    await async_push_update(hass, device, _update_params(params, state=1, **args))
    device.fan_turn_on.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] is None

    await hass.services.async_call(
        FAN_DOMAIN, FanService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    calls = device.fan_turn_off.mock_calls
    assert len(calls) == 1
    await async_push_update(hass, device, _update_params(params, state=0))
    device.fan_turn_off.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF


async def test_fan_set_preset_mode(hass: HomeAssistant) -> None:
    """Test setting the fan preset mode."""
    device, _ = await async_setup_integration(hass, bulb_type=FAKE_DIMMABLE_FAN)

    params = INITIAL_PARAMS.copy()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            FanServiceArgument.PRESET_MODE: PRESET_MODE_BREEZE,
        },
        blocking=True,
    )
    calls = device.fan_set_state.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"mode": 2}
    await async_push_update(hass, device, _update_params(params, state=1, **args))
    device.fan_set_state.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] == PRESET_MODE_BREEZE


async def test_fan_set_percentage(hass: HomeAssistant) -> None:
    """Test setting the fan percentage."""
    device, _ = await async_setup_integration(hass, bulb_type=FAKE_DIMMABLE_FAN)

    params = INITIAL_PARAMS.copy()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 50},
        blocking=True,
    )
    calls = device.fan_set_state.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"mode": 1, "speed": 3}
    await async_push_update(hass, device, _update_params(params, state=1, **args))
    device.fan_set_state.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 0},
        blocking=True,
    )
    calls = device.fan_turn_off.mock_calls
    assert len(calls) == 1
    await async_push_update(hass, device, _update_params(params, state=0))
    device.fan_set_state.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50


async def test_fan_set_direction(hass: HomeAssistant) -> None:
    """Test setting the fan direction."""
    device, _ = await async_setup_integration(hass, bulb_type=FAKE_DIMMABLE_FAN)

    params = INITIAL_PARAMS.copy()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_DIRECTION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            FanServiceArgument.DIRECTION: DIRECTION_REVERSE,
        },
        blocking=True,
    )
    calls = device.fan_set_state.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"reverse": 1}
    await async_push_update(hass, device, _update_params(params, **args))
    device.fan_set_state.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.DIRECTION] == DIRECTION_REVERSE

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_DIRECTION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            FanServiceArgument.DIRECTION: DIRECTION_FORWARD,
        },
        blocking=True,
    )
    calls = device.fan_set_state.mock_calls
    assert len(calls) == 1
    args = calls[0][2]
    assert args == {"reverse": 0}
    await async_push_update(hass, device, _update_params(params, **args))
    device.fan_set_state.reset_mock()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.DIRECTION] == DIRECTION_FORWARD


async def test_fan_without_state(hass: HomeAssistant) -> None:
    """Test a fan that has not reported its state yet."""
    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_FAN)
    bulb.state = []
    await async_setup_integration(hass, wizlight=bulb, bulb_type=FAKE_DIMMABLE_FAN)

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN
