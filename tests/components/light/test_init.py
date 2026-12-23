"""The tests for the Light component."""

from enum import StrEnum
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock, mock_open, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockEntityPlatform,
    MockUser,
    async_mock_service,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)

from homeassistant import core
from homeassistant.components import light
from homeassistant.components.light import (
    DOMAIN,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import (
    CONF_PLATFORM,
    ENTITY_MATCH_ALL,
    STATE_OFF,
    STATE_ON,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import color as color_util

from .common import MockLight

orig_Profiles = light.Profiles


async def test_methods(hass: HomeAssistant) -> None:
    """Test if methods call the services as expected."""
    # Test is_on
    hass.states.async_set("light.test", STATE_ON)
    assert light.is_on(hass, "light.test")

    hass.states.async_set("light.test", STATE_OFF)
    assert not light.is_on(hass, "light.test")

    # Test turn_on
    turn_on_calls = async_mock_service(hass, light.DOMAIN, LightService.TURN_ON)

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "entity_id_val",
            LightServiceArgument.TRANSITION: "transition_val",
            LightServiceArgument.BRIGHTNESS: "brightness_val",
            LightServiceArgument.RGB_COLOR: "rgb_color_val",
            LightServiceArgument.XY_COLOR: "xy_color_val",
            LightServiceArgument.PROFILE: "profile_val",
            LightServiceArgument.COLOR_NAME: "color_name_val",
        },
        blocking=True,
    )

    assert len(turn_on_calls) == 1
    call = turn_on_calls[-1]

    assert call.domain == light.DOMAIN
    assert call.service == LightService.TURN_ON
    assert call.data.get(TargetKey.ENTITY_ID) == "entity_id_val"
    assert call.data.get(LightServiceArgument.TRANSITION) == "transition_val"
    assert call.data.get(LightServiceArgument.BRIGHTNESS) == "brightness_val"
    assert call.data.get(LightServiceArgument.RGB_COLOR) == "rgb_color_val"
    assert call.data.get(LightServiceArgument.XY_COLOR) == "xy_color_val"
    assert call.data.get(LightServiceArgument.PROFILE) == "profile_val"
    assert call.data.get(LightServiceArgument.COLOR_NAME) == "color_name_val"

    # Test turn_off
    turn_off_calls = async_mock_service(hass, light.DOMAIN, LightService.TURN_OFF)

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: "entity_id_val",
            LightServiceArgument.TRANSITION: "transition_val",
        },
        blocking=True,
    )

    assert len(turn_off_calls) == 1
    call = turn_off_calls[-1]

    assert call.domain == light.DOMAIN
    assert call.service == LightService.TURN_OFF
    assert call.data[TargetKey.ENTITY_ID] == "entity_id_val"
    assert call.data[LightServiceArgument.TRANSITION] == "transition_val"

    # Test toggle
    toggle_calls = async_mock_service(hass, light.DOMAIN, LightService.TOGGLE)

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TOGGLE,
        {
            TargetKey.ENTITY_ID: "entity_id_val",
            LightServiceArgument.TRANSITION: "transition_val",
        },
        blocking=True,
    )

    assert len(toggle_calls) == 1
    call = toggle_calls[-1]

    assert call.domain == light.DOMAIN
    assert call.service == LightService.TOGGLE
    assert call.data[TargetKey.ENTITY_ID] == "entity_id_val"
    assert call.data[LightServiceArgument.TRANSITION] == "transition_val"


async def test_services(
    hass: HomeAssistant,
    mock_light_profiles,
    mock_light_entities: list[MockLight],
) -> None:
    """Test the provided services."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    assert await async_setup_component(
        hass, light.DOMAIN, {light.DOMAIN: {CONF_PLATFORM: "test"}}
    )
    await hass.async_block_till_done()

    ent1, ent2, ent3 = mock_light_entities
    ent1.supported_color_modes = [light.ColorMode.HS]
    ent1.color_mode = light.ColorMode.HS
    ent3.supported_color_modes = [light.ColorMode.HS]
    ent3.color_mode = light.ColorMode.HS
    ent1.supported_features = light.LightEntityFeature.TRANSITION
    ent2.supported_features = (
        light.LightEntityFeature.EFFECT | light.LightEntityFeature.TRANSITION
    )
    ent2.supported_color_modes = [light.ColorMode.HS]
    ent2.color_mode = light.ColorMode.HS
    ent3.supported_features = (
        light.LightEntityFeature.FLASH | light.LightEntityFeature.TRANSITION
    )

    # Test init
    assert light.is_on(hass, ent1.entity_id)
    assert not light.is_on(hass, ent2.entity_id)
    assert not light.is_on(hass, ent3.entity_id)

    # Test basic turn_on, turn_off, toggle services
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: ent1.entity_id},
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ent2.entity_id},
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)
    assert light.is_on(hass, ent2.entity_id)

    # turn on all lights
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )

    assert light.is_on(hass, ent1.entity_id)
    assert light.is_on(hass, ent2.entity_id)
    assert light.is_on(hass, ent3.entity_id)

    # turn off all lights
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)
    assert not light.is_on(hass, ent2.entity_id)
    assert not light.is_on(hass, ent3.entity_id)

    # turn off all lights by setting brightness to 0
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL, LightServiceArgument.BRIGHTNESS: 0},
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)
    assert not light.is_on(hass, ent2.entity_id)
    assert not light.is_on(hass, ent3.entity_id)

    # toggle all lights
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TOGGLE,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )

    assert light.is_on(hass, ent1.entity_id)
    assert light.is_on(hass, ent2.entity_id)
    assert light.is_on(hass, ent3.entity_id)

    # toggle all lights
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TOGGLE,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)
    assert not light.is_on(hass, ent2.entity_id)
    assert not light.is_on(hass, ent3.entity_id)

    # Ensure all attributes process correctly
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.TRANSITION: 10,
            LightServiceArgument.BRIGHTNESS: 20,
            LightServiceArgument.COLOR_NAME: "blue",
        },
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent2.entity_id,
            LightServiceArgument.EFFECT: "fun_effect",
            LightServiceArgument.RGB_COLOR: (255, 255, 255),
        },
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent3.entity_id,
            LightServiceArgument.FLASH: "short",
            LightServiceArgument.XY_COLOR: (0.4, 0.6),
        },
        blocking=True,
    )

    _, data = ent1.last_call("turn_on")
    assert data == {
        LightServiceArgument.TRANSITION: 10,
        LightServiceArgument.BRIGHTNESS: 20,
        LightServiceArgument.HS_COLOR: (240, 100),
    }

    _, data = ent2.last_call("turn_on")
    assert data == {
        LightServiceArgument.EFFECT: "fun_effect",
        LightServiceArgument.HS_COLOR: (0, 0),
    }

    _, data = ent3.last_call("turn_on")
    assert data == {
        LightServiceArgument.FLASH: "short",
        LightServiceArgument.HS_COLOR: (71.059, 100),
    }

    # Ensure attributes are filtered when light is turned off
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.TRANSITION: 10,
            LightServiceArgument.BRIGHTNESS: 0,
            LightServiceArgument.COLOR_NAME: "blue",
        },
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent2.entity_id,
            LightServiceArgument.BRIGHTNESS: 0,
            LightServiceArgument.RGB_COLOR: (255, 255, 255),
        },
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent3.entity_id,
            LightServiceArgument.BRIGHTNESS: 0,
            LightServiceArgument.XY_COLOR: (0.4, 0.6),
        },
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)
    assert not light.is_on(hass, ent2.entity_id)
    assert not light.is_on(hass, ent3.entity_id)

    _, data = ent1.last_call("turn_off")
    assert data == {LightServiceArgument.TRANSITION: 10}

    _, data = ent2.last_call("turn_off")
    assert data == {}

    _, data = ent3.last_call("turn_off")
    assert data == {}

    # One of the light profiles
    profile = light.Profile("relax", 0.513, 0.413, 144, 0)
    mock_light_profiles[profile.name] = profile

    # Test light profiles
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.PROFILE: profile.name,
        },
        blocking=True,
    )
    # Specify a profile and a brightness attribute to overwrite it
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent2.entity_id,
            LightServiceArgument.PROFILE: profile.name,
            LightServiceArgument.BRIGHTNESS: 100,
            LightServiceArgument.TRANSITION: 1,
        },
        blocking=True,
    )

    _, data = ent1.last_call("turn_on")
    assert data == {
        LightServiceArgument.BRIGHTNESS: profile.brightness,
        LightServiceArgument.HS_COLOR: profile.hs_color,
        LightServiceArgument.TRANSITION: profile.transition,
    }

    _, data = ent2.last_call("turn_on")
    assert data == {
        LightServiceArgument.BRIGHTNESS: 100,
        LightServiceArgument.HS_COLOR: profile.hs_color,
        LightServiceArgument.TRANSITION: 1,
    }

    # Test toggle with parameters
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TOGGLE,
        {
            TargetKey.ENTITY_ID: ent3.entity_id,
            LightServiceArgument.PROFILE: profile.name,
            LightServiceArgument.BRIGHTNESS_PCT: 100,
        },
        blocking=True,
    )

    _, data = ent3.last_call("turn_on")
    assert data == {
        LightServiceArgument.BRIGHTNESS: 255,
        LightServiceArgument.HS_COLOR: profile.hs_color,
        LightServiceArgument.TRANSITION: profile.transition,
    }

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TOGGLE,
        {
            TargetKey.ENTITY_ID: ent3.entity_id,
            LightServiceArgument.TRANSITION: 4,
        },
        blocking=True,
    )

    _, data = ent3.last_call("turn_off")
    assert data == {
        LightServiceArgument.TRANSITION: 4,
    }

    # Test bad data
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ent1.entity_id, LightServiceArgument.PROFILE: -1},
        blocking=True,
    )
    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            light.DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ent2.entity_id,
                LightServiceArgument.XY_COLOR: ["bla-di-bla", 5],
            },
            blocking=True,
        )
    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            light.DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ent3.entity_id,
                LightServiceArgument.RGB_COLOR: [255, None, 2],
            },
            blocking=True,
        )

    _, data = ent1.last_call("turn_on")
    assert data == {}

    _, data = ent2.last_call("turn_on")
    assert data == {}

    _, data = ent3.last_call("turn_on")
    assert data == {}

    # faulty attributes will not trigger a service call
    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            light.DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ent1.entity_id,
                LightServiceArgument.PROFILE: profile.name,
                LightServiceArgument.BRIGHTNESS: "bright",
            },
            blocking=True,
        )
    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            light.DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ent1.entity_id,
                LightServiceArgument.RGB_COLOR: "yellowish",
            },
            blocking=True,
        )

    _, data = ent1.last_call("turn_on")
    assert data == {}

    _, data = ent2.last_call("turn_on")
    assert data == {}


@pytest.mark.parametrize(
    ("profile_name", "last_call", "expected_data"),
    [
        (
            "test",
            "turn_on",
            {
                LightServiceArgument.HS_COLOR: (71.059, 100),
                LightServiceArgument.BRIGHTNESS: 100,
                LightServiceArgument.TRANSITION: 0,
            },
        ),
        (
            "color_no_brightness_no_transition",
            "turn_on",
            {
                LightServiceArgument.HS_COLOR: (71.059, 100),
            },
        ),
        (
            "no color",
            "turn_on",
            {
                LightServiceArgument.BRIGHTNESS: 110,
                LightServiceArgument.TRANSITION: 0,
            },
        ),
        (
            "test_off",
            "turn_off",
            {
                LightServiceArgument.TRANSITION: 0,
            },
        ),
        (
            "no brightness",
            "turn_on",
            {
                LightServiceArgument.HS_COLOR: (71.059, 100),
            },
        ),
        (
            "color_and_brightness",
            "turn_on",
            {
                LightServiceArgument.HS_COLOR: (71.059, 100),
                LightServiceArgument.BRIGHTNESS: 120,
            },
        ),
        (
            "color_and_transition",
            "turn_on",
            {
                LightServiceArgument.HS_COLOR: (71.059, 100),
                LightServiceArgument.TRANSITION: 4.2,
            },
        ),
        (
            "brightness_and_transition",
            "turn_on",
            {
                LightServiceArgument.BRIGHTNESS: 130,
                LightServiceArgument.TRANSITION: 5.3,
            },
        ),
    ],
)
async def test_light_profiles(
    hass: HomeAssistant,
    mock_light_profiles,
    profile_name,
    expected_data,
    last_call,
    mock_light_entities: list[MockLight],
) -> None:
    """Test light profiles."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    profile_mock_data = {
        "test": (0.4, 0.6, 100, 0),
        "color_no_brightness_no_transition": (0.4, 0.6, None, None),
        "no color": (None, None, 110, 0),
        "test_off": (0, 0, 0, 0),
        "no brightness": (0.4, 0.6, None),
        "color_and_brightness": (0.4, 0.6, 120),
        "color_and_transition": (0.4, 0.6, None, 4.2),
        "brightness_and_transition": (None, None, 130, 5.3),
    }
    for name, data in profile_mock_data.items():
        mock_light_profiles[name] = light.Profile(*(name, *data))

    assert await async_setup_component(
        hass, light.DOMAIN, {light.DOMAIN: {CONF_PLATFORM: "test"}}
    )
    await hass.async_block_till_done()

    ent1, _, _ = mock_light_entities
    ent1.supported_color_modes = [light.ColorMode.HS]
    ent1.color_mode = light.ColorMode.HS
    ent1.supported_features = light.LightEntityFeature.TRANSITION

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.PROFILE: profile_name,
        },
        blocking=True,
    )

    _, data = ent1.last_call(last_call)
    if last_call == "turn_on":
        assert light.is_on(hass, ent1.entity_id)
    else:
        assert not light.is_on(hass, ent1.entity_id)
    assert data == expected_data


