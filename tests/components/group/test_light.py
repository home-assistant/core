"""The tests for the Group Light platform."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    get_fixture_path,
    setup_test_component_platform,
)

from homeassistant import config as hass_config
from homeassistant.components.group import DOMAIN, GroupService, light as group
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    EFFECT_OFF,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_CALL_SERVICE,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from tests.components.light.common import MockLight


async def test_default_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test light group default state."""
    hass.states.async_set("light.kitchen", "on")
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.kitchen", "light.bedroom"],
                "name": "Bedroom Group",
                "unique_id": "unique_identifier",
                "all": "false",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.bedroom_group")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes.get(ATTR_ENTITY_ID) == ["light.kitchen", "light.bedroom"]
    assert state.attributes.get(LightEntityStateAttribute.BRIGHTNESS) is None
    assert state.attributes.get(LightEntityStateAttribute.HS_COLOR) is None
    assert state.attributes.get(LightEntityStateAttribute.COLOR_TEMP_KELVIN) is None
    assert state.attributes.get(LightEntityCapabilityAttribute.EFFECT_LIST) is None
    assert state.attributes.get(LightEntityStateAttribute.EFFECT) is None

    entry = entity_registry.async_get("light.bedroom_group")
    assert entry
    assert entry.unique_id == "unique_identifier"


