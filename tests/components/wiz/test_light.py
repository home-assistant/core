"""Tests for light platform."""

import pytest
from pywizlight import PilotBuilder, PilotParser
from pywizlight.exceptions import (
    WizLightConnectionError,
    WizLightMethodNotFound,
    WizLightTimeOutError,
)

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    FAKE_MAC,
    FAKE_OLD_FIRMWARE_DIMMABLE_BULB,
    FAKE_RGBW_BULB,
    FAKE_RGBWW_BULB,
    FAKE_TURNABLE_BULB,
    _mocked_wizlight,
    async_push_update,
    async_setup_integration,
)


async def test_light_unique_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a light unique id."""
    await async_setup_integration(hass)
    entity_id = "light.mock_title"
    assert entity_registry.async_get(entity_id).unique_id == FAKE_MAC
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON


async def test_light_operation(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a light operation."""
    bulb, _ = await async_setup_integration(hass)
    entity_id = "light.mock_title"
    assert entity_registry.async_get(entity_id).unique_id == FAKE_MAC
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    bulb.turn_off.assert_called_once()

    await async_push_update(hass, bulb, {"mac": FAKE_MAC, "state": False})
    assert hass.states.get(entity_id).state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    bulb.turn_on.assert_called_once()

    await async_push_update(hass, bulb, {"mac": FAKE_MAC, "state": True})
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (WizLightConnectionError("Network is unreachable"), "communication_error"),
        (WizLightTimeOutError("The request to the bulb timed out"), "timeout"),
        (WizLightMethodNotFound("Method not found"), "not_supported"),
    ],
)
async def test_light_operation_fails(
    hass: HomeAssistant, error: Exception, translation_key: str
) -> None:
    """Test a light command raises a translated HomeAssistantError on device errors."""
    bulb, _ = await async_setup_integration(hass)
    entity_id = "light.mock_title"

    bulb.turn_on.side_effect = error
    bulb.turn_off.side_effect = error
    for service in (LightService.TURN_ON, LightService.TURN_OFF):
        with pytest.raises(HomeAssistantError) as exc_info:
            await hass.services.async_call(
                LIGHT_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
            )
        assert exc_info.value.translation_key == translation_key


async def test_rgbww_light(hass: HomeAssistant) -> None:
    """Test a light operation with a rgbww light."""
    bulb, _ = await async_setup_integration(hass, bulb_type=FAKE_RGBWW_BULB)
    entity_id = "light.mock_title"
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGBWW_COLOR: (1, 2, 3, 4, 5),
        },
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"b": 3, "c": 4, "g": 2, "r": 1, "w": 5}

    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.RGBWW_COLOR] == (1, 2, 3, 4, 5)

    bulb.turn_on.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: 6535,
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"dimming": 50, "temp": 6535}
    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 6535

    bulb.turn_on.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.EFFECT: "Ocean",
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"dimming": 50, "sceneId": 1}
    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "Ocean"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "brightness"

    bulb.turn_on.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.EFFECT: "Forest"},
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"sceneId": 7}
    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "Forest"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "onoff"

    bulb.turn_on.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.EFFECT: "Rhythm"},
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {}


async def test_rgbw_light(hass: HomeAssistant) -> None:
    """Test a light operation with a rgbww light."""
    bulb, _ = await async_setup_integration(hass, bulb_type=FAKE_RGBW_BULB)
    entity_id = "light.mock_title"
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.RGBW_COLOR: (1, 2, 3, 4)},
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"b": 3, "g": 2, "r": 1, "w": 4}

    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.RGBW_COLOR] == (1, 2, 3, 4)

    bulb.turn_on.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: 6535,
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"dimming": 50, "temp": 6535}


async def test_turnable_light(hass: HomeAssistant) -> None:
    """Test a light operation with a turnable light."""
    bulb, _ = await async_setup_integration(hass, bulb_type=FAKE_TURNABLE_BULB)
    entity_id = "light.mock_title"
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: 6535,
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"dimming": 50, "temp": 6535}

    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 6535


async def test_old_firmware_dimmable_light(hass: HomeAssistant) -> None:
    """Test a light operation with a dimmable light with old firmware."""
    bulb, _ = await async_setup_integration(
        hass, bulb_type=FAKE_OLD_FIRMWARE_DIMMABLE_BULB
    )
    entity_id = "light.mock_title"
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"dimming": 50}

    await async_push_update(
        hass, bulb, {"mac": FAKE_MAC, "state": True, **pilot.pilot_params}
    )
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128

    bulb.turn_on.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    pilot: PilotBuilder = bulb.turn_on.mock_calls[0][1][0]
    assert pilot.pilot_params == {"dimming": 100}


async def test_light_without_any_color_state(hass: HomeAssistant) -> None:
    """Test a light reporting no color values still reports a color mode."""
    bulb = _mocked_wizlight(None, None, FAKE_RGBWW_BULB)
    # A bulb can report being on without any of the values the color mode is
    # otherwise picked from, and there is no color mode to fall back on for a
    # bulb that supports more than one.
    bulb.state = [PilotParser({"mac": FAKE_MAC, "state": True, "dimming": 100})]
    await async_setup_integration(hass, wizlight=bulb, bulb_type=FAKE_RGBWW_BULB)

    state = hass.states.get("light.mock_title")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.UNKNOWN


async def test_light_without_state(hass: HomeAssistant) -> None:
    """Test a light that has not reported its state yet."""
    bulb = _mocked_wizlight(None, None, FAKE_RGBWW_BULB)
    bulb.state = []
    bulb.status = None
    await async_setup_integration(hass, wizlight=bulb, bulb_type=FAKE_RGBWW_BULB)

    assert hass.states.get("light.mock_title").state == STATE_UNKNOWN