async def test_default_profiles_group(
    hass: HomeAssistant,
    mock_light_profiles,
    mock_light_entities: list[MockLight],
) -> None:
    """Test default turn-on light profile for all lights."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    assert await async_setup_component(
        hass, light.DOMAIN, {light.DOMAIN: {CONF_PLATFORM: "test"}}
    )
    await hass.async_block_till_done()

    profile = light.Profile("group.all_lights.default", 0.4, 0.6, 99, 2)
    mock_light_profiles[profile.name] = profile

    ent, _, _ = mock_light_entities
    ent.supported_color_modes = [light.ColorMode.HS]
    ent.supported_features = light.LightEntityFeature.TRANSITION
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ent.entity_id},
        blocking=True,
    )

    _, data = ent.last_call("turn_on")
    assert data == {
        LightServiceArgument.HS_COLOR: (71.059, 100),
        LightServiceArgument.BRIGHTNESS: 99,
        LightServiceArgument.TRANSITION: 2,
    }


@pytest.mark.parametrize(
    (
        "extra_call_params",
        "expected_params_state_was_off",
        "expected_params_state_was_on",
    ),
    [
        (
            # No turn on params, should apply profile
            {},
            {
                LightServiceArgument.HS_COLOR: (50.353, 100),
                LightServiceArgument.BRIGHTNESS: 100,
                LightServiceArgument.TRANSITION: 3,
            },
            {
                LightServiceArgument.HS_COLOR: (50.353, 100),
                LightServiceArgument.BRIGHTNESS: 100,
                LightServiceArgument.TRANSITION: 3,
            },
        ),
        (
            # Brightness in turn on params, brightness from profile ignored
            {LightServiceArgument.BRIGHTNESS: 22},
            {
                LightServiceArgument.HS_COLOR: (50.353, 100),
                LightServiceArgument.BRIGHTNESS: 22,
                LightServiceArgument.TRANSITION: 3,
            },
            {
                LightServiceArgument.BRIGHTNESS: 22,
                LightServiceArgument.TRANSITION: 3,
            },
        ),
        (
            # Transition in turn on params, transition from profile ignored
            {LightServiceArgument.TRANSITION: 22},
            {
                LightServiceArgument.HS_COLOR: (50.353, 100),
                LightServiceArgument.BRIGHTNESS: 100,
                LightServiceArgument.TRANSITION: 22,
            },
            {
                LightServiceArgument.TRANSITION: 22,
            },
        ),
        (
            # Color temp in turn on params, color from profile ignored
            {
                LightServiceArgument.COLOR_TEMP_KELVIN: 6500,
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.COLOR_TEMP_KELVIN: 6500,
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.COLOR_TEMP_KELVIN: 6500,
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
        (
            # HS-color in turn on params, color from profile ignored
            {
                LightServiceArgument.HS_COLOR: [70, 80],
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.HS_COLOR: (70, 80),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.HS_COLOR: (70, 80),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
        (
            # RGB-color in turn on params, color from profile ignored
            {
                LightServiceArgument.RGB_COLOR: [1, 2, 3],
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.RGB_COLOR: (1, 2, 3),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.RGB_COLOR: (1, 2, 3),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
        (
            # RGBW-color in turn on params, color from profile ignored
            {
                LightServiceArgument.RGBW_COLOR: [1, 2, 3, 4],
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.RGBW_COLOR: (1, 2, 3, 4),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.RGBW_COLOR: (1, 2, 3, 4),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
        (
            # RGBWW-color in turn on params, color from profile ignored
            {
                LightServiceArgument.RGBWW_COLOR: [1, 2, 3, 4, 5],
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.RGBWW_COLOR: (1, 2, 3, 4, 5),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.RGBWW_COLOR: (1, 2, 3, 4, 5),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
        (
            # XY-color in turn on params, color from profile ignored
            {
                LightServiceArgument.XY_COLOR: [0.4448, 0.4066],
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.XY_COLOR: (0.4448, 0.4066),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.XY_COLOR: (0.4448, 0.4066),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
        (
            # Brightness + transition in turn on params
            {LightServiceArgument.BRIGHTNESS: 11, LightServiceArgument.TRANSITION: 1},
            {
                LightServiceArgument.HS_COLOR: (50.353, 100),
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
            {
                LightServiceArgument.BRIGHTNESS: 11,
                LightServiceArgument.TRANSITION: 1,
            },
        ),
    ],
)
async def test_default_profiles_light(
    hass: HomeAssistant,
    mock_light_profiles,
    extra_call_params,
    expected_params_state_was_off,
    expected_params_state_was_on,
    mock_light_entities: list[MockLight],
) -> None:
    """Test default turn-on light profile for a specific light."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    assert await async_setup_component(
        hass, light.DOMAIN, {light.DOMAIN: {CONF_PLATFORM: "test"}}
    )
    await hass.async_block_till_done()

    profile = light.Profile("group.all_lights.default", 0.3, 0.5, 200, 0)
    mock_light_profiles[profile.name] = profile
    profile = light.Profile("light.ceiling_2.default", 0.6, 0.6, 100, 3)
    mock_light_profiles[profile.name] = profile

    dev = next(filter(lambda x: x.entity_id == "light.ceiling_2", mock_light_entities))
    dev.supported_color_modes = {
        light.ColorMode.COLOR_TEMP,
        light.ColorMode.HS,
        light.ColorMode.RGB,
        light.ColorMode.RGBW,
        light.ColorMode.RGBWW,
        light.ColorMode.XY,
    }
    dev.supported_features = light.LightEntityFeature.TRANSITION
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: dev.entity_id,
            **extra_call_params,
        },
        blocking=True,
    )

    _, data = dev.last_call("turn_on")
    assert data == expected_params_state_was_off

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: dev.entity_id,
            **extra_call_params,
        },
        blocking=True,
    )

    _, data = dev.last_call("turn_on")
    assert data == expected_params_state_was_on

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: dev.entity_id,
        },
        blocking=True,
    )

    _, data = dev.last_call("turn_off")
    assert data == {
        LightServiceArgument.TRANSITION: 3,
    }


