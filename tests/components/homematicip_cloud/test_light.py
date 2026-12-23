"""Tests for HomematicIP Cloud light."""

import json
from unittest.mock import patch

from homematicip.base.enums import OpticalSignalBehaviour, RGBColorState
from homematicip.device import BaseDevice, Dimmer
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homematicip_cloud.light import ATTR_COLOR_NAME
from homeassistant.components.light import (
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityFeature,
    LightEntityStateAttribute,
    LightServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .helper import (
    FIXTURE_DATA,
    HomeFactory,
    async_manipulate_test_data,
    get_and_check_entity_basics,
)


async def test_hmip_light(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipLight."""
    entity_id = "light.treppe_ch"
    entity_name = "Treppe CH"
    device_model = "HmIP-BSL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Treppe"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.ONOFF
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.ONOFF]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)
    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 1
    assert channel.mock_calls[-1][0] == "async_turn_off"
    assert channel.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "on", False)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.ONOFF]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_turn_on"
    assert channel.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "on", True)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON


async def test_hmip_notification_light(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipNotificationLight."""
    entity_id = "light.treppe_alarm_status"
    entity_name = "Treppe Alarm Status"
    device_model = "HmIP-BSL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Treppe"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.HS]
    assert (
        ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == LightEntityFeature.TRANSITION
    )
    channel = hmip_device.functionalChannels[2]
    service_call_counter = len(channel.mock_calls)

    # Send all color via service call.
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness_pct": "100", "transition": 100},
        blocking=True,
    )
    assert channel.mock_calls[-1][0] == "async_set_rgb_dim_level_with_time"
    assert channel.mock_calls[-1][2] == {
        "rgb": "RED",
        "dimLevel": 1.0,
        "onTime": 0,
        "rampTime": 100.0,
    }

    color_list = {
        RGBColorState.WHITE: [0.0, 0.0],
        RGBColorState.RED: [0.0, 100.0],
        RGBColorState.YELLOW: [60.0, 100.0],
        RGBColorState.GREEN: [120.0, 100.0],
        RGBColorState.TURQUOISE: [180.0, 100.0],
        RGBColorState.BLUE: [240.0, 100.0],
        RGBColorState.PURPLE: [300.0, 100.0],
    }

    for color, hs_color in color_list.items():
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": entity_id, "hs_color": hs_color},
            blocking=True,
        )
        assert channel.mock_calls[-1][0] == "async_set_rgb_dim_level_with_time"
        assert channel.mock_calls[-1][2] == {
            "dimLevel": 0.0392156862745098,
            "onTime": 0,
            "rampTime": 0.5,
            "rgb": color,
        }

    assert len(channel.mock_calls) == service_call_counter + 8

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 1, 2)
    await async_manipulate_test_data(
        hass, hmip_device, "simpleRGBColorState", RGBColorState.PURPLE, 2
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[ATTR_COLOR_NAME] == RGBColorState.PURPLE
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.HS]
    assert (
        ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == LightEntityFeature.TRANSITION
    )

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id, "transition": 100}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 9
    assert channel.mock_calls[-1][0] == "async_set_rgb_dim_level_with_time"
    assert channel.mock_calls[-1][2] == {
        "dimLevel": 0.0,
        "onTime": 0,
        "rampTime": 100,
        "rgb": "PURPLE",
    }
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0, 2)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", None, 2)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert not ha_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)


async def test_hmip_notification_light_2(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipNotificationLight."""
    entity_id = "light.bsl2_led_oben"
    entity_name = "BSL2 Led Oben"
    device_model = "HmIP-BSL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_devices=["BSL2"])

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.EFFECT] == "BLINKING_MIDDLE"

    functional_channel = hmip_device.functionalChannels[3]
    service_call_counter = len(functional_channel.mock_calls)

    # Send all color via service call.
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            LightServiceArgument.HS_COLOR: [240.0, 100.0],
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_set_optical_signal"
    assert functional_channel.mock_calls[-1][2] == {
        "opticalSignalBehaviour": OpticalSignalBehaviour.BLINKING_MIDDLE,
        "rgb": RGBColorState.BLUE,
        "dimLevel": 0.5,
    }
    assert service_call_counter + 1 == len(functional_channel.mock_calls)


async def test_hmip_notification_light_2_without_brightness_and_light(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipNotificationLight."""
    entity_id = "light.bsl2_led_oben"
    entity_name = "BSL2 Led Oben"
    device_model = "HmIP-BSL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_devices=["BSL2"])
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    color_before = ha_state.attributes["color_name"]

    functional_channel = hmip_device.functionalChannels[3]
    service_call_counter = len(functional_channel.mock_calls)

    # Send all color via service call.
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            LightServiceArgument.EFFECT: OpticalSignalBehaviour.FLASH_MIDDLE,
        },
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_set_optical_signal"
    assert functional_channel.mock_calls[-1][2] == {
        "opticalSignalBehaviour": OpticalSignalBehaviour.FLASH_MIDDLE,
        "rgb": color_before,
        "dimLevel": 1,
    }
    assert service_call_counter + 1 == len(functional_channel.mock_calls)


