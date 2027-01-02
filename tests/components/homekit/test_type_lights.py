"""Test different accessory types: Lights."""

from datetime import timedelta
import sys
from unittest.mock import patch

from pyhap.const import HAP_REPR_AID, HAP_REPR_CHARS, HAP_REPR_IID, HAP_REPR_VALUE
import pytest
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    ATTR_VALUE,
    CHAR_CONFIGURED_NAME,
    CHAR_NAME,
    PROP_MAX_VALUE,
    PROP_MIN_VALUE,
    SERV_LIGHTBULB,
)
from homeassistant.components.homekit.type_lights import (
    CHANGE_COALESCE_TIME_WINDOW,
    Light,
    MultiLight,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_START,
    PERCENTAGE,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


async def _wait_for_light_coalesce(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CHANGE_COALESCE_TIME_WINDOW)
    )
    await hass.async_block_till_done()


async def test_light_basic(hass: HomeAssistant, hk_driver, events: list[Event]) -> None:
    """Test light with char state."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id, STATE_ON, {EntityStateAttribute.SUPPORTED_FEATURES: 0}
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.aid == 1
    assert acc.category == 5  # Lightbulb
    assert acc.char_on.value

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_on.value == 1

    hass.states.async_set(
        entity_id, STATE_OFF, {EntityStateAttribute.SUPPORTED_FEATURES: 0}
    )
    await hass.async_block_till_done()
    assert acc.char_on.value == 0

    hass.states.async_set(entity_id, STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert acc.char_on.value == 0

    hass.states.async_remove(entity_id)
    await hass.async_block_till_done()
    assert acc.char_on.value == 0

    hass.states.async_set(
        entity_id, STATE_OFF, {EntityStateAttribute.SUPPORTED_FEATURES: 0}
    )
    await hass.async_block_till_done()

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1}
            ]
        },
        "mock_addr",
    )

    acc.char_on.client_update_value(1)
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "Set state to 1"

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 0}
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "Set state to 0"


async def test_multi_light(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Test a light group shows one lightbulb per member and none for itself."""
    entity_id = "light.bar"
    front_attrs = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.COLOR_TEMP],
        LightEntityStateAttribute.COLOR_MODE: ColorMode.COLOR_TEMP,
        LightEntityStateAttribute.BRIGHTNESS: 255,
        LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        "friendly_name": "Bar",
    }
    back_attrs = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
        LightEntityStateAttribute.COLOR_MODE: ColorMode.HS,
        LightEntityStateAttribute.BRIGHTNESS: 255,
        LightEntityStateAttribute.HS_COLOR: (120, 50),
        "friendly_name": "Bar Ambilight",
    }
    hass.states.async_set("light.bar_front", STATE_ON, front_attrs)
    hass.states.async_set("light.bar_back", STATE_OFF, back_attrs)
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            ATTR_ENTITY_ID: [
                "light.bar_front",
                "light.bar_back",
                "light.missing",
            ]
        },
    )
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    lightbulbs = [serv for serv in acc.services if serv.display_name == SERV_LIGHTBULB]
    assert [serv.get_characteristic(CHAR_NAME).value for serv in lightbulbs] == [
        "Bar",
        "Bar Ambilight",
    ]
    front = acc.lightbulbs["light.bar_front"]
    back = acc.lightbulbs["light.bar_back"]
    assert (front.char_on.value, back.char_on.value) == (1, 0)
    assert back.char_hue.value == 120

    hass.states.async_set(
        "light.bar_back",
        STATE_ON,
        {**back_attrs, LightEntityStateAttribute.HS_COLOR: (240, 50)},
    )
    await hass.async_block_till_done()
    assert (front.char_on.value, back.char_on.value) == (1, 1)
    assert back.char_hue.value == 240

    # Changes to both lightbulbs in one write still reach each light on its own
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: front.char_brightness.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 20,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: back.char_hue.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 30,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert {call.data[TargetKey.ENTITY_ID]: call.data for call in call_turn_on} == {
        "light.bar_front": {
            TargetKey.ENTITY_ID: "light.bar_front",
            LightServiceArgument.BRIGHTNESS_PCT: 20,
        },
        "light.bar_back": {
            TargetKey.ENTITY_ID: "light.bar_back",
            LightServiceArgument.HS_COLOR: (30, 50),
        },
    }
    assert len(events) == 2

    # Renaming a lightbulb in Apple Home does not call a light service
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: back.char_on.service.get_characteristic(
                        CHAR_CONFIGURED_NAME
                    ).to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: "Ambilight",
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 2
    assert len(events) == 2

    # A failed command puts the lightbulb back to the state of its light
    async_mock_service(
        hass, LIGHT_DOMAIN, "turn_on", raise_exception=HomeAssistantError("nope")
    )
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: back.char_hue.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 60,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert back.char_hue.value == 240

    # A member without a state at startup reloads the accessory once it has one
    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set("light.missing", STATE_ON, front_attrs)
        await hass.async_block_till_done()
    mock_reload.assert_called_once()

    # Editing the group makes it unavailable before it comes back with its new members
    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(entity_id, STATE_UNAVAILABLE)
        await hass.async_block_till_done()
        hass.states.async_set(
            entity_id, STATE_ON, {ATTR_ENTITY_ID: ["light.bar_front", "light.bar_back"]}
        )
        await hass.async_block_till_done()
    mock_reload.assert_called_once()