async def test_light_context(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mock_light_entities: list[MockLight],
) -> None:
    """Test that light context works."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("light.ceiling")
    assert state is not None

    await hass.services.async_call(
        "light",
        "toggle",
        {"entity_id": state.entity_id},
        blocking=True,
        context=core.Context(user_id=hass_admin_user.id),
    )

    state2 = hass.states.get("light.ceiling")
    assert state2 is not None
    assert state.state != state2.state
    assert state2.context.user_id == hass_admin_user.id


async def test_light_turn_on_auth(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    mock_light_entities: list[MockLight],
) -> None:
    """Test that light context works."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("light.ceiling")
    assert state is not None

    hass_read_only_user.mock_policy({})

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": state.entity_id},
            blocking=True,
            context=core.Context(user_id=hass_read_only_user.id),
        )


async def test_light_brightness_step(hass: HomeAssistant) -> None:
    """Test that light context works."""
    entities = [
        MockLight("Test_0", STATE_ON),
        MockLight("Test_1", STATE_ON),
    ]

    setup_test_component_platform(hass, light.DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {light.ColorMode.BRIGHTNESS}
    entity0.color_mode = light.ColorMode.BRIGHTNESS
    entity0.brightness = 100
    entity1 = entities[1]
    entity1.supported_color_modes = {light.ColorMode.BRIGHTNESS}
    entity1.color_mode = light.ColorMode.BRIGHTNESS
    entity1.brightness = 50
    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state is not None
    assert state.attributes["brightness"] == 100
    state = hass.states.get(entity1.entity_id)
    assert state is not None
    assert state.attributes["brightness"] == 50

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id, entity1.entity_id], "brightness_step": -10},
        blocking=True,
    )

    _, data = entity0.last_call("turn_on")
    assert data["brightness"] == 90  # 100 - 10
    _, data = entity1.last_call("turn_on")
    assert data["brightness"] == 40  # 50 - 10

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity0.entity_id,
            "brightness_step": -126,
        },
        blocking=True,
    )

    assert entity0.state == "off"  # 40 - 126; brightness is 0, light should turn off


async def test_light_brightness_step_pct(hass: HomeAssistant) -> None:
    """Test that percentage based brightness steps work as expected."""
    entity = MockLight("Test_0", STATE_ON)

    setup_test_component_platform(hass, light.DOMAIN, [entity])

    entity.supported_color_modes = {light.ColorMode.BRIGHTNESS}
    entity.color_mode = light.ColorMode.BRIGHTNESS
    entity.brightness = 255
    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.attributes["brightness"] == 255  # 100%

    def reduce_brightness_by_ten_percent():
        return hass.services.async_call(
            "light",
            "turn_on",
            {
                "entity_id": [entity.entity_id],
                "brightness_step_pct": -10,
            },
            blocking=True,
        )

    await reduce_brightness_by_ten_percent()
    _, data = entity.last_call("turn_on")
    assert round(data["brightness"] / 2.55) == 90  # 100% - 10% = 90%

    await reduce_brightness_by_ten_percent()
    _, data = entity.last_call("turn_on")
    assert round(data["brightness"] / 2.55) == 80  # 90% - 10% = 80%

    await reduce_brightness_by_ten_percent()
    _, data = entity.last_call("turn_on")
    assert round(data["brightness"] / 2.55) == 70  # 80% - 10% = 70%


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_light_brightness_pct_conversion(
    hass: HomeAssistant,
    mock_light_entities: list[MockLight],
) -> None:
    """Test that light brightness percent conversion."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    entity = mock_light_entities[0]
    entity.supported_color_modes = {light.ColorMode.BRIGHTNESS}
    entity.color_mode = light.ColorMode.BRIGHTNESS
    entity.brightness = 100
    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.attributes["brightness"] == 100

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, "brightness_pct": 1},
        blocking=True,
    )

    _, data = entity.last_call("turn_on")
    assert data["brightness"] == 3

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, "brightness_pct": 2},
        blocking=True,
    )

    _, data = entity.last_call("turn_on")
    assert data["brightness"] == 5

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, "brightness_pct": 50},
        blocking=True,
    )

    _, data = entity.last_call("turn_on")
    assert data["brightness"] == 128

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, "brightness_pct": 99},
        blocking=True,
    )

    _, data = entity.last_call("turn_on")
    assert data["brightness"] == 252

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, "brightness_pct": 100},
        blocking=True,
    )

    _, data = entity.last_call("turn_on")
    assert data["brightness"] == 255


async def test_profiles(hass: HomeAssistant) -> None:
    """Test profiles loading."""
    profiles = orig_Profiles(hass)
    await profiles.async_initialize()
    assert profiles.data == {
        "concentrate": light.Profile("concentrate", 0.5119, 0.4147, 219, None),
        "energize": light.Profile("energize", 0.368, 0.3686, 203, None),
        "reading": light.Profile("reading", 0.4448, 0.4066, 240, None),
        "relax": light.Profile("relax", 0.5119, 0.4147, 144, None),
    }
    assert profiles.data["concentrate"].hs_color == (35.932, 69.412)
    assert profiles.data["energize"].hs_color == (43.333, 21.176)
    assert profiles.data["reading"].hs_color == (38.88, 49.02)
    assert profiles.data["relax"].hs_color == (35.932, 69.412)


@patch("os.path.isfile", MagicMock(side_effect=(True, False)))
async def test_profile_load_optional_hs_color(hass: HomeAssistant) -> None:
    """Test profile loading with profiles containing no xy color."""

    csv_file = """the first line is skipped