async def test_hmip_notification_light_2_turn_off(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipNotificationLight."""
    entity_id = "light.bsl2_led_oben"
    entity_name = "BSL2 Led Oben"
    device_model = "HmIP-BSL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_devices=["BSL2"])

    _ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    functional_channel = hmip_device.functionalChannels[3]
    service_call_counter = len(functional_channel.mock_calls)

    # Send all color via service call.
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_turn_off"
    assert service_call_counter + 1 == len(functional_channel.mock_calls)


async def test_hmip_dimmer(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipDimmer."""
    entity_id = "light.schlafzimmerlicht"
    entity_name = "Schlafzimmerlicht"
    device_model = "HmIP-BDT"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1,)

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness_pct": "100"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1.0,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.BRIGHTNESS
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", None)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert not ha_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)


async def test_hmip_light_measuring(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipLightMeasuring."""
    entity_id = "light.flur_oben"
    entity_name = "Flur oben"
    device_model = "HmIP-BSM"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.ONOFF]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 1
    assert channel.mock_calls[-1][0] == "async_turn_on"
    assert channel.mock_calls[-1][1] == ()
    await async_manipulate_test_data(hass, hmip_device, "on", True)
    await async_manipulate_test_data(hass, hmip_device, "currentPowerConsumption", 50)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.ONOFF
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.ONOFF]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_turn_off"
    assert channel.mock_calls[-1][1] == ()
    await async_manipulate_test_data(hass, hmip_device, "on", False)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF


async def test_hmip_universal_dimmer(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the dimmer light of the HmIP-UDI-PB2 universal dimming channel."""
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS", [Platform.LIGHT]
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["Dimmer Decke"], test_groups=[]
        )
    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    entity_id = "light.dimmer_decke"
    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    assert hass.states.get(entity_id).state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 127


async def test_hmip_wired_multi_dimmer(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipMultiDimmer."""
    entity_id = "light.wired_dimmaktor_3_fach_kuche_raumlich_kuche"
    entity_name = "Wired Dimmaktor – 3-fach (Küche) Raumlich (Küche)"
    device_model = "HmIPW-DRD3"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wired Dimmaktor – 3-fach (Küche)"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1,)

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": "100"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0.39215686274509803,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 1, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.BRIGHTNESS
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", None, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert not ha_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)


async def test_hmip_din_rail_dimmer_3_channel1(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicIP DinRailDimmer3 Channel 1."""
    entity_id = "light.3_dimmer_channel1"
    entity_name = "3-Dimmer Channel1"
    device_model = "HmIP-DRDI3"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["3-Dimmer"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1,)

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": "100"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0.39215686274509803,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 1, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.BRIGHTNESS
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", None, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert not ha_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)


async def test_hmip_din_rail_dimmer_3_channel2(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicIP DinRailDimmer3 Channel 2."""
    entity_id = "light.3_dimmer_channel2"
    entity_name = "3-Dimmer Channel2"
    device_model = "HmIP-DRDI3"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["3-Dimmer"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    channel = hmip_device.functionalChannels[2]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1,)

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": "100"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0.39215686274509803,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 1, channel=2)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.BRIGHTNESS
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0, channel=2)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", None, channel=2)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert not ha_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)


async def test_hmip_din_rail_dimmer_3_channel3(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicIP DinRailDimmer3 Channel 3."""
    entity_id = "light.3_dimmer_esstisch"
    entity_name = "3-Dimmer Esstisch"
    device_model = "HmIP-DRDI3"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["3-Dimmer"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    channel = hmip_device.functionalChannels[3]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1,)

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": "100"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0.39215686274509803,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 1, channel=3)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.BRIGHTNESS
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0, channel=3)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(hass, hmip_device, "dimLevel", None, channel=3)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF
    assert not ha_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)