async def test_multi_light_members_without_valid_names(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test members whose names are only invalid characters still get a lightbulb."""
    attrs = {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.ONOFF]}
    hass.states.async_set("light.front", STATE_ON, {**attrs, "friendly_name": "---"})
    hass.states.async_set("light.back", STATE_ON, {**attrs, "friendly_name": "!!!"})
    hass.states.async_set(
        "light.bar", STATE_ON, {ATTR_ENTITY_ID: ["light.front", "light.back"]}
    )
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    hk_driver.add_accessory(acc)

    lightbulbs = [serv for serv in acc.services if serv.display_name == SERV_LIGHTBULB]
    assert [serv.get_characteristic(CHAR_NAME).value for serv in lightbulbs] == [
        "light.front",
        "light.back",
    ]


async def test_multi_light_member_recovers_with_new_capabilities(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a member unavailable at startup reloads once it reports its color modes."""
    attrs = {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.ONOFF]}
    hass.states.async_set("light.front", STATE_ON, attrs)
    hass.states.async_set("light.back", STATE_UNAVAILABLE)
    hass.states.async_set(
        "light.bar", STATE_ON, {ATTR_ENTITY_ID: ["light.front", "light.back"]}
    )
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # A light that comes back the way it was built does not reload the accessory
    with patch.object(acc, "async_reload") as mock_reload:
        for state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            hass.states.async_set("light.front", state)
            await hass.async_block_till_done()
        hass.states.async_set("light.front", STATE_OFF, attrs)
        await hass.async_block_till_done()
        mock_reload.assert_not_called()

        hass.states.async_set(
            "light.back",
            STATE_ON,
            {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS]},
        )
        await hass.async_block_till_done()
    mock_reload.assert_called_once()


async def test_multi_light_member_changes_before_run(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a member that gets its state before the accessory runs reloads it."""
    hass.states.async_set("light.bar", STATE_ON, {ATTR_ENTITY_ID: ["light.front"]})
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    assert acc.lightbulbs == {}

    hass.states.async_set(
        "light.front",
        STATE_ON,
        {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.ONOFF]},
    )
    await hass.async_block_till_done()
    # The real reload stops the accessory before async_reload returns
    with patch.object(acc, "async_reload", side_effect=acc.async_stop) as mock_reload:
        acc.run()
        await hass.async_block_till_done()
    mock_reload.assert_called_once()
    assert acc._subscriptions == []


async def test_multi_light_unknown_group_syncs_members(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a group that is unknown when the accessory runs still syncs its members."""
    attrs = {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.ONOFF]}
    hass.states.async_set("light.front", STATE_ON, attrs)
    hass.states.async_set("light.bar", STATE_UNKNOWN, {ATTR_ENTITY_ID: ["light.front"]})
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    hk_driver.add_accessory(acc)

    hass.states.async_set("light.front", STATE_OFF, attrs)
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.lightbulbs["light.front"].char_on.value == 0