no_color,,,100,1
no_color_no_transition,,,110
color,0.5119,0.4147,120,2
color_no_transition,0.4448,0.4066,130
color_and_brightness,0.4448,0.4066,170,
only_brightness,,,140
only_transition,,,,150
transition_float,,,,1.6
invalid_profile_1,
invalid_color_2,,0.1,1,2
invalid_color_3,,0.1,1
invalid_color_4,0.1,,1,3
invalid_color_5,0.1,,1
invalid_brightness,0,0,256,4
invalid_brightness_2,0,0,256
invalid_no_brightness_no_color_no_transition,,,
"""

    profiles = orig_Profiles(hass)
    with patch("builtins.open", mock_open(read_data=csv_file)):
        await profiles.async_initialize()
        await hass.async_block_till_done()

    assert profiles.data["no_color"].hs_color is None
    assert profiles.data["no_color"].brightness == 100
    assert profiles.data["no_color"].transition == 1

    assert profiles.data["no_color_no_transition"].hs_color is None
    assert profiles.data["no_color_no_transition"].brightness == 110
    assert profiles.data["no_color_no_transition"].transition is None

    assert profiles.data["color"].hs_color == (35.932, 69.412)
    assert profiles.data["color"].brightness == 120
    assert profiles.data["color"].transition == 2

    assert profiles.data["color_no_transition"].hs_color == (38.88, 49.02)
    assert profiles.data["color_no_transition"].brightness == 130
    assert profiles.data["color_no_transition"].transition is None

    assert profiles.data["color_and_brightness"].hs_color == (38.88, 49.02)
    assert profiles.data["color_and_brightness"].brightness == 170
    assert profiles.data["color_and_brightness"].transition is None

    assert profiles.data["only_brightness"].hs_color is None
    assert profiles.data["only_brightness"].brightness == 140
    assert profiles.data["only_brightness"].transition is None

    assert profiles.data["only_transition"].hs_color is None
    assert profiles.data["only_transition"].brightness is None
    assert profiles.data["only_transition"].transition == 150

    assert profiles.data["transition_float"].hs_color is None
    assert profiles.data["transition_float"].brightness is None
    assert profiles.data["transition_float"].transition == 1.6

    for invalid_profile_name in (
        "invalid_profile_1",
        "invalid_color_2",
        "invalid_color_3",
        "invalid_color_4",
        "invalid_color_5",
        "invalid_brightness",
        "invalid_brightness_2",
        "invalid_no_brightness_no_color_no_transition",
    ):
        assert invalid_profile_name not in profiles.data


async def test_light_service_call_rgbw(hass: HomeAssistant) -> None:
    """Test rgbw functionality in service calls."""
    entity0 = MockLight("Test_rgbw", STATE_ON)
    entity0.supported_color_modes = {light.ColorMode.RGBW}
    entity0.color_mode = light.ColorMode.RGBW

    setup_test_component_platform(hass, light.DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.RGBW]

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [entity0.entity_id, entity0.entity_id],
            "brightness_pct": 100,
            "rgbw_color": (10, 20, 30, 40),
        },
        blocking=True,
    )

    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "rgbw_color": (10, 20, 30, 40)}


async def test_light_state_off(hass: HomeAssistant) -> None:
    """Test rgbw color conversion in state updates."""
    entities = [
        MockLight("Test_onoff", STATE_OFF),
        MockLight("Test_brightness", STATE_OFF),
        MockLight("Test_ct", STATE_OFF),
        MockLight("Test_rgbw", STATE_OFF),
    ]
    setup_test_component_platform(hass, light.DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {light.ColorMode.ONOFF}
    entity1 = entities[1]
    entity1.supported_color_modes = {light.ColorMode.BRIGHTNESS}
    entity2 = entities[2]
    entity2.supported_color_modes = {light.ColorMode.COLOR_TEMP}
    entity3 = entities[3]
    entity3.supported_color_modes = {light.ColorMode.RGBW}

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes == {
        "color_mode": None,
        "friendly_name": "Test_onoff",
        "supported_color_modes": [light.ColorMode.ONOFF],
        "supported_features": 0,
    }

    state = hass.states.get(entity1.entity_id)
    assert state.attributes == {
        "color_mode": None,
        "friendly_name": "Test_brightness",
        "supported_color_modes": [light.ColorMode.BRIGHTNESS],
        "supported_features": 0,
        "brightness": None,
    }

    state = hass.states.get(entity2.entity_id)
    assert state.attributes == {
        "color_mode": None,
        "friendly_name": "Test_ct",
        "supported_color_modes": [light.ColorMode.COLOR_TEMP],
        "supported_features": 0,
        "brightness": None,
        "color_temp_kelvin": None,
        "hs_color": None,
        "rgb_color": None,
        "xy_color": None,
        "max_color_temp_kelvin": 6535,
        "min_color_temp_kelvin": 2000,
    }

    state = hass.states.get(entity3.entity_id)
    assert state.attributes == {
        "color_mode": None,
        "friendly_name": "Test_rgbw",
        "supported_color_modes": [light.ColorMode.RGBW],
        "supported_features": 0,
        "brightness": None,
        "rgbw_color": None,
        "hs_color": None,
        "rgb_color": None,
        "xy_color": None,
    }


async def test_light_state_rgbw(hass: HomeAssistant) -> None:
    """Test rgbw color conversion in state updates."""
    entity0 = MockLight("Test_rgbw", STATE_ON)
    setup_test_component_platform(hass, light.DOMAIN, [entity0])

    entity0.brightness = 255
    entity0.supported_color_modes = {light.ColorMode.RGBW}
    entity0.color_mode = light.ColorMode.RGBW
    entity0.hs_color = "Invalid"  # Should be ignored
    entity0.rgb_color = "Invalid"  # Should be ignored
    entity0.rgbw_color = (1, 2, 3, 4)
    entity0.rgbww_color = "Invalid"  # Should be ignored
    entity0.xy_color = "Invalid"  # Should be ignored

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes == {
        "color_mode": light.ColorMode.RGBW,
        "friendly_name": "Test_rgbw",
        "supported_color_modes": [light.ColorMode.RGBW],
        "supported_features": 0,
        "hs_color": (240.0, 25.0),
        "rgb_color": (3, 3, 4),
        "rgbw_color": (1, 2, 3, 4),
        "xy_color": (0.301, 0.295),
        "brightness": 255,
    }


async def test_light_state_rgbww(hass: HomeAssistant) -> None:
    """Test rgbww color conversion in state updates."""
    entity0 = MockLight("Test_rgbww", STATE_ON)
    setup_test_component_platform(hass, light.DOMAIN, [entity0])

    entity0.supported_color_modes = {light.ColorMode.RGBWW}
    entity0.color_mode = light.ColorMode.RGBWW
    entity0.hs_color = "Invalid"  # Should be ignored
    entity0.rgb_color = "Invalid"  # Should be ignored
    entity0.rgbw_color = "Invalid"  # Should be ignored
    entity0.rgbww_color = (1, 2, 3, 4, 5)
    entity0.xy_color = "Invalid"  # Should be ignored
    entity0.brightness = 255

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes == {
        "color_mode": light.ColorMode.RGBWW,
        "friendly_name": "Test_rgbww",
        "supported_color_modes": [light.ColorMode.RGBWW],
        "supported_features": 0,
        "hs_color": (60.0, 20.0),
        "rgb_color": (5, 5, 4),
        "rgbww_color": (1, 2, 3, 4, 5),
        "xy_color": (0.339, 0.354),
        "brightness": 255,
    }


async def test_light_service_call_color_conversion(hass: HomeAssistant) -> None:
    """Test color conversion in service calls."""
    entities = [
        MockLight("Test_hs", STATE_ON),
        MockLight("Test_rgb", STATE_ON),
        MockLight("Test_xy", STATE_ON),
        MockLight("Test_all", STATE_ON),
        MockLight("Test_rgbw", STATE_ON),
        MockLight("Test_rgbww", STATE_ON),
        MockLight("Test_temperature", STATE_ON),
    ]
    setup_test_component_platform(hass, light.DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {light.ColorMode.HS}
    entity0.color_mode = light.ColorMode.HS

    entity1 = entities[1]
    entity1.supported_color_modes = {light.ColorMode.RGB}
    entity1.color_mode = light.ColorMode.RGB

    entity2 = entities[2]
    entity2.supported_color_modes = {light.ColorMode.XY}
    entity2.color_mode = light.ColorMode.XY

    entity3 = entities[3]
    entity3.supported_color_modes = {
        light.ColorMode.HS,
        light.ColorMode.RGB,
        light.ColorMode.XY,
    }
    entity3.color_mode = light.ColorMode.HS

    entity4 = entities[4]
    entity4.supported_color_modes = {light.ColorMode.RGBW}
    entity4.color_mode = light.ColorMode.RGBW

    entity5 = entities[5]
    entity5.supported_color_modes = {light.ColorMode.RGBWW}
    entity5.color_mode = light.ColorMode.RGBWW

    entity6 = entities[6]
    entity6.supported_color_modes = {light.ColorMode.COLOR_TEMP}
    entity6.color_mode = light.ColorMode.COLOR_TEMP

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.HS]

    state = hass.states.get(entity1.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.RGB]

    state = hass.states.get(entity2.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.XY]

    state = hass.states.get(entity3.entity_id)
    assert state.attributes["supported_color_modes"] == [
        light.ColorMode.HS,
        light.ColorMode.RGB,
        light.ColorMode.XY,
    ]

    state = hass.states.get(entity4.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.RGBW]

    state = hass.states.get(entity5.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.RGBWW]

    state = hass.states.get(entity6.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.COLOR_TEMP]

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 100,
            "hs_color": (240, 100),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (240.0, 100.0)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 255, "rgb_color": (0, 0, 255)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 255, "xy_color": (0.136, 0.04)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (240.0, 100.0)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 255, "rgbw_color": (0, 0, 255, 0)}
    _, data = entity5.last_call("turn_on")
    assert data == {"brightness": 255, "rgbww_color": (0, 0, 255, 0, 0)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 2000}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 100,
            "hs_color": (240, 0),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (240.0, 0.0)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 255, "rgb_color": (255, 255, 255)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 255, "xy_color": (0.323, 0.329)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (240.0, 0.0)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 255, "rgbw_color": (0, 0, 0, 255)}
    _, data = entity5.last_call("turn_on")
    # The midpoint of the white channels is warm, compensated by adding green + blue
    assert data == {"brightness": 255, "rgbww_color": (0, 76, 141, 255, 255)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 5962}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "rgb_color": (128, 0, 0),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (0.0, 100.0)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (128, 0, 0)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.701, 0.299)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (128, 0, 0)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (128, 0, 0, 0)}
    _, data = entity5.last_call("turn_on")
    assert data == {"brightness": 128, "rgbww_color": (128, 0, 0, 0, 0)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 6279}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "rgb_color": (255, 255, 255),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (0.0, 0.0)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 255, 255)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.323, 0.329)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 255, 255)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (0, 0, 0, 255)}
    _, data = entity5.last_call("turn_on")
    # The midpoint the white channels is warm, compensated by adding green + blue
    assert data == {"brightness": 128, "rgbww_color": (0, 76, 141, 255, 255)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 5962}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "xy_color": (0.1, 0.8),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (125.176, 100.0)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (0, 255, 22)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.1, 0.8)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.1, 0.8)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (0, 255, 22, 0)}
    _, data = entity5.last_call("turn_on")
    assert data == {"brightness": 128, "rgbww_color": (0, 255, 22, 0, 0)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 6535}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "xy_color": (0.323, 0.329),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (0.0, 0.392)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 254, 254)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.323, 0.329)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.323, 0.329)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (1, 0, 0, 255)}
    _, data = entity5.last_call("turn_on")
    # The midpoint the white channels is warm, compensated by adding green + blue
    assert data == {"brightness": 128, "rgbww_color": (0, 75, 140, 255, 255)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 5962}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "rgbw_color": (128, 0, 0, 64),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (0.0, 66.406)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (128, 43, 43)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.592, 0.308)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (128, 43, 43)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (128, 0, 0, 64)}
    _, data = entity5.last_call("turn_on")
    # The midpoint the white channels is warm, compensated by adding green + blue
    assert data == {"brightness": 128, "rgbww_color": (128, 0, 30, 117, 117)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 3011}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "rgbw_color": (255, 255, 255, 255),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (0.0, 0.0)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 255, 255)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.323, 0.329)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 255, 255)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (255, 255, 255, 255)}
    _, data = entity5.last_call("turn_on")
    # The midpoint the white channels is warm, compensated by adding green + blue
    assert data == {"brightness": 128, "rgbww_color": (0, 76, 141, 255, 255)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 5962}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "rgbww_color": (128, 0, 0, 64, 32),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (4.118, 79.688)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (128, 33, 26)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.639, 0.312)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (128, 33, 26)}
    _, data = entity4.last_call("turn_on")
    assert data == {"brightness": 128, "rgbw_color": (128, 9, 0, 33)}
    _, data = entity5.last_call("turn_on")
    assert data == {"brightness": 128, "rgbww_color": (128, 0, 0, 64, 32)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 3845}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
                entity3.entity_id,
                entity4.entity_id,
                entity5.entity_id,
                entity6.entity_id,
            ],
            "brightness_pct": 50,
            "rgbww_color": (255, 255, 255, 255, 255),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "hs_color": (27.429, 27.451)}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 217, 185)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 128, "xy_color": (0.396, 0.359)}
    _, data = entity3.last_call("turn_on")
    assert data == {"brightness": 128, "rgb_color": (255, 217, 185)}
    _, data = entity4.last_call("turn_on")
    # The midpoint the white channels is warm, compensated by decreasing green + blue
    assert data == {"brightness": 128, "rgbw_color": (96, 44, 0, 255)}
    _, data = entity5.last_call("turn_on")
    assert data == {"brightness": 128, "rgbww_color": (255, 255, 255, 255, 255)}
    _, data = entity6.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 3451}


@pytest.mark.parametrize(
    "color_input",
    [
        pytest.param(
            {"color_name": "maroon"},
            id="color_name",
        ),
        pytest.param(
            {"rgb_color": color_util.RGBColor(128, 0, 0)},
            id="rgb_color_named_tuple",
        ),
    ],
)
async def test_light_turn_on_rgb_color_is_plain_tuple(
    hass: HomeAssistant,
    color_input: dict[str, Any],
) -> None:
    """Test that rgb_color passed to entity turn_on is always a plain tuple.

    Covers two input paths that both resolve to the same RGB value (128, 0, 0):
    - color_name: goes through color_name_to_rgb (returns RGBColor NamedTuple),
      bypassing the service schema probatio.Coerce(tuple) coercion.
    - rgb_color: RGBColor NamedTuple passed directly, converted by the schema.
    """
    entities = [
        MockLight("Test_hs", STATE_ON, supported_color_modes={light.ColorMode.HS}),
        MockLight("Test_rgb", STATE_ON, supported_color_modes={light.ColorMode.RGB}),
        MockLight("Test_xy", STATE_ON, supported_color_modes={light.ColorMode.XY}),
        MockLight(
            "Test_all",
            STATE_ON,
            supported_color_modes={
                light.ColorMode.HS,
                light.ColorMode.RGB,
                light.ColorMode.XY,
            },
        ),
        MockLight("Test_rgbw", STATE_ON, supported_color_modes={light.ColorMode.RGBW}),
        MockLight(
            "Test_rgbww", STATE_ON, supported_color_modes={light.ColorMode.RGBWW}
        ),
    ]
    setup_test_component_platform(hass, light.DOMAIN, entities)

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [entity.entity_id for entity in entities],
            "brightness_pct": 25,
            **color_input,
        },
        blocking=True,
    )
    _, data = entities[0].last_call("turn_on")
    assert data == {"brightness": 64, "hs_color": (0.0, 100.0)}
    _, data = entities[1].last_call("turn_on")
    assert data == {"brightness": 64, "rgb_color": (128, 0, 0)}
    assert type(data["rgb_color"]) is tuple
    _, data = entities[2].last_call("turn_on")
    assert data == {"brightness": 64, "xy_color": (0.701, 0.299)}
    _, data = entities[3].last_call("turn_on")
    assert data == {"brightness": 64, "rgb_color": (128, 0, 0)}
    assert type(data["rgb_color"]) is tuple
    _, data = entities[4].last_call("turn_on")
    assert data == {"brightness": 64, "rgbw_color": (128, 0, 0, 0)}
    _, data = entities[5].last_call("turn_on")
    assert data == {"brightness": 64, "rgbww_color": (128, 0, 0, 0, 0)}


async def test_light_service_call_color_temp_emulation(hass: HomeAssistant) -> None:
    """Test color conversion in service calls."""
    entities = [
        MockLight("Test_hs_ct", STATE_ON),
        MockLight("Test_hs", STATE_ON),
        MockLight("Test_hs_white", STATE_ON),
    ]
    setup_test_component_platform(hass, light.DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {light.ColorMode.COLOR_TEMP, light.ColorMode.HS}
    entity0.color_mode = light.ColorMode.COLOR_TEMP

    entity1 = entities[1]
    entity1.supported_color_modes = {light.ColorMode.HS}
    entity1.color_mode = light.ColorMode.HS

    entity2 = entities[2]
    entity2.supported_color_modes = {light.ColorMode.HS, light.ColorMode.WHITE}
    entity2.color_mode = light.ColorMode.HS

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes["supported_color_modes"] == [
        light.ColorMode.COLOR_TEMP,
        light.ColorMode.HS,
    ]

    state = hass.states.get(entity1.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.HS]

    state = hass.states.get(entity2.entity_id)
    assert state.attributes["supported_color_modes"] == [
        light.ColorMode.HS,
        light.ColorMode.WHITE,
    ]

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
                entity2.entity_id,
            ],
            "brightness_pct": 100,
            "color_temp_kelvin": 5000,
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 5000}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (27.001, 19.243)}
    _, data = entity2.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (27.001, 19.243)}


async def test_light_service_call_color_temp_conversion(hass: HomeAssistant) -> None:
    """Test color temp conversion in service calls."""
    entities = [
        MockLight("Test_rgbww_ct", STATE_ON),
        MockLight("Test_rgbww", STATE_ON),
    ]
    setup_test_component_platform(hass, light.DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {
        light.ColorMode.COLOR_TEMP,
        light.ColorMode.RGBWW,
    }
    entity0.color_mode = light.ColorMode.COLOR_TEMP

    entity1 = entities[1]
    entity1.supported_color_modes = {light.ColorMode.RGBWW}
    entity1.color_mode = light.ColorMode.RGBWW
    assert entity1.min_color_temp_kelvin == 2000
    assert entity1.max_color_temp_kelvin == 6535

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes["supported_color_modes"] == [
        light.ColorMode.COLOR_TEMP,
        light.ColorMode.RGBWW,
    ]
    assert state.attributes["min_color_temp_kelvin"] == 2000
    assert state.attributes["max_color_temp_kelvin"] == 6535

    state = hass.states.get(entity1.entity_id)
    assert state.attributes["supported_color_modes"] == [light.ColorMode.RGBWW]

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
            ],
            "brightness_pct": 100,
            "color_temp_kelvin": 6535,
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 6535}
    _, data = entity1.last_call("turn_on")
    # Home Assistant uses RGBCW so a mireds of 153 should be
    # maximum cold at 100% brightness so 255
    assert data == {"brightness": 255, "rgbww_color": (0, 0, 0, 255, 0)}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
            ],
            "brightness_pct": 50,
            "color_temp_kelvin": 2000,
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 128, "color_temp_kelvin": 2000}
    _, data = entity1.last_call("turn_on")
    # Home Assistant uses RGBCW so a mireds of 500 should be
    # maximum warm at 50% brightness so 128
    assert data == {"brightness": 128, "rgbww_color": (0, 0, 0, 0, 128)}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
            ],
            "brightness_pct": 100,
            "color_temp_kelvin": 3058,
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 3058}
    _, data = entity1.last_call("turn_on")
    # Home Assistant uses RGBCW so a mireds of 328 should be the
    # midway point at 100% brightness so 127 (rounding), 128
    assert data == {"brightness": 255, "rgbww_color": (0, 0, 0, 127, 128)}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
            ],
            "brightness_pct": 100,
            "color_temp_kelvin": 4166,
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 4166}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 255, "rgbww_color": (0, 0, 0, 191, 64)}

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [
                entity0.entity_id,
                entity1.entity_id,
            ],
            "brightness_pct": 100,
            "color_temp_kelvin": 2439,
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "color_temp_kelvin": 2439}
    _, data = entity1.last_call("turn_on")
    assert data == {"brightness": 255, "rgbww_color": (0, 0, 0, 66, 189)}


@pytest.mark.parametrize(
    ("service_data", "expected"),
    [
        pytest.param(
            {"brightness_pct": 100, "color_temp_kelvin": 1000},
            {"brightness": 255, "rgbww_color": (0, 0, 0, 0, 255)},
            id="warmer_than_min",
        ),
        pytest.param(
            {"brightness_pct": 100, "color_temp_kelvin": 9000},
            {"brightness": 255, "rgbww_color": (0, 0, 0, 255, 0)},
            id="colder_than_max",
        ),
        pytest.param(
            {"color_temp_kelvin": 6535},
            {"rgbww_color": (0, 0, 0, 255, 0)},
            id="no_brightness",
        ),
    ],
)
async def test_light_service_call_color_temp_conversion_rgbww_only(
    hass: HomeAssistant, service_data: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test color temp conversion for a light which only supports rgbww."""
    entity = MockLight("Test_rgbww", STATE_ON)
    entity.supported_color_modes = {light.ColorMode.RGBWW}
    entity.color_mode = light.ColorMode.RGBWW
    setup_test_component_platform(hass, light.DOMAIN, [entity])

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()
    assert entity.brightness is None

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, **service_data},
        blocking=True,
    )
    _, data = entity.last_call("turn_on")
    assert data == expected