async def test_state_reporting_any(hass: HomeAssistant) -> None:
    """Test the state reporting in 'any' mode.

    The group state is unavailable if all group members are unavailable.
    Otherwise, the group state is unknown if all group members are unknown.
    Otherwise, the group state is on if at least one group member is on.
    Otherwise, the group state is off.
    """
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.test1", "light.test2"],
                "all": "false",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # Initial state with no group member in the state machine -> unavailable
    assert hass.states.get("light.light_group").state == STATE_UNAVAILABLE

    # All group members unavailable -> unavailable
    hass.states.async_set("light.test1", STATE_UNAVAILABLE)
    hass.states.async_set("light.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNAVAILABLE

    # All group members unknown -> unknown
    hass.states.async_set("light.test1", STATE_UNKNOWN)
    hass.states.async_set("light.test2", STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    # Group members unknown or unavailable -> unknown
    hass.states.async_set("light.test1", STATE_UNKNOWN)
    hass.states.async_set("light.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    # At least one member on -> group on
    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_ON

    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_ON

    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_ON)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_ON

    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_ON

    # Otherwise -> off
    hass.states.async_set("light.test1", STATE_OFF)
    hass.states.async_set("light.test2", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_OFF

    hass.states.async_set("light.test1", STATE_UNKNOWN)
    hass.states.async_set("light.test2", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_OFF

    hass.states.async_set("light.test1", STATE_UNAVAILABLE)
    hass.states.async_set("light.test2", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_OFF

    # All group members removed from the state machine -> unavailable
    hass.states.async_remove("light.test1")
    hass.states.async_remove("light.test2")
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNAVAILABLE


async def test_state_reporting_all(hass: HomeAssistant) -> None:
    """Test the state reporting in 'all' mode.

    The group state is unavailable if all group members are
    unavailable.
    Otherwise, the group state is unknown if at least one group member
    is unknown or unavailable.
    Otherwise, the group state is off if at least one group member is
    off.
    Otherwise, the group state is on.
    """
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.test1", "light.test2"],
                "all": "true",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # Initial state with no group member in the state machine -> unavailable
    assert hass.states.get("light.light_group").state == STATE_UNAVAILABLE

    # All group members unavailable -> unavailable
    hass.states.async_set("light.test1", STATE_UNAVAILABLE)
    hass.states.async_set("light.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNAVAILABLE

    # At least one member unknown or unavailable -> group unknown
    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    hass.states.async_set("light.test1", STATE_UNKNOWN)
    hass.states.async_set("light.test2", STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    hass.states.async_set("light.test1", STATE_OFF)
    hass.states.async_set("light.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    hass.states.async_set("light.test1", STATE_OFF)
    hass.states.async_set("light.test2", STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    hass.states.async_set("binary_sensor.test1", STATE_UNKNOWN)
    hass.states.async_set("binary_sensor.test2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNKNOWN

    # At least one member off -> group off
    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_OFF

    hass.states.async_set("light.test1", STATE_OFF)
    hass.states.async_set("light.test2", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_OFF

    # Otherwise -> on
    hass.states.async_set("light.test1", STATE_ON)
    hass.states.async_set("light.test2", STATE_ON)
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_ON

    # All group members removed from the state machine -> unavailable
    hass.states.async_remove("light.test1")
    hass.states.async_remove("light.test2")
    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_UNAVAILABLE


async def test_brightness(hass: HomeAssistant) -> None:
    """Test brightness reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.BRIGHTNESS}
    entity0.color_mode = ColorMode.BRIGHTNESS
    entity0.brightness = 255

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.BRIGHTNESS}
    entity1.color_mode = ColorMode.BRIGHTNESS

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "brightness"
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "brightness"
    ]

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id], LightServiceArgument.BRIGHTNESS: 100},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 177
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "brightness"
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "brightness"
    ]

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 100
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "brightness"
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "brightness"
    ]


async def test_color_hs(hass: HomeAssistant) -> None:
    """Test hs color reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.HS}
    entity0.color_mode = ColorMode.HS
    entity0.brightness = 255
    entity0.hs_color = (0, 100)

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.HS}
    entity1.color_mode = ColorMode.HS

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "hs"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (0, 100)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id], LightServiceArgument.HS_COLOR: (0, 50)},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "hs"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (0, 75)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "hs"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (0, 50)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id], LightServiceArgument.HS_COLOR: (355, 100)},
        blocking=True,
    )

    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "hs"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (357.5, 75)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id], LightServiceArgument.HS_COLOR: (5, 90)},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "hs"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (360, 95)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0


async def test_color_rgb(hass: HomeAssistant) -> None:
    """Test rgbw color reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.RGB}
    entity0.color_mode = ColorMode.RGB
    entity0.brightness = 255
    entity0.rgb_color = (0, 64, 128)

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.RGB}
    entity1.color_mode = ColorMode.RGB
    entity1.brightness = 255
    entity1.rgb_color = (255, 128, 64)

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgb"
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (0, 64, 128)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgb"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgb"
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (127, 96, 96)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgb"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgb"
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (255, 128, 64)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgb"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0


async def test_color_rgbw(hass: HomeAssistant) -> None:
    """Test rgbw color reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.RGBW}
    entity0.color_mode = ColorMode.RGBW
    entity0.brightness = 255
    entity0.rgbw_color = (0, 64, 128, 255)

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.RGBW}
    entity1.color_mode = ColorMode.RGBW
    entity1.brightness = 255
    entity1.rgbw_color = (255, 128, 64, 0)

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgbw"
    assert state.attributes[LightEntityStateAttribute.RGBW_COLOR] == (0, 64, 128, 255)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgbw"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgbw"
    assert state.attributes[LightEntityStateAttribute.RGBW_COLOR] == (127, 96, 96, 127)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgbw"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgbw"
    assert state.attributes[LightEntityStateAttribute.RGBW_COLOR] == (255, 128, 64, 0)
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgbw"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0


async def test_color_rgbww(hass: HomeAssistant) -> None:
    """Test rgbww color reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.RGBWW}
    entity0.color_mode = ColorMode.RGBWW
    entity0.brightness = 255
    entity0.rgbww_color = (0, 32, 64, 128, 255)

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.RGBWW}
    entity1.color_mode = ColorMode.RGBWW
    entity1.brightness = 255
    entity1.rgbww_color = (255, 128, 64, 32, 0)

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgbww"
    assert state.attributes[LightEntityStateAttribute.RGBWW_COLOR] == (
        0,
        32,
        64,
        128,
        255,
    )
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgbww"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgbww"
    assert state.attributes[LightEntityStateAttribute.RGBWW_COLOR] == (
        127,
        80,
        64,
        80,
        127,
    )
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgbww"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "rgbww"
    assert state.attributes[LightEntityStateAttribute.RGBWW_COLOR] == (
        255,
        128,
        64,
        32,
        0,
    )
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "rgbww"
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0


async def test_white(hass: HomeAssistant) -> None:
    """Test white reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_ON),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.HS, ColorMode.WHITE}
    entity0.color_mode = ColorMode.WHITE
    entity0.brightness = 255

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.HS, ColorMode.WHITE}
    entity1.color_mode = ColorMode.WHITE
    entity1.brightness = 128

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "white"
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 191
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs",
        "white",
    ]

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": ["light.light_group"], LightServiceArgument.WHITE: 128},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "white"
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "hs",
        "white",
    ]