async def test_multi_light_built_while_unavailable(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a multi light built while unavailable reloads once it comes back."""
    hass.states.async_set("light.bar", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    acc.run()
    await hass.async_block_till_done()
    assert acc.lightbulbs == {}

    # A light group comes back with its members, and any other light without them
    # A group in all mode comes back unknown while one of its members is unavailable
    for state in (STATE_ON, STATE_UNKNOWN):
        for attrs in ({ATTR_ENTITY_ID: ["light.front"]}, {}):
            with patch.object(acc, "async_reload") as mock_reload:
                hass.states.async_set("light.bar", STATE_UNAVAILABLE)
                await hass.async_block_till_done()
                hass.states.async_set("light.bar", state, attrs)
                await hass.async_block_till_done()
            mock_reload.assert_called_once()


async def test_multi_light_write_to_unavailable_member(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a write to an unavailable member shows its last values again."""
    attrs = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.BRIGHTNESS],
        LightEntityStateAttribute.BRIGHTNESS: 153,
    }
    hass.states.async_set("light.front", STATE_ON, attrs)
    hass.states.async_set("light.back", STATE_ON, attrs)
    hass.states.async_set(
        "light.bar", STATE_ON, {ATTR_ENTITY_ID: ["light.front", "light.back"]}
    )
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    front = acc.lightbulbs["light.front"]
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # A light that is off has no brightness, so it keeps the one it had while on
    hass.states.async_set(
        "light.front",
        STATE_OFF,
        {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.BRIGHTNESS]},
    )
    await hass.async_block_till_done()
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: front.char_brightness.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 20,
                },
            ]
        },
        "mock_addr",
    )
    # A group update syncs every lightbulb before the light service is called
    hass.states.async_set(
        "light.bar", STATE_OFF, {ATTR_ENTITY_ID: ["light.front", "light.back"]}
    )
    hass.states.async_set("light.front", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)
    assert call_turn_on == []
    assert (front.char_on.value, front.char_brightness.value) == (0, 60)


async def test_light_failed_write_restores_last_values(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a failed write to a light that is off shows its last values again."""
    entity_id = "light.demo"
    color_modes = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.BRIGHTNESS]
    }
    hass.states.async_set(
        entity_id, STATE_ON, {**color_modes, LightEntityStateAttribute.BRIGHTNESS: 153}
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    hass.states.async_set(entity_id, STATE_OFF, color_modes)
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(
        hass, LIGHT_DOMAIN, "turn_on", raise_exception=HomeAssistantError("nope")
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: acc.char_brightness.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 20,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert (acc.char_on.value, acc.char_brightness.value) == (0, 60)


async def test_multi_light_repeated_member(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a member listed twice in a light group gets one lightbulb."""
    attrs = {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.ONOFF]}
    hass.states.async_set("light.front", STATE_ON, attrs)
    hass.states.async_set(
        "light.bar", STATE_ON, {ATTR_ENTITY_ID: ["light.front", "light.front"]}
    )
    await hass.async_block_till_done()
    acc = MultiLight(hass, hk_driver, "MultiLight", "light.bar", 1, None)
    hk_driver.add_accessory(acc)

    assert acc.member_ids == ["light.front"]
    assert [serv for serv in acc.services if serv.display_name == SERV_LIGHTBULB] == [
        acc.lightbulbs["light.front"].char_on.service
    ]