async def test_hmip_light_hs(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipLight with HS color mode."""
    entity_id = "light.rgbw_controller_channel1"
    entity_name = "RGBW Controller Channel1"
    device_model = "HmIP-RGBW"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["RGBW Controller"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.HS]

    service_call_counter = len(hmip_device.functionalChannels[1].mock_calls)

    # Test turning on with HS color
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, LightServiceArgument.HS_COLOR: [240.0, 100.0]},
        blocking=True,
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 1
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0]
        == "set_hue_saturation_dim_level_async"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {
        "hue": 240.0,
        "saturation_level": 1.0,
        "dim_level": 0.68,
    }

    # Test turning on with HS color
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            LightServiceArgument.HS_COLOR: [220.0, 80.0],
            LightServiceArgument.BRIGHTNESS: 123,
        },
        blocking=True,
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 2
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0]
        == "set_hue_saturation_dim_level_async"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {
        "hue": 220.0,
        "saturation_level": 0.8,
        "dim_level": 0.48,
    }

    # Test turning on with HS color
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, LightServiceArgument.BRIGHTNESS: 40},
        blocking=True,
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 3
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0]
        == "set_hue_saturation_dim_level_async"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {
        "hue": hmip_device.functionalChannels[1].hue,
        "saturation_level": hmip_device.functionalChannels[1].saturationLevel,
        "dim_level": 0.16,
    }


async def test_hmip_light_hs_monochrome(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipLight with monochrome mode (no hue/saturation support)."""
    entity_id = "light.rgbw_controller_channel1"
    entity_name = "RGBW Controller Channel1"
    device_model = "HmIP-RGBW"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["RGBW Controller"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    # Simulate monochrome mode by setting hue and saturationLevel to None
    await async_manipulate_test_data(hass, hmip_device, "hue", None, channel=1)
    await async_manipulate_test_data(
        hass, hmip_device, "saturationLevel", None, channel=1
    )
    await async_manipulate_test_data(hass, hmip_device, "dimLevel", 0.5, channel=1)

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_ON
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.BRIGHTNESS
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.BRIGHTNESS]

    service_call_counter = len(hmip_device.functionalChannels[1].mock_calls)

    # Test turning on in monochrome mode - should use set_dim_level_async
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, LightServiceArgument.BRIGHTNESS: 200},
        blocking=True,
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 1
    assert hmip_device.functionalChannels[1].mock_calls[-1][0] == "set_dim_level_async"
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {
        "dim_level": 0.78,
    }


async def test_hmip_light_color_temp(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipColorLight with color temperature mode."""
    entity_id = "light.led_strip_channel1"
    entity_name = "LED Strip Channel1"
    device_model = "HmIP-LSC"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["LED Strip"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert (
        ha_state.attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.COLOR_TEMP
    )
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 4250
    assert (
        ha_state.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN]
        == 2000
    )
    assert (
        ha_state.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN]
        == 6500
    )

    service_call_counter = len(hmip_device.functionalChannels[1].mock_calls)

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: 3000,
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 1
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0]
        == "set_color_temperature_dim_level_async"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {
        "color_temperature": 3000,
        "dim_level": 0.5,
    }

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][0] == "set_dim_level_async"
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {"dim_level": 1.0}

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, LightServiceArgument.HS_COLOR: [120, 80]},
        blocking=True,
    )
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0]
        == "set_hue_saturation_dim_level_async"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][2] == {
        "hue": 120,
        "saturation_level": 0.8,
        "dim_level": 0.25,
    }

    # a color set in the app switches the light to HS, color temperature stays
    await async_manipulate_test_data(hass, hmip_device, "hue", 120, channel=1)
    await async_manipulate_test_data(
        hass, hmip_device, "saturationLevel", 0.8, channel=1
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]


async def test_hmip_wired_push_button_led(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipOpticalSignalLight."""
    entity_id = "light.wired_taster_6_fach_led_1"
    entity_name = "Wired Taster 6-fach LED 1"
    device_model = "HmIPW-WRC6"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wired Taster 6-fach"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.HS]
    assert (
        ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == LightEntityFeature.EFFECT
    )
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 127
    assert ha_state.attributes[ATTR_COLOR_NAME] == "GREEN"

    functional_channel = next(
        ch for ch in hmip_device.functionalChannels if ch.index == 7
    )
    service_call_counter = len(functional_channel.mock_calls)

    # Test turning on with color and brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            LightServiceArgument.HS_COLOR: [240.0, 100.0],
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_set_optical_signal"
    assert functional_channel.mock_calls[-1][2] == {
        "opticalSignalBehaviour": OpticalSignalBehaviour.ON,
        "rgb": "BLUE",
        "dimLevel": 0.5,
    }
    assert len(functional_channel.mock_calls) == service_call_counter + 1

    # Test turning on with effect
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, LightServiceArgument.EFFECT: "blinking"},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_set_optical_signal"
    assert (
        functional_channel.mock_calls[-1][2]["opticalSignalBehaviour"]
        == OpticalSignalBehaviour.BLINKING_MIDDLE
    )
    assert len(functional_channel.mock_calls) == service_call_counter + 2