async def test_color_temp(hass: HomeAssistant) -> None:
    """Test color temp reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.COLOR_TEMP}
    entity0.color_mode = ColorMode.COLOR_TEMP
    entity0.brightness = 255
    entity0.color_temp_kelvin = 2

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.COLOR_TEMP}
    entity1.color_mode = ColorMode.COLOR_TEMP

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "color_temp"
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 2
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "color_temp"
    ]

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": [entity1.entity_id],
            LightServiceArgument.COLOR_TEMP_KELVIN: 1000,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "color_temp"
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 501
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "color_temp"
    ]

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == "color_temp"
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 1000
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        "color_temp"
    ]


async def test_emulated_color_temp_group(hass: HomeAssistant) -> None:
    """Test emulated color temperature in a group."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
        MockLight("test3", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.COLOR_TEMP}
    entity0.color_mode = ColorMode.COLOR_TEMP

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    entity1.color_mode = ColorMode.COLOR_TEMP

    entity2 = entities[2]
    entity2.supported_color_modes = {ColorMode.HS}
    entity2.color_mode = ColorMode.HS

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2", "light.test3"],
                    "all": "false",
                },
            ]
        },
    )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    await hass.async_block_till_done()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.light_group",
            LightServiceArgument.COLOR_TEMP_KELVIN: 5000,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.test1")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 5000
    assert LightEntityStateAttribute.HS_COLOR in state.attributes

    state = hass.states.get("light.test2")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 5000
    assert LightEntityStateAttribute.HS_COLOR in state.attributes

    state = hass.states.get("light.test3")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (27.001, 19.243)


async def test_min_max_mireds(hass: HomeAssistant) -> None:
    """Test min/max mireds reporting.

    min/max mireds is reported both when light is on and off
    """
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.COLOR_TEMP}
    entity0.color_mode = ColorMode.COLOR_TEMP
    entity0.color_temp_kelvin = 2
    entity0._attr_min_color_temp_kelvin = 2
    entity0._attr_max_color_temp_kelvin = 5

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.COLOR_TEMP}
    entity1.color_mode = ColorMode.COLOR_TEMP
    entity1._attr_min_color_temp_kelvin = 1
    entity1._attr_max_color_temp_kelvin = 1234567890

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN] == 1
    assert (
        state.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN]
        == 1234567890
    )

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN] == 1
    assert (
        state.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN]
        == 1234567890
    )

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN] == 1
    assert (
        state.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN]
        == 1234567890
    )


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        pytest.param(2200, (2200, 2700, 2200), id="below_member_minimum"),
        pytest.param(3000, (3000, 3000, 3000), id="within_all_ranges"),
        pytest.param(5000, (5000, 5000, 4000), id="above_member_maximum"),
    ],
)
async def test_color_temp_clamped_to_member_range(
    hass: HomeAssistant, requested: int, expected: tuple[int, int, int]
) -> None:
    """Test color temp is clamped to the range of each member."""
    entities = [
        MockLight("test1", STATE_OFF),
        MockLight("test2", STATE_OFF),
        MockLight("test3", STATE_OFF),
    ]
    ranges = [(2000, 6500), (2700, 6500), (2000, 4000)]
    for entity, (min_kelvin, max_kelvin) in zip(entities, ranges, strict=True):
        entity.supported_color_modes = {ColorMode.COLOR_TEMP}
        entity.color_mode = ColorMode.COLOR_TEMP
        entity._attr_min_color_temp_kelvin = min_kelvin
        entity._attr_max_color_temp_kelvin = max_kelvin
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2", "light.test3"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes[ATTR_MIN_COLOR_TEMP_KELVIN] == 2000
    assert state.attributes[ATTR_MAX_COLOR_TEMP_KELVIN] == 6500

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.light_group",
            LightServiceArgument.COLOR_TEMP_KELVIN: requested,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert [
        hass.states.get(entity.entity_id).attributes[ATTR_COLOR_TEMP_KELVIN]
        for entity in entities
    ] == list(expected)