@pytest.mark.parametrize(
    "supported_color_modes",
    [[ColorMode.BRIGHTNESS], [ColorMode.HS], [ColorMode.COLOR_TEMP]],
)
async def test_light_brightness(
    hass: HomeAssistant, hk_driver, events: list[Event], supported_color_modes
) -> None:
    """Test light with brightness."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    # Initial value can be anything but 0. If it is 0, it might cause HomeKit to set the
    # brightness to 100 when turning on a light on a freshly booted up server.
    assert acc.char_brightness.value != 0
    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 100

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 102,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 40

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 20,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[0]
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE] == f"Set state to 1, brightness at 20{PERCENTAGE}"
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 40,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[1]
    assert call_turn_on[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 40
    assert len(events) == 2
    assert (
        events[-1].data[ATTR_VALUE] == f"Set state to 1, brightness at 40{PERCENTAGE}"
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 0,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] == f"Set state to 0, brightness at 0{PERCENTAGE}"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 0,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 4
    assert events[-1].data[ATTR_VALUE] == f"Set state to 0, brightness at 0{PERCENTAGE}"

    # 0 is a special case for homekit, see "Handle Brightness"
    # in update_state
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 1
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 100
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 1

    # Ensure floats are handled
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 55.66,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 22
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 108.4,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 43
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.BRIGHTNESS: 0.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 1


async def test_light_color_temperature(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test light with color temperature."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 5263,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_color_temp.value == 190

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 190

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 250,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "color temperature at 250"


@pytest.mark.parametrize(
    "supported_color_modes",
    [["color_temp", "hs"], ["color_temp", "rgb"], ["color_temp", "xy"]],
)
async def test_light_color_temperature_and_rgb_color(
    hass: HomeAssistant, hk_driver, events: list[Event], supported_color_modes
) -> None:
    """Test light with color temperature and rgb color not exposing temperature."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 5263,
            LightEntityStateAttribute.HS_COLOR: (260, 90),
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_color_temp.value == 190
    assert acc.char_hue.value == 27
    assert acc.char_saturation.value == 16

    assert hasattr(acc, "char_color_temp")

    hass.states.async_set(
        entity_id, STATE_ON, {LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4464}
    )
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 224
    assert acc.char_hue.value == 27
    assert acc.char_saturation.value == 27

    hass.states.async_set(
        entity_id, STATE_ON, {LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2840}
    )
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 352
    assert acc.char_hue.value == 28
    assert acc.char_saturation.value == 61

    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]
    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 20,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 250,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 50,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 50,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[0]
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000

    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE]
        == f"Set state to 1, brightness at 20{PERCENTAGE}, color temperature at 250"
    )

    # Only set Hue
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 30,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[1]
    assert call_turn_on[1].data[LightServiceArgument.HS_COLOR] == (30, 50)

    assert events[-1].data[ATTR_VALUE] == "set color at (30, 50)"

    # Only set Saturation
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 20,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[2]
    assert call_turn_on[2].data[LightServiceArgument.HS_COLOR] == (30, 20)

    assert events[-1].data[ATTR_VALUE] == "set color at (30, 20)"

    # Generate a conflict by setting hue and then color temp
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 80,
                }
            ]
        },
        "mock_addr",
    )
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 320,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[3]
    assert call_turn_on[3].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3125
    assert events[-1].data[ATTR_VALUE] == "color temperature at 320"

    # Generate a conflict by setting color temp then saturation
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 404,
                }
            ]
        },
        "mock_addr",
    )
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 35,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[4]
    assert call_turn_on[4].data[LightServiceArgument.HS_COLOR] == (80, 35)
    assert events[-1].data[ATTR_VALUE] == "set color at (80, 35)"

    # Set from HASS
    hass.states.async_set(
        entity_id, STATE_ON, {LightEntityStateAttribute.HS_COLOR: (100, 100)}
    )
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 404
    assert acc.char_hue.value == 100
    assert acc.char_saturation.value == 100


