"""Test the SmartTub light platform."""

import pytest
from smarttub import SpaLight

from homeassistant.components.light import EFFECT_COLORLOOP, LightEntityStateAttribute
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant

from . import trigger_update


# the light in light_zone should have initial state light_state. we will call
# service_name with service_params, and expect the resultant call to
# SpaLight.set_mode to have set_mode_args parameters
@pytest.mark.parametrize(
    ("light_zone", "light_state", "service_name", "service_params", "set_mode_args"),
    [
        (1, "off", "turn_on", {}, (SpaLight.LightMode.PURPLE, 50)),
        (1, "off", "turn_on", {"brightness": 255}, (SpaLight.LightMode.PURPLE, 100)),
        (2, "on", "turn_off", {}, (SpaLight.LightMode.OFF, 0)),
    ],
)
async def test_light(
    spa,
    setup_entry,
    hass: HomeAssistant,
    light_zone,
    light_state,
    service_name,
    service_params,
    set_mode_args,
) -> None:
    """Test light entity."""

    entity_id = f"light.{spa.brand}_{spa.model}_light_{light_zone}"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == light_state

    status = await spa.get_status_full()
    light: SpaLight = next(light for light in status.lights if light.zone == light_zone)

    await hass.services.async_call(
        "light",
        service_name,
        {"entity_id": entity_id, **service_params},
        blocking=True,
    )
    light.set_mode.assert_called_with(*set_mode_args)


@pytest.mark.parametrize(
    ("light_mode", "expected_effect"),
    [
        pytest.param(SpaLight.LightMode.PURPLE, "purple", id="purple"),
        pytest.param(
            SpaLight.LightMode.HIGH_SPEED_COLOR_WHEEL,
            EFFECT_COLORLOOP,
            id="high_speed_color_wheel",
        ),
        pytest.param(SpaLight.LightMode.from_api("DISCO"), None, id="unknown"),
    ],
)
async def test_light_effect(
    spa,
    spa_state,
    setup_entry,
    hass: HomeAssistant,
    light_mode: SpaLight.LightMode,
    expected_effect: str | None,
) -> None:
    """Test the effect reported for each light mode."""
    entity_id = f"light.{spa.brand}_{spa.model}_light_2"
    light = next(light for light in spa_state.lights if light.zone == 2)

    light.mode = light_mode
    await trigger_update(hass)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes.get(LightEntityStateAttribute.EFFECT) == expected_effect