@pytest.mark.parametrize(
    ("groups", "target"),
    [
        pytest.param(
            [{"name": "Light Group", "entities": ["light.test1", "light.test2"]}],
            "light.light_group",
            id="flat",
        ),
        pytest.param(
            [
                {"name": "Inner Group", "entities": ["light.test1", "light.test2"]},
                {"name": "Outer Group", "entities": ["light.inner_group"]},
            ],
            "light.outer_group",
            id="nested",
        ),
    ],
)
async def test_color_temp_emulated_by_member_without_range(
    hass: HomeAssistant, groups: list[dict[str, Any]], target: str
) -> None:
    """Test a member without a color temp range keeps the requested value.

    A light that does not support color temp emulates it with its color, so the
    value must not be limited to the range of the other members, also when the
    members are reached through a nested group.
    """
    color_temp_light = MockLight("test1", STATE_OFF)
    color_temp_light.supported_color_modes = {ColorMode.COLOR_TEMP}
    color_temp_light.color_mode = ColorMode.COLOR_TEMP
    color_temp_light._attr_min_color_temp_kelvin = 2700
    color_light = MockLight("test2", STATE_OFF)
    color_light.supported_color_modes = {ColorMode.HS}
    color_light.color_mode = ColorMode.HS
    setup_test_component_platform(hass, LIGHT_DOMAIN, [color_temp_light, color_light])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                *({"platform": DOMAIN, "all": "false", **group} for group in groups),
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert hass.states.get("light.test1").attributes[ATTR_MIN_COLOR_TEMP_KELVIN] == 2700
    assert ATTR_MIN_COLOR_TEMP_KELVIN not in hass.states.get("light.test2").attributes

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: target,
            LightServiceArgument.COLOR_TEMP_KELVIN: 2200,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # The color temp light is limited to its own range
    state = hass.states.get("light.test1")
    assert state.attributes[ATTR_COLOR_TEMP_KELVIN] == 2700
    # The color light emulates the requested color temperature (2200 K)
    state = hass.states.get("light.test2")
    assert state.attributes[ATTR_HS_COLOR] == (29.797, 84.644)


async def test_color_temp_failure_waits_for_other_calls(hass: HomeAssistant) -> None:
    """Test a failing forwarded call is raised after the other calls finished."""

    class SlowLight(MockLight):
        """Light that finishes turning on after a short delay."""

        finished = False

        async def async_turn_on(self, **kwargs: Any) -> None:
            """Turn the light on after a short delay."""
            await asyncio.sleep(0.01)
            self.finished = True

    class FailingLight(MockLight):
        """Light that fails to turn on."""

        def turn_on(self, **kwargs: Any) -> None:
            """Fail to turn on."""
            raise HomeAssistantError("Failed to turn on")

    slow_light = SlowLight("test1", STATE_OFF)
    failing_light = FailingLight("test2", STATE_OFF)
    for entity, min_kelvin in ((slow_light, 2000), (failing_light, 2700)):
        entity.supported_color_modes = {ColorMode.COLOR_TEMP}
        entity.color_mode = ColorMode.COLOR_TEMP
        entity._attr_min_color_temp_kelvin = min_kelvin
    setup_test_component_platform(hass, LIGHT_DOMAIN, [slow_light, failing_light])

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError, match="Failed to turn on"):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.light_group",
                LightServiceArgument.COLOR_TEMP_KELVIN: 2200,
            },
            blocking=True,
        )

    assert slow_light.finished


async def test_effect_list(hass: HomeAssistant) -> None:
    """Test effect_list reporting."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.test1", "light.test2"],
                "all": "false",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "light.test1",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.EFFECT_LIST: ["None", "Random", "Colorloop"],
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert set(state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]) == {
        "None",
        "Random",
        "Colorloop",
    }
    # These ensure the output is sorted as expected
    assert state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST][0] == "None"
    assert (
        state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST][1] == "Colorloop"
    )
    assert state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST][2] == "Random"

    hass.states.async_set(
        "light.test2",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.EFFECT_LIST: ["None", "Random", "Rainbow"],
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert set(state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]) == {
        "None",
        "Random",
        "Colorloop",
        "Rainbow",
    }

    hass.states.async_set(
        "light.test1",
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.EFFECT_LIST: ["None", "Colorloop", "Seven"],
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert set(state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST]) == {
        "None",
        "Random",
        "Colorloop",
        "Seven",
        "Rainbow",
    }


async def test_effect_list_pins_off_ahead_of_none(hass: HomeAssistant) -> None:
    """Test that merged effect lists keep off ahead of None."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.test1", "light.test2"],
                "all": "false",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "light.test1",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.EFFECT_LIST: ["Rainbow", EFFECT_OFF],
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
        },
    )
    hass.states.async_set(
        "light.test2",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.EFFECT_LIST: ["None", "Colorloop"],
            EntityStateAttribute.SUPPORTED_FEATURES: 4,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityCapabilityAttribute.EFFECT_LIST] == [
        EFFECT_OFF,
        "None",
        "Colorloop",
        "Rainbow",
    ]