@pytest.mark.parametrize(
    ("service_data", "expected"),
    [
        pytest.param(
            {"xy_color": (0.4, 0.1858)},
            {"color_temp_kelvin": 6535},
            id="xy_at_pole",
        ),
        pytest.param(
            {"xy_color": (0.4, 0.185)},
            {"color_temp_kelvin": 6535},
            id="xy_colder_than_max",
        ),
        pytest.param(
            {"xy_color": (0.4, 0.19)},
            {"color_temp_kelvin": 2000},
            id="xy_warmer_than_min",
        ),
        pytest.param(
            {"rgb_color": (255, 0, 200)},
            {"color_temp_kelvin": 2000},
            id="rgb_warmer_than_min",
        ),
        pytest.param(
            {"hs_color": (320, 100)},
            {"color_temp_kelvin": 2000},
            id="hs_warmer_than_min",
        ),
    ],
)
async def test_light_service_call_color_temp_conversion_out_of_range(
    hass: HomeAssistant, service_data: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test colors far from white are converted to the light's color temp range."""
    entity = MockLight("Test_temperature", STATE_ON)
    entity.supported_color_modes = {light.ColorMode.COLOR_TEMP}
    entity.color_mode = light.ColorMode.COLOR_TEMP
    setup_test_component_platform(hass, light.DOMAIN, [entity])

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity.entity_id, **service_data},
        blocking=True,
    )
    _, data = entity.last_call("turn_on")
    assert data == expected


