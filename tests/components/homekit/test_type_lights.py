"""Test different accessory types: Lights."""

from datetime import timedelta
import sys

from pyhap.const import HAP_REPR_AID, HAP_REPR_CHARS, HAP_REPR_IID, HAP_REPR_VALUE
from pyhap.util import is_callback
import pytest
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    ATTR_VALUE,
    CONF_ADAPTIVE_LIGHTING,
    CONF_FLOOR_RGB_COLOR,
    CONF_MAX_COLOR_TEMP_KELVIN,
    CONF_MIN_COLOR_TEMP_KELVIN,
    CONF_RGB_BELOW_KELVIN,
    CONF_WARM_RGB_COLOR,
    PROP_MAX_VALUE,
    PROP_MIN_VALUE,
)
from homeassistant.components.homekit.type_lights import (
    CHANGE_COALESCE_TIME_WINDOW,
    Light,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightServiceArgument,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_START,
    PERCENTAGE,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.color import color_temperature_to_rgbww


async def _wait_for_light_coalesce(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CHANGE_COALESCE_TIME_WINDOW)
    )
    await hass.async_block_till_done()


def test_light_run_is_a_pyhap_callback() -> None:
    """Light.run must stay a pyhap callback so the driver runs it on the loop.

    Without the marker AccessoryDriver dispatches run() to an executor thread,
    and the state listeners it registers are event-loop only.
    """
    assert is_callback(Light.run)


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


async def test_colour_only_write_does_not_turn_on_an_off_light(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Test a colour only write is dropped while an adaptive light is off.

    Adaptive lighting keeps sending colour temperature to accessories that are
    off, and a write without the On characteristic would otherwise reach
    light.turn_on and switch the light on by itself.
    """
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 5263,
        },
    )
    await hass.async_block_till_done()
    acc = Light(
        hass,
        hk_driver,
        "Light",
        entity_id,
        1,
        {CONF_ADAPTIVE_LIGHTING: True},
    )
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]

    async def set_chars(chars: list[dict]) -> None:
        await hk_driver.async_set_characteristics({HAP_REPR_CHARS: chars}, "mock_addr")

    colour_write = {
        HAP_REPR_AID: acc.aid,
        HAP_REPR_IID: char_color_temp_iid,
        HAP_REPR_VALUE: 250,
    }

    # A colour only write while the light is off is dropped.
    await set_chars([colour_write])
    await _wait_for_light_coalesce(hass)
    assert not call_turn_on
    assert not events

    # Asking for On in the same write still turns the light on.
    await set_chars(
        [
            {
                HAP_REPR_AID: acc.aid,
                HAP_REPR_IID: char_on_iid,
                HAP_REPR_VALUE: 1,
            },
            colour_write,
        ]
    )
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000

    # And once the light is on, colour keeps being applied as before.
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 5263,
        },
    )
    await hass.async_block_till_done()
    await set_chars([colour_write])
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 2


async def test_max_color_temp_kelvin_override_rounds_inward(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The configured cool end never advertises a temperature above the ceiling."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"]},
    )
    await hass.async_block_till_done()
    acc = Light(
        hass,
        hk_driver,
        "Light",
        entity_id,
        1,
        {CONF_MAX_COLOR_TEMP_KELVIN: 6500},
    )

    # 1e6 / 6500 = 153.8 mireds: floor would advertise 153 (6535 K, above the
    # configured ceiling), ceil advertises 154 (6493 K).
    assert acc.char_color_temp.properties[PROP_MIN_VALUE] == 154


@pytest.mark.parametrize(
    "overrides",
    [
        {CONF_MAX_COLOR_TEMP_KELVIN: 1500},
        {CONF_MIN_COLOR_TEMP_KELVIN: 7000},
    ],
)
async def test_inverted_kelvin_override_falls_back_to_the_entity_range(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, int],
) -> None:
    """An override that would invert the range is ignored, not sorted."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, overrides)

    # Both overrides cross the entity's 2000-6500 K range, so the advertised
    # range stays the entity one instead of sorting into 1500-2000 K.
    assert acc.char_color_temp.properties[PROP_MIN_VALUE] == 153
    assert acc.char_color_temp.properties[PROP_MAX_VALUE] == 500
    assert "invert the colour temperature range" in caplog.text


async def test_rgbww_mixing_uses_the_range_the_entity_reports(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Narrowing the advertised range does not move the white channel endpoints."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    acc = Light(
        hass,
        hk_driver,
        "Light",
        entity_id,
        1,
        {CONF_MIN_COLOR_TEMP_KELVIN: 2700},
    )
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    # HomeKit only sees the 2700 K override as the warmest end.
    assert acc.char_color_temp.properties[PROP_MAX_VALUE] == 370

    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_color_temp_iid,
                    HAP_REPR_VALUE: 370,
                }
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)

    # The bulb is asked for 2702 K inside its real 2000-6500 K range, not for
    # the full warm channel of a range that starts at 2700 K.
    assert call_turn_on[0].data[LightServiceArgument.RGBWW_COLOR] == (
        color_temperature_to_rgbww(2702, 255, 2000, 6500)
    )