async def test_effect(hass: HomeAssistant) -> None:
    """Test effect reporting."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.test1", "light.test2", "light.test3"],
                "all": "false",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "light.test1",
        STATE_ON,
        {
            LightEntityStateAttribute.EFFECT: "None",
            EntityStateAttribute.SUPPORTED_FEATURES: 6,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "None"

    hass.states.async_set(
        "light.test2",
        STATE_ON,
        {
            LightEntityStateAttribute.EFFECT: "None",
            EntityStateAttribute.SUPPORTED_FEATURES: 6,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "None"

    hass.states.async_set(
        "light.test3",
        STATE_ON,
        {
            LightEntityStateAttribute.EFFECT: "Random",
            EntityStateAttribute.SUPPORTED_FEATURES: 6,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "None"

    hass.states.async_set(
        "light.test1",
        STATE_OFF,
        {
            LightEntityStateAttribute.EFFECT: "None",
            EntityStateAttribute.SUPPORTED_FEATURES: 6,
        },
    )
    hass.states.async_set(
        "light.test2",
        STATE_OFF,
        {
            LightEntityStateAttribute.EFFECT: "None",
            EntityStateAttribute.SUPPORTED_FEATURES: 6,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "Random"


async def test_supported_color_modes(hass: HomeAssistant) -> None:
    """Test supported_color_modes reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
        MockLight("test3", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    entity0.color_mode = ColorMode.UNKNOWN

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.RGBW, ColorMode.RGBWW}
    entity1.color_mode = ColorMode.UNKNOWN

    entity2 = entities[2]
    entity2.supported_color_modes = {ColorMode.BRIGHTNESS}
    entity2.color_mode = ColorMode.UNKNOWN

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2", "light.test3"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert set(
        state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    ) == {
        "color_temp",
        "hs",
        "rgbw",
        "rgbww",
    }