async def test_light_service_call_white_mode(hass: HomeAssistant) -> None:
    """Test color_mode white in service calls."""
    entity0 = MockLight("Test_white", STATE_ON)
    entity0.supported_color_modes = {light.ColorMode.HS, light.ColorMode.WHITE}
    entity0.color_mode = light.ColorMode.HS
    setup_test_component_platform(hass, light.DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes["supported_color_modes"] == [
        light.ColorMode.HS,
        light.ColorMode.WHITE,
    ]

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [entity0.entity_id],
            "brightness_pct": 100,
            "hs_color": (240, 100),
        },
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"brightness": 255, "hs_color": (240.0, 100.0)}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "white": 50},
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"white": 50}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "white": 0},
        blocking=True,
    )
    _, data = entity0.last_call("turn_off")
    assert data == {}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "brightness_pct": 100, "white": 50},
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"white": 255}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "brightness": 100, "white": 0},
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"white": 100}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "brightness_pct": 0, "white": 50},
        blocking=True,
    )
    _, data = entity0.last_call("turn_off")
    assert data == {}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "white": True},
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"white": 100}

    entity0.calls = []
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], "brightness_pct": 50, "white": True},
        blocking=True,
    )
    _, data = entity0.last_call("turn_on")
    assert data == {"white": 128}