async def test_colour_only_write_turns_on_a_light_without_adaptive(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Without adaptive lighting a colour write keeps the old turn_on behaviour."""
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 5263,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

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

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000


async def test_colour_write_after_turn_on_is_not_dropped(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A colour write racing a pending turn_on still reaches the light.

    The Home app can send On and the colour in separate writes more than the
    coalescing window apart; the state still reports off when the colour write
    is processed, but the light is already turning on.
    """
    entity_id = "light.demo"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 5263,
        },
    )
    await hass.async_block_till_done()
    acc = Light(
        hass,
        hk_driver,
        "Light",
        entity_id,
        1,
        {CONF_ADAPTIVE_LIGHTING: True},
    )
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    char_on_iid = acc.char_on.to_HAP()[HAP_REPR_IID]

    async def set_chars(chars: list[dict]) -> None:
        await hk_driver.async_set_characteristics({HAP_REPR_CHARS: chars}, "mock_addr")

    await set_chars(
        [
            {
                HAP_REPR_AID: acc.aid,
                HAP_REPR_IID: char_on_iid,
                HAP_REPR_VALUE: 1,
            }
        ]
    )
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1
    # The state still reports off: the service call has not landed yet.
    state = hass.states.get(entity_id)
    assert state is not None and state.state == STATE_OFF

    await set_chars(
        [
            {
                HAP_REPR_AID: acc.aid,
                HAP_REPR_IID: char_color_temp_iid,
                HAP_REPR_VALUE: 250,
            }
        ]
    )
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 2
    assert call_turn_on[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000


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


async def test_light_below_the_white_floor_uses_the_warm_colour(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A temperature the white channel cannot show is sent as a colour."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP,
                ColorMode.HS,
            ],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    config = {CONF_RGB_BELOW_KELVIN: 2700, CONF_WARM_RGB_COLOR: (255, 124, 7)}
    acc = Light(hass, hk_driver, "Light", entity_id, 1, config)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    char_color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    async def set_mireds(mireds: int) -> dict:
        await hk_driver.async_set_characteristics(
            {
                HAP_REPR_CHARS: [
                    {
                        HAP_REPR_AID: acc.aid,
                        HAP_REPR_IID: char_color_temp_iid,
                        HAP_REPR_VALUE: mireds,
                    },
                ]
            },
            "mock_addr",
        )
        await _wait_for_light_coalesce(hass)
        return call_turn_on[-1].data

    # The warmest end of the range is the configured colour.
    assert (await set_mireds(500))[LightServiceArgument.RGB_COLOR] == (255, 124, 7)
    # In between, the colour is blended from the floor's white.
    red, green, blue = (await set_mireds(425))[LightServiceArgument.RGB_COLOR]
    assert red == 255
    assert 124 < green < 167
    assert 7 < blue < 87
    # At or above the floor the white channel is used as before.
    data = await set_mireds(370)
    assert data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2702
    assert LightServiceArgument.RGB_COLOR not in data


async def test_light_below_the_white_floor_starts_from_the_floor_colour(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Just below the floor the colour matches the white it replaces."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP,
                ColorMode.HS,
            ],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
        },
    )
    await hass.async_block_till_done()
    config = {
        CONF_RGB_BELOW_KELVIN: 2700,
        CONF_WARM_RGB_COLOR: (255, 72, 0),
        CONF_FLOOR_RGB_COLOR: (255, 130, 30),
    }
    acc = Light(hass, hk_driver, "Light", entity_id, 1, config)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: acc.char_color_temp.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 371,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)

    assert call_turn_on[-1].data[LightServiceArgument.RGB_COLOR] == (255, 130, 30)


async def test_light_without_colour_ignores_the_warm_colour(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A white only light keeps clamping to its own colour temperature."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
        },
    )
    await hass.async_block_till_done()
    config = {CONF_RGB_BELOW_KELVIN: 2700, CONF_WARM_RGB_COLOR: (255, 124, 7)}
    acc = Light(hass, hk_driver, "Light", entity_id, 1, config)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: acc.char_color_temp.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 500,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)

    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2000
    assert LightServiceArgument.RGB_COLOR not in call_turn_on[0].data


@pytest.mark.parametrize(
    ("color_modes", "color_key", "expected_colour"),
    [
        pytest.param(
            [ColorMode.RGBWW],
            LightServiceArgument.RGBWW_COLOR,
            (255, 124, 7, 0, 0),
            id="rgbww",
        ),
        pytest.param(
            [ColorMode.COLOR_TEMP, ColorMode.RGBW],
            LightServiceArgument.RGBW_COLOR,
            (255, 124, 7, 0),
            id="rgbw",
        ),
        pytest.param(
            [ColorMode.COLOR_TEMP, ColorMode.RGB],
            LightServiceArgument.RGB_COLOR,
            (255, 124, 7),
            id="rgb",
        ),
    ],
)
async def test_warm_colour_is_sent_in_the_native_channels_of_the_light(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    color_modes: list[ColorMode],
    color_key: str,
    expected_colour: tuple[int, ...],
) -> None:
    """The calibrated colour keeps the white channels off and the brightness."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: color_modes,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    config = {CONF_RGB_BELOW_KELVIN: 2700, CONF_WARM_RGB_COLOR: (255, 124, 7)}
    acc = Light(hass, hk_driver, "Light", entity_id, 1, config)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: acc.char_color_temp.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 500,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: acc.char_brightness.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: 60,
                },
            ]
        },
        "mock_addr",
    )
    await _wait_for_light_coalesce(hass)

    assert call_turn_on[-1].data[color_key] == expected_colour
    assert call_turn_on[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 60


async def test_min_override_is_checked_against_the_max_override_supplied(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Two overrides that agree are taken together, outside the entity's range."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: ["color_temp"],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 2400,
        },
    )
    await hass.async_block_till_done()
    acc = Light(
        hass,
        hk_driver,
        "Light",
        entity_id,
        1,
        {CONF_MIN_COLOR_TEMP_KELVIN: 2700, CONF_MAX_COLOR_TEMP_KELVIN: 6500},
    )

    # 2700 K is 370 mireds and 6500 K is 153.8, rounded inward to 154.
    assert acc.char_color_temp.properties[PROP_MIN_VALUE] == 154
    assert acc.char_color_temp.properties[PROP_MAX_VALUE] == 370