async def test_color_mode(hass: HomeAssistant) -> None:
    """Test color_mode reporting."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_OFF),
        MockLight("test3", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    entity0.color_mode = ColorMode.COLOR_TEMP

    entity1 = entities[1]
    entity1.supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    entity1.color_mode = ColorMode.COLOR_TEMP

    entity2 = entities[2]
    entity2.supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    entity2.color_mode = ColorMode.HS

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.test1", "light.test2", "light.test3"],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity1.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": [entity2.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": [entity0.entity_id, entity1.entity_id]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS


async def test_color_mode2(hass: HomeAssistant) -> None:
    """Test onoff color_mode and brightness are given lowest priority."""
    entities = [
        MockLight("test1", STATE_ON),
        MockLight("test2", STATE_ON),
        MockLight("test3", STATE_ON),
        MockLight("test4", STATE_ON),
        MockLight("test5", STATE_ON),
        MockLight("test6", STATE_ON),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity = entities[0]
    entity.supported_color_modes = {ColorMode.COLOR_TEMP}
    entity.color_mode = ColorMode.COLOR_TEMP

    entity = entities[1]
    entity.supported_color_modes = {ColorMode.BRIGHTNESS}
    entity.color_mode = ColorMode.BRIGHTNESS

    entity = entities[2]
    entity.supported_color_modes = {ColorMode.BRIGHTNESS}
    entity.color_mode = ColorMode.BRIGHTNESS

    entity = entities[3]
    entity.supported_color_modes = {ColorMode.ONOFF}
    entity.color_mode = ColorMode.ONOFF

    entity = entities[4]
    entity.supported_color_modes = {ColorMode.ONOFF}
    entity.color_mode = ColorMode.ONOFF

    entity = entities[5]
    entity.supported_color_modes = {ColorMode.ONOFF}
    entity.color_mode = ColorMode.ONOFF

    assert await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "light.test1",
                        "light.test2",
                        "light.test3",
                        "light.test4",
                        "light.test5",
                        "light.test6",
                    ],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP
    ]
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": ["light.test1"]},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP
    ]
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )


async def test_supported_features(hass: HomeAssistant) -> None:
    """Test supported features reporting."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.test1", "light.test2"],
                "all": "false",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "light.test1", STATE_ON, {EntityStateAttribute.SUPPORTED_FEATURES: 0}
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    # SUPPORT_COLOR_TEMP = 2
    # SUPPORT_COLOR_TEMP = 2 will be blocked in favour of ColorMode.COLOR_TEMP
    hass.states.async_set(
        "light.test2", STATE_ON, {EntityStateAttribute.SUPPORTED_FEATURES: 2}
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    # LightEntityFeature.TRANSITION | LightEntityFeature.FLASH | SUPPORT_BRIGHTNESS = 41
    # SUPPORT_BRIGHTNESS = 1 will be translated to ColorMode.BRIGHTNESS
    hass.states.async_set(
        "light.test1", STATE_OFF, {EntityStateAttribute.SUPPORTED_FEATURES: 41}
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    # LightEntityFeature.TRANSITION | LightEntityFeature.FLASH = 40
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 40

    # Test that unknown feature 256 is blocked
    hass.states.async_set(
        "light.test2", STATE_OFF, {EntityStateAttribute.SUPPORTED_FEATURES: 256}
    )
    await hass.async_block_till_done()
    state = hass.states.get("light.light_group")
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 40


@pytest.mark.parametrize("supported_color_modes", [ColorMode.HS, ColorMode.RGB])
async def test_service_calls(
    hass: HomeAssistant,
    supported_color_modes,
) -> None:
    """Test service calls."""
    entities = [
        MockLight("bed_light", STATE_ON),
        MockLight("ceiling_lights", STATE_OFF),
        MockLight("kitchen_lights", STATE_OFF),
    ]
    setup_test_component_platform(hass, LIGHT_DOMAIN, entities)

    entity0 = entities[0]
    entity0.supported_color_modes = {supported_color_modes}
    entity0.color_mode = supported_color_modes
    entity0.brightness = 255
    entity0.rgb_color = (0, 64, 128)

    entity1 = entities[1]
    entity1.supported_color_modes = {supported_color_modes}
    entity1.color_mode = supported_color_modes
    entity1.brightness = 255
    entity1.rgb_color = (255, 128, 64)

    entity2 = entities[2]
    entity2.supported_color_modes = {supported_color_modes}
    entity2.color_mode = supported_color_modes
    entity2.brightness = 255
    entity2.rgb_color = (255, 128, 64)

    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "test"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "light.bed_light",
                        "light.ceiling_lights",
                        "light.kitchen_lights",
                    ],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    group_state = hass.states.get("light.light_group")
    assert group_state.state == STATE_ON
    assert group_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [supported_color_modes]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TOGGLE,
        {TargetKey.ENTITY_ID: "light.light_group"},
        blocking=True,
    )
    assert hass.states.get("light.bed_light").state == STATE_OFF
    assert hass.states.get("light.ceiling_lights").state == STATE_OFF
    assert hass.states.get("light.kitchen_lights").state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.light_group"},
        blocking=True,
    )

    assert hass.states.get("light.bed_light").state == STATE_ON
    assert hass.states.get("light.ceiling_lights").state == STATE_ON
    assert hass.states.get("light.kitchen_lights").state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.light_group"},
        blocking=True,
    )

    assert hass.states.get("light.bed_light").state == STATE_OFF
    assert hass.states.get("light.ceiling_lights").state == STATE_OFF
    assert hass.states.get("light.kitchen_lights").state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.light_group",
            LightServiceArgument.BRIGHTNESS: 128,
            LightServiceArgument.RGB_COLOR: (42, 255, 255),
        },
        blocking=True,
    )

    state = hass.states.get("light.bed_light")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (42, 255, 255)

    state = hass.states.get("light.ceiling_lights")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (42, 255, 255)

    state = hass.states.get("light.kitchen_lights")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (42, 255, 255)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.light_group",
            LightServiceArgument.BRIGHTNESS: 128,
            LightServiceArgument.COLOR_NAME: "red",
        },
        blocking=True,
    )

    state = hass.states.get("light.bed_light")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (255, 0, 0)

    state = hass.states.get("light.ceiling_lights")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (255, 0, 0)

    state = hass.states.get("light.kitchen_lights")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (255, 0, 0)