async def test_hmip_wired_push_button_led_turn_off(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipOpticalSignalLight turn off."""
    entity_id = "light.wired_taster_6_fach_led_1"
    entity_name = "Wired Taster 6-fach LED 1"
    device_model = "HmIPW-WRC6"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wired Taster 6-fach"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_ON

    functional_channel = next(
        ch for ch in hmip_device.functionalChannels if ch.index == 7
    )
    service_call_counter = len(functional_channel.mock_calls)

    # Test turning off
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_set_optical_signal"
    assert functional_channel.mock_calls[-1][2] == {
        "opticalSignalBehaviour": OpticalSignalBehaviour.OFF,
        "rgb": "GREEN",
        "dimLevel": 0.0,
    }
    assert len(functional_channel.mock_calls) == service_call_counter + 1

    # Verify state after turning off
    await async_manipulate_test_data(
        hass, hmip_device, "on", False, channel_real_index=7
    )
    await async_manipulate_test_data(
        hass, hmip_device, "dimLevel", 0.0, channel_real_index=7
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF


async def test_hmip_wired_push_button_led_2(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipOpticalSignalLight second LED."""
    entity_id = "light.wired_taster_6_fach_led_2"
    entity_name = "Wired Taster 6-fach LED 2"
    device_model = "HmIPW-WRC6"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Wired Taster 6-fach"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.HS]
    assert (
        ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == LightEntityFeature.EFFECT
    )

    functional_channel = next(
        ch for ch in hmip_device.functionalChannels if ch.index == 8
    )
    service_call_counter = len(functional_channel.mock_calls)

    # Test turning on second LED
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "async_set_optical_signal"
    assert len(functional_channel.mock_calls) == service_call_counter + 1


async def test_hmip_combination_signalling_light(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCombinationSignallingLight (HmIP-MP3P)."""
    entity_id = "light.kombisignalmelder"
    entity_name = "Kombisignalmelder"
    device_model = "HmIP-MP3P"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Kombisignalmelder"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    # Fixture has dimLevel=0.5, simpleRGBColorState=RED, on=true
    assert ha_state.state == STATE_ON
    assert ha_state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert ha_state.attributes[
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ] == [ColorMode.HS]
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert ha_state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 127  # 0.5 * 255
    assert (
        ha_state.attributes[LightEntityStateAttribute.HS_COLOR] == (0.0, 100.0)  # RED
    )

    functional_channel = hmip_device.functionalChannels[1]
    service_call_counter = len(functional_channel.mock_calls)

    # Test turn_on with color and brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            LightServiceArgument.HS_COLOR: [240.0, 100.0],
            LightServiceArgument.BRIGHTNESS: 255,
        },
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "set_rgb_dim_level_async"
    assert functional_channel.mock_calls[-1][2] == {
        "rgb_color_state": "BLUE",
        "dim_level": 1.0,
    }
    assert len(functional_channel.mock_calls) == service_call_counter + 1

    # Test turn_off
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "turn_off_async"
    assert len(functional_channel.mock_calls) == service_call_counter + 2

    # Test state update when turned off
    await async_manipulate_test_data(hass, hmip_device, "on", False, channel=1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_OFF


async def test_hmip_light_unique_ids(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that every light channel keeps its unique id."""
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=None, test_groups=None
    )

    assert {
        entry.entity_id: entry.unique_id
        for entry in entity_registry.entities.values()
        if entry.domain == "light"
    } == {
        "light.3_dimmer_channel1": "3014F711A000DIN_RAIL_DIMMER3_1_dimmer",
        "light.3_dimmer_channel2": "3014F711A000DIN_RAIL_DIMMER3_2_dimmer",
        "light.3_dimmer_esstisch": "3014F711A000DIN_RAIL_DIMMER3_3_dimmer",
        "light.bsl2": "3014F711000000000000BSL2_1_light",
        "light.bsl2_led_oben": "3014F711000000000000BSL2_3_notification_light",
        "light.bsl2_led_unten": "3014F711000000000000BSL2_2_notification_light",
        "light.dali_gateway_spot_l5": "3014F711000000000000DALI_3_color_light",
        "light.dali_gateway_spot_r4": "3014F711000000000000DALI_1_color_light",
        "light.dali_gateway_spot_r5": "3014F711000000000000DALI_2_color_light",
        "light.flur_oben": "3014F7110000000000000108_1_light",
        "light.hmip_hcu_channel1": "3014F7110000000000000HCU_1_notification_light",
        "light.kombisignalmelder": "3014F7110000000000000MP3_1_combination_signalling_light",
        "light.led_strip_channel1": "3014F7110000000000000LSC_1_color_light",
        "light.rgbw_controller_channel1": "3014F71100000000000RGBW2_1_color_light",
        "light.rgbw_controller_channel2": "3014F71100000000000RGBW2_2_color_light",
        "light.rgbw_controller_channel3": "3014F71100000000000RGBW2_3_color_light",
        "light.rgbw_controller_channel4": "3014F71100000000000RGBW2_4_color_light",
        "light.schlafzimmerlicht": "3014F711AAAA000000000005_1_dimmer",
        "light.dimmer_decke": "3014F7110000000000000UDI_1_dimmer",
        "light.treppe_alarm_status": "3014F711BSL0000000000050_2_notification_light",
        "light.treppe_bottom": "3014F711BSL0000000000050_3_notification_light",
        "light.treppe_ch": "3014F711BSL0000000000050_1_light",
        "light.wandtaster_6_fach_led_led_1": "3014F711000000000WRC6230_9_optical_signal_light",
        "light.wandtaster_6_fach_led_led_2": "3014F711000000000WRC6230_10_optical_signal_light",
        "light.wandtaster_6_fach_led_led_3": "3014F711000000000WRC6230_11_optical_signal_light",
        "light.wandtaster_6_fach_led_led_4": "3014F711000000000WRC6230_12_optical_signal_light",
        "light.wandtaster_6_fach_led_led_5": "3014F711000000000WRC6230_13_optical_signal_light",
        "light.wandtaster_6_fach_led_led_6": "3014F711000000000WRC6230_14_optical_signal_light",
        "light.wired_dimmaktor_3_fach_kuche_raumlich_kinderzimmer_oben": "3014F711000WIREDDIMMER3_3_dimmer",
        "light.wired_dimmaktor_3_fach_kuche_raumlich_kuche": "3014F711000WIREDDIMMER3_1_dimmer",
        "light.wired_dimmaktor_3_fach_kuche_raumlicht_bad_oben": "3014F711000WIREDDIMMER3_2_dimmer",
        "light.wired_taster_6_fach_led_1": "3014F711000000000000WRC6_7_optical_signal_light",
        "light.wired_taster_6_fach_led_2": "3014F711000000000000WRC6_8_optical_signal_light",
    }


async def test_hmip_light_unknown_device_type(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device type the library does not know is dimmed by its channel."""
    device_data = json.loads(FIXTURE_DATA)["devices"]["3014F711AAAA000000000005"]
    device_data.update(
        id="3014F711000000000000UNKN", label="Unknown dimmer", type="NEW_DIMMER"
    )
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown dimmer"], extra_devices=[device_data]
    )
    entity_id = "light.unknown_dimmer"
    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    assert isinstance(hmip_device, BaseDevice)
    assert not isinstance(hmip_device, Dimmer)
    assert (
        entity_registry.async_get(entity_id).unique_id
        == "3014F711000000000000UNKN_1_dimmer"
    )

    channel = hmip_device.functionalChannels[1]
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert channel.mock_calls[-1][0] == "async_set_dim_level"
    assert channel.mock_calls[-1][1] == (1,)