async def test_light_invalid_hs_color(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test light that starts out with an invalid hs color."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "hs",
            LightEntityStateAttribute.HS_COLOR: 260,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_color_temp.value == 153
    assert acc.char_hue.value == 0
    assert acc.char_saturation.value == 75

    assert hasattr(acc, "char_color_temp")

    hass.states.async_set(
        entity_id, STATE_ON, {LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4464}
    )
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 224
    assert acc.char_hue.value == 27
    assert acc.char_saturation.value == 27

    hass.states.async_set(
        entity_id, STATE_ON, {LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2840}
    )
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 352
    assert acc.char_hue.value == 28
    assert acc.char_saturation.value == 61

    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]
    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 20,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 250,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 50,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 50,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[0]
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000

    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE]
        == f"Set state to 1, brightness at 20{PERCENTAGE}, color temperature at 250"
    )

    # Only set Hue
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 30,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[1]
    assert call_turn_on[1].data[LightServiceArgument.HS_COLOR] == (30, 50)

    assert events[-1].data[ATTR_VALUE] == "set color at (30, 50)"

    # Only set Saturation
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 20,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[2]
    assert call_turn_on[2].data[LightServiceArgument.HS_COLOR] == (30, 20)

    assert events[-1].data[ATTR_VALUE] == "set color at (30, 20)"

    # Generate a conflict by setting hue and then color temp
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 80,
                }
            ]
        },
        "mock_addr",
    )
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 320,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[3]
    assert call_turn_on[3].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3125
    assert events[-1].data[ATTR_VALUE] == "color temperature at 320"

    # Generate a conflict by setting color temp then saturation
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 404,
                }
            ]
        },
        "mock_addr",
    )
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 35,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[4]
    assert call_turn_on[4].data[LightServiceArgument.HS_COLOR] == (80, 35)
    assert events[-1].data[ATTR_VALUE] == "set color at (80, 35)"

    # Set from HASS
    hass.states.async_set(
        entity_id, STATE_ON, {LightEntityStateAttribute.HS_COLOR: (100, 100)}
    )
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 404
    assert acc.char_hue.value == 100
    assert acc.char_saturation.value == 100


async def test_light_invalid_values(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test light with a variety of invalid values."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "hs",
            LightEntityStateAttribute.HS_COLOR: (-1, -1),
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_color_temp.value == 153
    assert acc.char_hue.value == 0
    assert acc.char_saturation.value == 0
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: -1,
        },
    )
    await hass.async_block_till_done()
    acc.run()

    assert acc.char_color_temp.value == 153
    assert acc.char_hue.value == 16
    assert acc.char_saturation.value == 100
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: sys.maxsize,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 153
    assert acc.char_hue.value == 220
    assert acc.char_saturation.value == 41

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2000,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 500
    assert acc.char_hue.value == 31
    assert acc.char_saturation.value == 95


async def test_light_out_of_range_color_temp(hass: HomeAssistant, hk_driver) -> None:
    """Test light with an out of range color temp."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "hs",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 4000,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 3000,
            LightEntityStateAttribute.HS_COLOR: (-1, -1),
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_color_temp.value == 333
    assert acc.char_color_temp.properties[PROP_MAX_VALUE] == 333
    assert acc.char_color_temp.properties[PROP_MIN_VALUE] == 250
    assert acc.char_hue.value == 31
    assert acc.char_saturation.value == 95
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 4000,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 3000,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: -1,
        },
    )
    await hass.async_block_till_done()
    acc.run()

    assert acc.char_color_temp.value == 250
    assert acc.char_hue.value == 16
    assert acc.char_saturation.value == 100
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 4000,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 3000,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: sys.maxsize,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 250
    assert acc.char_hue.value == 220
    assert acc.char_saturation.value == 41

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2000,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 250
    assert acc.char_hue.value == 220
    assert acc.char_saturation.value == 41


async def test_reversed_color_temp_min_max(hass: HomeAssistant, hk_driver) -> None:
    """Test light with a reversed color temp min max."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "hs",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 3000,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 4000,
            LightEntityStateAttribute.HS_COLOR: (-1, -1),
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_color_temp.value == 333
    assert acc.char_color_temp.properties[PROP_MAX_VALUE] == 333
    assert acc.char_color_temp.properties[PROP_MIN_VALUE] == 250
    assert acc.char_hue.value == 31
    assert acc.char_saturation.value == 95
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 4000,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 3000,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: -1,
        },
    )
    await hass.async_block_till_done()
    acc.run()

    assert acc.char_color_temp.value == 250
    assert acc.char_hue.value == 16
    assert acc.char_saturation.value == 100
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 4000,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 3000,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: sys.maxsize,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 250
    assert acc.char_hue.value == 220
    assert acc.char_saturation.value == 41

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp", "hs"],
            LightEntityStateAttribute.COLOR_MODE: "color_temp",
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2000,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 250
    assert acc.char_hue.value == 220
    assert acc.char_saturation.value == 41