async def test_service_call_effect(hass: HomeAssistant) -> None:
    """Test service calls."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "light.bed_light",
                        "light.ceiling_lights",
                        "light.kitchen_lights",
                    ],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert hass.states.get("light.light_group").state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.light_group",
            LightServiceArgument.BRIGHTNESS: 128,
            LightServiceArgument.EFFECT: "Random",
            LightServiceArgument.RGB_COLOR: (42, 255, 255),
        },
        blocking=True,
    )

    state = hass.states.get("light.bed_light")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.EFFECT] == "Random"
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (42, 255, 255)

    state = hass.states.get("light.ceiling_lights")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (42, 255, 255)

    state = hass.states.get("light.kitchen_lights")
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == (42, 255, 255)


async def test_invalid_service_calls(hass: HomeAssistant) -> None:
    """Test invalid service call arguments get discarded."""
    add_entities = MagicMock()
    await group.async_setup_platform(
        hass, {"name": "test", "entities": ["light.test1", "light.test2"]}, add_entities
    )
    await async_setup_component(hass, "light", {})
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert add_entities.call_count == 1
    grouped_light = add_entities.call_args[0][0][0]
    grouped_light.hass = hass

    service_call_events = async_capture_events(hass, EVENT_CALL_SERVICE)

    await grouped_light.async_turn_on(brightness=150, four_oh_four="404")
    data = {
        TargetKey.ENTITY_ID: ["light.test1", "light.test2"],
        LightServiceArgument.BRIGHTNESS: 150,
    }
    assert len(service_call_events) == 1
    service_event_call: Event = service_call_events[0]
    assert service_event_call.data["domain"] == LIGHT_DOMAIN
    assert service_event_call.data["service"] == LightService.TURN_ON
    assert service_event_call.data["service_data"] == data
    service_call_events.clear()

    await grouped_light.async_turn_off(transition=4, four_oh_four="404")
    data = {
        TargetKey.ENTITY_ID: ["light.test1", "light.test2"],
        LightServiceArgument.TRANSITION: 4,
    }
    assert len(service_call_events) == 1
    service_event_call: Event = service_call_events[0]
    assert service_event_call.data["domain"] == LIGHT_DOMAIN
    assert service_event_call.data["service"] == LightService.TURN_OFF
    assert service_event_call.data["service_data"] == data
    service_call_events.clear()

    data = {
        LightServiceArgument.BRIGHTNESS: 150,
        LightServiceArgument.COLOR_TEMP_KELVIN: 1234,
        LightServiceArgument.TRANSITION: 4,
    }
    await grouped_light.async_turn_on(**data)
    data[TargetKey.ENTITY_ID] = ["light.test1", "light.test2"]
    service_event_call: Event = service_call_events[0]
    assert service_event_call.data["domain"] == LIGHT_DOMAIN
    assert service_event_call.data["service"] == LightService.TURN_ON
    assert service_event_call.data["service_data"] == data
    service_call_events.clear()


async def test_reload(hass: HomeAssistant) -> None:
    """Test the ability to reload lights."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": [
                        "light.bed_light",
                        "light.ceiling_lights",
                        "light.kitchen_lights",
                    ],
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()

    await hass.async_block_till_done()
    await hass.async_start()

    await hass.async_block_till_done()
    assert hass.states.get("light.light_group").state == STATE_ON

    yaml_path = get_fixture_path("configuration.yaml", "group")
    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            GroupService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.light_group") is None
    assert hass.states.get("light.master_hall_lights_g") is not None
    assert hass.states.get("light.outside_patio_lights_g") is not None