async def test_light_state_color_conversion(hass: HomeAssistant) -> None:
    """Test color conversion in state updates."""
    entities = [
        MockLight("Test_hs", STATE_ON),
        MockLight("Test_rgb", STATE_ON),
        MockLight("Test_xy", STATE_ON),
    ]
    setup_test_component_platform(hass, light.DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {light.ColorMode.HS}
    entity0.color_mode = light.ColorMode.HS
    entity0.hs_color = (240, 100)
    entity0.rgb_color = "Invalid"  # Should be ignored
    entity0.xy_color = "Invalid"  # Should be ignored

    entity1 = entities[1]
    entity1.supported_color_modes = {light.ColorMode.RGB}
    entity1.color_mode = light.ColorMode.RGB
    entity1.hs_color = "Invalid"  # Should be ignored
    entity1.rgb_color = (128, 0, 0)
    entity1.xy_color = "Invalid"  # Should be ignored

    entity2 = entities[2]
    entity2.supported_color_modes = {light.ColorMode.XY}
    entity2.color_mode = light.ColorMode.XY
    entity2.hs_color = "Invalid"  # Should be ignored
    entity2.rgb_color = "Invalid"  # Should be ignored
    entity2.xy_color = (0.1, 0.8)

    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes["color_mode"] == light.ColorMode.HS
    assert state.attributes["hs_color"] == (240, 100)
    assert state.attributes["rgb_color"] == (0, 0, 255)
    assert state.attributes["xy_color"] == (0.136, 0.04)

    state = hass.states.get(entity1.entity_id)
    assert state.attributes["color_mode"] == light.ColorMode.RGB
    assert state.attributes["hs_color"] == (0.0, 100.0)
    assert state.attributes["rgb_color"] == (128, 0, 0)
    assert state.attributes["xy_color"] == (0.701, 0.299)

    state = hass.states.get(entity2.entity_id)
    assert state.attributes["color_mode"] == light.ColorMode.XY
    assert state.attributes["hs_color"] == (125.176, 100.0)
    assert state.attributes["rgb_color"] == (0, 255, 22)
    assert state.attributes["xy_color"] == (0.1, 0.8)


async def test_services_filter_parameters(
    hass: HomeAssistant,
    mock_light_profiles,
    mock_light_entities: list[MockLight],
) -> None:
    """Test turn_on and turn_off filters unsupported parameters."""
    setup_test_component_platform(hass, light.DOMAIN, mock_light_entities)

    assert await async_setup_component(
        hass, light.DOMAIN, {light.DOMAIN: {CONF_PLATFORM: "test"}}
    )
    await hass.async_block_till_done()

    ent1, _, _ = mock_light_entities

    # turn off the light by setting brightness to 0, this should work even if the light
    # doesn't support brightness
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL},
        blocking=True,
    )
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_MATCH_ALL, LightServiceArgument.BRIGHTNESS: 0},
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)

    # Ensure all unsupported attributes are filtered when light is turned on
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.BRIGHTNESS: 0,
            LightServiceArgument.EFFECT: "fun_effect",
            LightServiceArgument.FLASH: "short",
            LightServiceArgument.TRANSITION: 10,
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: 6535,
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.HS_COLOR: (0, 0),
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.RGB_COLOR: (0, 0, 0),
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.RGBW_COLOR: (0, 0, 0, 0),
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.RGBWW_COLOR: (0, 0, 0, 0, 0),
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.XY_COLOR: (0, 0),
        },
        blocking=True,
    )
    _, data = ent1.last_call("turn_on")
    assert data == {}

    # Ensure all unsupported attributes are filtered when light is turned off
    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.BRIGHTNESS: 0,
            LightServiceArgument.EFFECT: "fun_effect",
            LightServiceArgument.FLASH: "short",
            LightServiceArgument.TRANSITION: 10,
        },
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)

    _, data = ent1.last_call("turn_off")
    assert data == {}

    await hass.services.async_call(
        light.DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: ent1.entity_id,
            LightServiceArgument.FLASH: "short",
            LightServiceArgument.TRANSITION: 10,
        },
        blocking=True,
    )

    assert not light.is_on(hass, ent1.entity_id)

    _, data = ent1.last_call("turn_off")
    assert data == {}


def test_valid_supported_color_modes() -> None:
    """Test valid_supported_color_modes."""
    supported = {light.ColorMode.HS}
    assert light.valid_supported_color_modes(supported) == supported

    # Supported color modes must not be empty
    supported = set()
    with pytest.raises(probatio.Error):
        light.valid_supported_color_modes(supported)

    # ColorMode.WHITE must be combined with a color mode supporting color
    supported = {light.ColorMode.WHITE}
    with pytest.raises(probatio.Error):
        light.valid_supported_color_modes(supported)

    supported = {light.ColorMode.WHITE, light.ColorMode.COLOR_TEMP}
    with pytest.raises(probatio.Error):
        light.valid_supported_color_modes(supported)

    supported = {light.ColorMode.WHITE, light.ColorMode.HS}
    assert light.valid_supported_color_modes(supported) == supported

    # ColorMode.ONOFF must be the only supported mode
    supported = {light.ColorMode.ONOFF}
    assert light.valid_supported_color_modes(supported) == supported

    supported = {light.ColorMode.ONOFF, light.ColorMode.COLOR_TEMP}
    with pytest.raises(probatio.Error):
        light.valid_supported_color_modes(supported)

    # ColorMode.BRIGHTNESS must be the only supported mode
    supported = {light.ColorMode.BRIGHTNESS}
    assert light.valid_supported_color_modes(supported) == supported

    supported = {light.ColorMode.BRIGHTNESS, light.ColorMode.COLOR_TEMP}
    with pytest.raises(probatio.Error):
        light.valid_supported_color_modes(supported)


def test_filter_supported_color_modes() -> None:
    """Test filter_supported_color_modes."""
    supported = {light.ColorMode.HS}
    assert light.filter_supported_color_modes(supported) == supported

    # Supported color modes must not be empty
    supported = set()
    with pytest.raises(HomeAssistantError):
        light.filter_supported_color_modes(supported)

    # ColorMode.WHITE must be combined with a color mode supporting color
    supported = {light.ColorMode.WHITE}
    with pytest.raises(HomeAssistantError):
        light.filter_supported_color_modes(supported)

    supported = {light.ColorMode.WHITE, light.ColorMode.COLOR_TEMP}
    with pytest.raises(HomeAssistantError):
        light.filter_supported_color_modes(supported)

    supported = {light.ColorMode.WHITE, light.ColorMode.HS}
    assert light.filter_supported_color_modes(supported) == supported

    # ColorMode.ONOFF will be removed if combined with other modes
    supported = {light.ColorMode.ONOFF}
    assert light.filter_supported_color_modes(supported) == supported

    supported = {light.ColorMode.ONOFF, light.ColorMode.COLOR_TEMP}
    assert light.filter_supported_color_modes(supported) == {light.ColorMode.COLOR_TEMP}

    # ColorMode.BRIGHTNESS will be removed if combined with other modes
    supported = {light.ColorMode.BRIGHTNESS}
    assert light.filter_supported_color_modes(supported) == supported

    supported = {light.ColorMode.BRIGHTNESS, light.ColorMode.COLOR_TEMP}
    assert light.filter_supported_color_modes(supported) == {light.ColorMode.COLOR_TEMP}

    # ColorMode.BRIGHTNESS has priority over ColorMode.ONOFF
    supported = {light.ColorMode.ONOFF, light.ColorMode.BRIGHTNESS}
    assert light.filter_supported_color_modes(supported) == {light.ColorMode.BRIGHTNESS}


@pytest.mark.parametrize(
    ("color_mode", "supported_color_modes", "error_expected"),
    [
        (None, {light.ColorMode.ONOFF}, True),
        (light.ColorMode.ONOFF, {light.ColorMode.ONOFF}, False),
    ],
)
async def test_report_no_color_mode(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    color_mode: str,
    supported_color_modes: set[str],
    error_expected: bool,
) -> None:
    """Test a light setting no color mode."""

    class MockLightEntityEntity(light.LightEntity):
        _attr_color_mode = color_mode
        _attr_is_on = True
        _attr_supported_features = light.LightEntityFeature.EFFECT
        _attr_supported_color_modes = supported_color_modes

    entity = MockLightEntityEntity()
    platform = MockEntityPlatform(hass, domain="test", platform_name="test")
    await platform.async_add_entities([entity])
    raised_error = ""
    try:
        entity._async_calculate_state()
    except HomeAssistantError as err:
        raised_error = str(err)
    expected_error = "does not report a color mode"
    assert (expected_error in raised_error) is error_expected


@pytest.mark.parametrize(
    ("color_mode", "supported_color_modes", "error_expected"),
    [
        (light.ColorMode.ONOFF, None, True),
        (light.ColorMode.ONOFF, {light.ColorMode.ONOFF}, False),
    ],
)
async def test_report_no_color_modes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    color_mode: str,
    supported_color_modes: set[str],
    error_expected: bool,
) -> None:
    """Test a light setting no color mode."""

    class MockLightEntityEntity(light.LightEntity):
        _attr_color_mode = color_mode
        _attr_is_on = True
        _attr_supported_features = light.LightEntityFeature.EFFECT
        _attr_supported_color_modes = supported_color_modes

    entity = MockLightEntityEntity()
    platform = MockEntityPlatform(hass, domain="test", platform_name="test")
    await platform.async_add_entities([entity])
    raised_error = ""
    try:
        entity._async_calculate_state()
    except HomeAssistantError as err:
        raised_error = str(err)
    expected_error = "does not set supported color modes"
    assert (expected_error in raised_error) is error_expected