@pytest.mark.parametrize(
    "supported_color_modes", [[ColorMode.HS], [ColorMode.RGB], [ColorMode.XY]]
)
async def test_light_rgb_color(
    hass: HomeAssistant, hk_driver, events: list[Event], supported_color_modes
) -> None:
    """Test light with rgb_color."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            LightEntityStateAttribute.HS_COLOR: (260, 90),
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 260
    assert acc.char_saturation.value == 90

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 260
    assert acc.char_saturation.value == 90

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.HS_COLOR] == (145, 75)
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "set color at (145, 75)"


async def test_light_restore(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, hk_driver
) -> None:
    """Test setting up an entity from state in the event registry."""
    hass.set_state(CoreState.not_running)

    entity_registry.async_get_or_create(
        "light", "hue", "1234", suggested_object_id="simple"
    )
    entity_registry.async_get_or_create(
        "light",
        "hue",
        "9012",
        suggested_object_id="all_info_set",
        capabilities={"supported_color_modes": ["brightness"], "max": 100},
        supported_features=5,
        original_device_class="mock-device-class",
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START, {})
    await hass.async_block_till_done()

    acc = Light(hass, hk_driver, "Light", "light.simple", 1, None)
    hk_driver.add_accessory(acc)

    assert acc.category == 5  # Lightbulb
    assert acc.chars == []
    assert acc.char_on.value == 0

    acc = Light(hass, hk_driver, "Light", "light.all_info_set", 2, None)
    assert acc.category == 5  # Lightbulb
    assert acc.chars == ["Brightness"]
    assert acc.char_on.value == 0


@pytest.mark.parametrize(
    ("supported_color_modes", "state_props", "turn_on_props_with_brightness"),
    [
        (
            [ColorMode.COLOR_TEMP, ColorMode.RGBW],
            {
                LightEntityStateAttribute.RGBW_COLOR: (128, 50, 0, 255),
                LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
                LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
                LightEntityStateAttribute.BRIGHTNESS: 255,
                LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBW,
            },
            {
                LightServiceArgument.HS_COLOR: (145, 75),
                LightServiceArgument.BRIGHTNESS_PCT: 25,
            },
        ),
        (
            [ColorMode.COLOR_TEMP, ColorMode.RGBWW],
            {
                LightEntityStateAttribute.RGBWW_COLOR: (128, 50, 0, 255, 255),
                LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
                LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
                LightEntityStateAttribute.BRIGHTNESS: 255,
                LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
            },
            {
                LightServiceArgument.HS_COLOR: (145, 75),
                LightServiceArgument.BRIGHTNESS_PCT: 25,
            },
        ),
    ],
)
async def test_light_rgb_with_color_temp(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    supported_color_modes,
    state_props,
    turn_on_props_with_brightness,
) -> None:
    """Test lights with RGBW/RGBWW with color temp support."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            **state_props,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100
    assert acc.char_brightness.value == 100

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.HS_COLOR] == (145, 75)
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "set color at (145, 75)"
    assert acc.char_brightness.value == 100

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 25,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    for k, v in turn_on_props_with_brightness.items():
        assert call_turn_on[-1].data[k] == v
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "brightness at 25%, set color at (145, 75)"
    assert acc.char_brightness.value == 25