async def test_reload_with_platform_not_setup(hass: HomeAssistant) -> None:
    """Test the ability to reload lights."""
    hass.states.async_set("light.bowl", STATE_ON)
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "demo"},
            ]
        },
    )
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "group": {
                "group_zero": {"entities": "light.Bowl", "icon": "mdi:work"},
            }
        },
    )
    await hass.async_block_till_done()

    yaml_path = get_fixture_path("configuration.yaml", "group")
    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            GroupService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.light_group") is None
    assert hass.states.get("light.master_hall_lights_g") is not None
    assert hass.states.get("light.outside_patio_lights_g") is not None


async def test_reload_with_base_integration_platform_not_setup(
    hass: HomeAssistant,
) -> None:
    """Test the ability to reload lights."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "group": {
                "group_zero": {"entities": "light.Bowl", "icon": "mdi:work"},
            }
        },
    )
    await hass.async_block_till_done()
    hass.states.async_set("light.master_hall_lights", STATE_ON)
    hass.states.async_set("light.master_hall_lights_2", STATE_OFF)

    hass.states.async_set("light.outside_patio_lights", STATE_OFF)
    hass.states.async_set("light.outside_patio_lights_2", STATE_OFF)

    yaml_path = get_fixture_path("configuration.yaml", "group")
    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            GroupService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.light_group") is None
    assert hass.states.get("light.master_hall_lights_g") is not None
    assert hass.states.get("light.outside_patio_lights_g") is not None
    assert hass.states.get("light.master_hall_lights_g").state == STATE_ON
    assert hass.states.get("light.outside_patio_lights_g").state == STATE_OFF


async def test_nested_group(hass: HomeAssistant) -> None:
    """Test nested light group."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: [
                {"platform": "demo"},
                {
                    "platform": DOMAIN,
                    "entities": ["light.bedroom_group"],
                    "name": "Nested Group",
                    "all": "false",
                },
                {
                    "platform": DOMAIN,
                    "entities": ["light.bed_light", "light.kitchen_lights"],
                    "name": "Bedroom Group",
                    "all": "false",
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    state = hass.states.get("light.bedroom_group")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes.get(ATTR_ENTITY_ID) == [
        "light.bed_light",
        "light.kitchen_lights",
    ]

    state = hass.states.get("light.nested_group")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes.get(ATTR_ENTITY_ID) == ["light.bedroom_group"]

    # Test controlling the nested group
    async with asyncio.timeout(0.5):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TOGGLE,
            {TargetKey.ENTITY_ID: "light.nested_group"},
            blocking=True,
        )
    assert hass.states.get("light.bed_light").state == STATE_OFF
    assert hass.states.get("light.kitchen_lights").state == STATE_OFF
    assert hass.states.get("light.bedroom_group").state == STATE_OFF
    assert hass.states.get("light.nested_group").state == STATE_OFF


async def test_assumed_state(hass: HomeAssistant) -> None:
    """Test assumed_state attribute behavior."""
    await async_setup_component(
        hass,
        LIGHT_DOMAIN,
        {
            LIGHT_DOMAIN: {
                "platform": DOMAIN,
                "entities": ["light.kitchen", "light.bedroom", "light.living_room"],
                "name": "Light Group",
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # No members with assumed_state -> group doesn't have assumed_state in attributes
    hass.states.async_set("light.kitchen", STATE_ON, {})
    hass.states.async_set("light.bedroom", STATE_ON, {})
    hass.states.async_set("light.living_room", STATE_OFF, {})
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes

    # One member with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(
        "light.kitchen", STATE_ON, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # Multiple members with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(
        "light.bedroom", STATE_OFF, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    hass.states.async_set(
        "light.living_room", STATE_OFF, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # Unavailable member with assumed_state=True -> group has assumed_state=True
    hass.states.async_set("light.kitchen", STATE_ON, {})
    hass.states.async_set("light.bedroom", STATE_OFF, {})
    hass.states.async_set(
        "light.living_room",
        STATE_UNAVAILABLE,
        {EntityStateAttribute.ASSUMED_STATE: True},
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # Unknown member with assumed_state=True -> group has assumed_state=True
    hass.states.async_set(
        "light.living_room", STATE_UNKNOWN, {EntityStateAttribute.ASSUMED_STATE: True}
    )
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True

    # All members without assumed_state -> group doesn't have
    # assumed_state in attributes
    hass.states.async_set("light.living_room", STATE_OFF, {})
    await hass.async_block_till_done()

    state = hass.states.get("light.light_group")
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