@pytest.mark.parametrize(
    ("color_mode", "supported_color_modes", "effect", "error_expected"),
    [
        (light.ColorMode.ONOFF, {light.ColorMode.ONOFF}, None, False),
        # A light which supports brightness should not set its color mode to on_off
        (light.ColorMode.ONOFF, {light.ColorMode.BRIGHTNESS}, None, True),
        (light.ColorMode.ONOFF, {light.ColorMode.BRIGHTNESS}, light.EFFECT_OFF, True),
        # Unless it renders an effect
        (light.ColorMode.ONOFF, {light.ColorMode.BRIGHTNESS}, "effect", False),
        (light.ColorMode.BRIGHTNESS, {light.ColorMode.BRIGHTNESS}, "effect", False),
        (light.ColorMode.BRIGHTNESS, {light.ColorMode.BRIGHTNESS}, None, False),
        # A light which supports color should not set its color mode to brightnes
        (light.ColorMode.BRIGHTNESS, {light.ColorMode.HS}, None, True),
        (light.ColorMode.BRIGHTNESS, {light.ColorMode.HS}, light.EFFECT_OFF, True),
        (light.ColorMode.ONOFF, {light.ColorMode.HS}, None, True),
        (light.ColorMode.ONOFF, {light.ColorMode.HS}, light.EFFECT_OFF, True),
        # Unless it renders an effect
        (light.ColorMode.BRIGHTNESS, {light.ColorMode.HS}, "effect", False),
        (light.ColorMode.ONOFF, {light.ColorMode.HS}, "effect", False),
        (light.ColorMode.HS, {light.ColorMode.HS}, "effect", False),
        # A light which supports brightness should not set its color mode to hs even
        # if rendering an effect
        (light.ColorMode.HS, {light.ColorMode.BRIGHTNESS}, "effect", True),
    ],
)
async def test_report_invalid_color_mode(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    color_mode: str,
    supported_color_modes: set[str],
    effect: str | None,
    error_expected: bool,
) -> None:
    """Test a light setting an invalid color mode."""

    class MockLightEntityEntity(light.LightEntity):
        _attr_color_mode = color_mode
        _attr_effect = effect
        _attr_is_on = True
        _attr_supported_features = light.LightEntityFeature.EFFECT
        _attr_supported_color_modes = supported_color_modes

    entity = MockLightEntityEntity()
    platform = MockEntityPlatform(hass, domain="test", platform_name="test")
    await platform.async_add_entities([entity])
    raised_error = ""
    try:
        entity._async_calculate_state()
    except HomeAssistantError as err:
        raised_error = str(err)
    expected_error = f"set to unsupported color mode {color_mode}"
    assert (expected_error in raised_error) is error_expected


@pytest.mark.parametrize(
    ("color_mode", "supported_color_modes", "platform_name", "error_expected"),
    [
        (
            light.ColorMode.ONOFF,
            {light.ColorMode.ONOFF},
            "test",
            False,
        ),
        (
            light.ColorMode.ONOFF,
            {light.ColorMode.ONOFF, light.ColorMode.BRIGHTNESS},
            "test",
            True,
        ),
        (
            light.ColorMode.HS,
            {light.ColorMode.HS, light.ColorMode.BRIGHTNESS},
            "test",
            True,
        ),
        (
            light.ColorMode.HS,
            {light.ColorMode.COLOR_TEMP, light.ColorMode.HS},
            "test",
            False,
        ),
    ],
)
def test_report_invalid_color_modes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    color_mode: str,
    supported_color_modes: set[str],
    platform_name: str,
    error_expected: bool,
) -> None:
    """Test a light setting an invalid color mode."""

    class MockLightEntityEntity(light.LightEntity):
        _attr_color_mode = color_mode
        _attr_is_on = True
        _attr_supported_features = light.LightEntityFeature.EFFECT
        _attr_supported_color_modes = supported_color_modes
        platform = MockEntityPlatform(hass, platform_name=platform_name)

    entity = MockLightEntityEntity()
    raised_error = ""
    try:
        entity._async_calculate_state()
    except HomeAssistantError as err:
        raised_error = str(err)
    expected_error = "sets invalid supported color modes"
    assert (expected_error in raised_error) is error_expected


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(light, id="light"),
        pytest.param(light.const, id="light.const"),
    ],
)
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(LightServiceArgument.BRIGHTNESS_PCT, id="ATTR_BRIGHTNESS_PCT"),
        pytest.param(LightServiceArgument.BRIGHTNESS_STEP, id="ATTR_BRIGHTNESS_STEP"),
        pytest.param(
            LightServiceArgument.BRIGHTNESS_STEP_PCT, id="ATTR_BRIGHTNESS_STEP_PCT"
        ),
        pytest.param(LightEntityStateAttribute.COLOR_MODE, id="ATTR_COLOR_MODE"),
        pytest.param(LightServiceArgument.COLOR_NAME, id="ATTR_COLOR_NAME"),
        pytest.param(LightEntityCapabilityAttribute.EFFECT_LIST, id="ATTR_EFFECT_LIST"),
        pytest.param(LightServiceArgument.FLASH, id="ATTR_FLASH"),
        pytest.param(
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN,
            id="ATTR_MAX_COLOR_TEMP_KELVIN",
        ),
        pytest.param(
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN,
            id="ATTR_MIN_COLOR_TEMP_KELVIN",
        ),
        pytest.param(LightServiceArgument.PROFILE, id="ATTR_PROFILE"),
        pytest.param(
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES,
            id="ATTR_SUPPORTED_COLOR_MODES",
        ),
        pytest.param(LightServiceArgument.TRANSITION, id="ATTR_TRANSITION"),
        pytest.param(LightServiceArgument.WHITE, id="ATTR_WHITE"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, "ATTR_", "2028.2.0"
    )


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(LightService.TOGGLE, id="SERVICE_TOGGLE"),
        pytest.param(LightService.TURN_OFF, id="SERVICE_TURN_OFF"),
        pytest.param(LightService.TURN_ON, id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture, replacement: LightService
) -> None:
    """Test deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, light, replacement, "SERVICE_", "2028.2.0"
    )


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(light, id="light"),
        pytest.param(light.const, id="light.const"),
    ],
)
@pytest.mark.parametrize(
    ("constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            "ATTR_BRIGHTNESS",
            "LightServiceArgument.BRIGHTNESS or LightEntityStateAttribute.BRIGHTNESS",
            LightServiceArgument.BRIGHTNESS,
            id="ATTR_BRIGHTNESS",
        ),
        pytest.param(
            "ATTR_COLOR_TEMP_KELVIN",
            "LightServiceArgument.COLOR_TEMP_KELVIN or LightEntityStateAttribute.COLOR_TEMP_KELVIN",
            LightServiceArgument.COLOR_TEMP_KELVIN,
            id="ATTR_COLOR_TEMP_KELVIN",
        ),
        pytest.param(
            "ATTR_EFFECT",
            "LightServiceArgument.EFFECT or LightEntityStateAttribute.EFFECT",
            LightServiceArgument.EFFECT,
            id="ATTR_EFFECT",
        ),
        pytest.param(
            "ATTR_HS_COLOR",
            "LightServiceArgument.HS_COLOR or LightEntityStateAttribute.HS_COLOR",
            LightServiceArgument.HS_COLOR,
            id="ATTR_HS_COLOR",
        ),
        pytest.param(
            "ATTR_RGB_COLOR",
            "LightServiceArgument.RGB_COLOR or LightEntityStateAttribute.RGB_COLOR",
            LightServiceArgument.RGB_COLOR,
            id="ATTR_RGB_COLOR",
        ),
        pytest.param(
            "ATTR_RGBW_COLOR",
            "LightServiceArgument.RGBW_COLOR or LightEntityStateAttribute.RGBW_COLOR",
            LightServiceArgument.RGBW_COLOR,
            id="ATTR_RGBW_COLOR",
        ),
        pytest.param(
            "ATTR_RGBWW_COLOR",
            "LightServiceArgument.RGBWW_COLOR or LightEntityStateAttribute.RGBWW_COLOR",
            LightServiceArgument.RGBWW_COLOR,
            id="ATTR_RGBWW_COLOR",
        ),
        pytest.param(
            "ATTR_XY_COLOR",
            "LightServiceArgument.XY_COLOR or LightEntityStateAttribute.XY_COLOR",
            LightServiceArgument.XY_COLOR,
            id="ATTR_XY_COLOR",
        ),
    ],
)
def test_deprecated_constants_with_several_replacements(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    constant_name: str,
    replacement_name: str,
    replacement: LightServiceArgument,
) -> None:
    """Test deprecated constants with several replacements."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("white", "issue_created"),
    [
        pytest.param(128, True, id="number"),
        pytest.param(True, False, id="true"),
    ],
)
async def test_white_number_deprecated(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    white: int | bool,
    issue_created: bool,
) -> None:
    """Test that setting white to a number creates a repair issue."""
    entity = MockLight("Test_0", STATE_ON)
    setup_test_component_platform(hass, light.DOMAIN, [entity])
    entity.supported_color_modes = {light.ColorMode.HS, light.ColorMode.WHITE}
    entity.color_mode = light.ColorMode.HS
    entity.brightness = 100
    assert await async_setup_component(hass, DOMAIN, {"light": {"platform": "test"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.WHITE: white,
        },
        blocking=True,
    )

    _, data = entity.last_call("turn_on")
    assert data == {LightServiceArgument.WHITE: 128 if issue_created else 100}
    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_white_brightness")
    assert (issue is not None) is issue_created