@pytest.mark.parametrize(
    ("supported_color_modes", "state_props", "turn_on_props_with_brightness"),
    [
        (
            [ColorMode.RGBW],
            {
                LightEntityStateAttribute.RGBW_COLOR: (128, 50, 0, 255),
                LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
                LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
                LightEntityStateAttribute.BRIGHTNESS: 255,
                LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBW,
            },
            {LightServiceArgument.RGBW_COLOR: (0, 0, 0, 191)},
        ),
        (
            [ColorMode.RGBWW],
            {
                LightEntityStateAttribute.RGBWW_COLOR: (128, 50, 0, 255, 255),
                LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
                LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
                LightEntityStateAttribute.BRIGHTNESS: 255,
                LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
            },
            {LightServiceArgument.RGBWW_COLOR: (0, 0, 0, 165, 26)},
        ),
    ],
)
async def test_light_rgbwx_with_color_temp_and_brightness(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    supported_color_modes,
    state_props,
    turn_on_props_with_brightness,
) -> None:
    """Test lights with RGBW/RGBWW with color temp support and setting brightness."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            **state_props,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100
    assert acc.char_brightness.value == 100

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 200,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    for k, v in turn_on_props_with_brightness.items():
        assert call_turn_on[-1].data[k] == v
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "brightness at 75%, color temperature at 200"
    assert acc.char_brightness.value == 75


async def test_light_rgb_or_w_lights(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
) -> None:
    """Test lights with RGB or W lights."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.RGB,
                ColorMode.WHITE,
            ],
            LightEntityStateAttribute.RGBW_COLOR: (128, 50, 0, 255),
            LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
            LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGB,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100
    assert acc.char_brightness.value == 100
    assert acc.char_color_temp.value == 153

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.HS_COLOR] == (145, 75)
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "set color at (145, 75)"
    assert acc.char_brightness.value == 100

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: acc.min_mireds,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 25,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.WHITE] is True
    assert call_turn_on[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 25
    assert LightServiceArgument.BRIGHTNESS not in call_turn_on[-1].data
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "brightness at 25%, color temperature at 153"
    assert acc.char_brightness.value == 25

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: acc.max_mireds,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[-1].data[LightServiceArgument.WHITE] is True
    assert call_turn_on[-1].data[LightServiceArgument.BRIGHTNESS] == round(
        25 * 255 / 100
    )
    assert LightServiceArgument.BRIGHTNESS_PCT not in call_turn_on[-1].data
    assert len(events) == 3

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.RGB,
                ColorMode.WHITE,
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.WHITE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_hue.value == 0
    assert acc.char_saturation.value == 0
    assert acc.char_brightness.value == 100
    assert acc.char_color_temp.value == 153


@pytest.mark.parametrize(
    ("supported_color_modes", "state_props"),
    [
        (
            [ColorMode.COLOR_TEMP, ColorMode.RGBW],
            {
                LightEntityStateAttribute.RGBW_COLOR: (128, 50, 0, 255),
                LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
                LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
                LightEntityStateAttribute.BRIGHTNESS: 255,
                LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBW,
            },
        ),
        (
            [ColorMode.COLOR_TEMP, ColorMode.RGBWW],
            {
                LightEntityStateAttribute.RGBWW_COLOR: (128, 50, 0, 255, 255),
                LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
                LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
                LightEntityStateAttribute.BRIGHTNESS: 255,
                LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
            },
        ),
    ],
)
async def test_light_rgb_with_white_switch_to_temp(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    supported_color_modes,
    state_props,
) -> None:
    """Test RGBW/RGBWW lights preserve brightness on color temp switch."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: supported_color_modes,
            **state_props,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100
    assert acc.char_brightness.value == 100

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.HS_COLOR] == (145, 75)
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "set color at (145, 75)"
    assert acc.char_brightness.value == 100
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 500,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2000
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "color temperature at 500"
    assert acc.char_brightness.value == 100


async def test_light_rgb_with_hs_color_none(hass: HomeAssistant, hk_driver) -> None:
    """Test lights hs color set to None."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGB],
            LightEntityStateAttribute.RGBWW_COLOR: (128, 50, 0, 255, 255),
            LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
            LightEntityStateAttribute.HS_COLOR: None,
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGB,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 0
    assert acc.char_saturation.value == 75

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 0
    assert acc.char_saturation.value == 75
    assert acc.char_brightness.value == 100


async def test_light_rgbww_with_color_temp_conversion(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
) -> None:
    """Test lights with RGBWW convert color temp as expected."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW],
            LightEntityStateAttribute.RGBWW_COLOR: (128, 50, 0, 255, 255),
            LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
            LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100
    assert acc.char_brightness.value == 100

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.HS_COLOR] == (145, 75)
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "set color at (145, 75)"
    assert acc.char_brightness.value == 100

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 200,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.RGBWW_COLOR] == (0, 0, 0, 220, 35)
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "color temperature at 200"
    assert acc.char_brightness.value == 100

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW],
            LightEntityStateAttribute.RGBWW_COLOR: (0, 0, 0, 128, 255),
            LightEntityStateAttribute.RGB_COLOR: (255, 163, 79),
            LightEntityStateAttribute.HS_COLOR: (28.636, 69.02),
            LightEntityStateAttribute.BRIGHTNESS: 180,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
        },
    )
    await hass.async_block_till_done()

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 100,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 100
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] == "brightness at 100%"
    assert acc.char_brightness.value == 100


async def test_light_rgbw_with_color_temp_conversion(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
) -> None:
    """Test lights with RGBW convert color temp as expected."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBW],
            LightEntityStateAttribute.RGBWW_COLOR: (128, 50, 0, 255, 255),
            LightEntityStateAttribute.RGB_COLOR: (128, 50, 0),
            LightEntityStateAttribute.HS_COLOR: (23.438, 100.0),
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBW,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_hue.value == 23
    assert acc.char_saturation.value == 100
    assert acc.char_brightness.value == 100

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    assert (
        acc.char_color_temp.properties[PROP_MIN_VALUE]
        == acc.char_color_temp.properties[PROP_MAX_VALUE]
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.HS_COLOR] == (145, 75)
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "set color at (145, 75)"
    assert acc.char_brightness.value == 100

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 153,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on
    assert call_turn_on[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[-1].data[LightServiceArgument.RGBW_COLOR] == (0, 0, 0, 255)
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "color temperature at 153"
    assert acc.char_brightness.value == 100


async def test_light_set_brightness_and_color(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test light with all chars in one go."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    # Initial value can be anything but 0. If it is 0, it might cause HomeKit to set the
    # brightness to 100 when turning on a light on a freshly booted up server.
    assert acc.char_brightness.value != 0
    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]
    char_hue_iid = acc.char_hue.to_HAP()[HAP_REPR_IID]
    char_saturation_iid = acc.char_saturation.to_HAP()[HAP_REPR_IID]

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 100

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
            LightEntityStateAttribute.BRIGHTNESS: 102,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 40

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
            LightEntityStateAttribute.HS_COLOR: (4.5, 9.2),
        },
    )
    await hass.async_block_till_done()
    assert acc.char_hue.value == 4
    assert acc.char_saturation.value == 9

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 20,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_hue_iid,
                    HAP_REPR_VALUE: 145,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_saturation_iid,
                    HAP_REPR_VALUE: 75,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[0]
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert call_turn_on[0].data[LightServiceArgument.HS_COLOR] == (145, 75)

    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE]
        == f"Set state to 1, brightness at 20{PERCENTAGE}, set color at (145, 75)"
    )


async def test_light_min_max_mireds(hass: HomeAssistant, hk_driver) -> None:
    """Test mireds are forced to ints."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 1999,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6499,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    assert acc.char_color_temp.properties["maxValue"] == 500
    assert acc.char_color_temp.properties["minValue"] == 153


async def test_light_set_brightness_and_color_temp(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test light with all chars in one go."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    # Initial value can be anything but 0. If it is 0, it might cause HomeKit to set the
    # brightness to 100 when turning on a light on a freshly booted up server.
    assert acc.char_brightness.value != 0
    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]
    char_brightness_iid = acc.char_brightness.to_HAP()[HAP_REPR_IID]
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    acc.run()
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 100

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 102,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_brightness.value == 40

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: (4461),
        },
    )
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 224

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_on_iid, HAP_REPR_VALUE: 1},
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_brightness_iid,
                    HAP_REPR_VALUE: 20,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 250,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)
    assert call_turn_on[0]
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000

    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE]
        == f"Set state to 1, brightness at 20{PERCENTAGE}, color temperature at 250"
    )
