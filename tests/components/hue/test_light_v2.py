"""Philips Hue lights platform tests for V2 bridge/api."""

import asyncio
from copy import deepcopy
from typing import Any
from unittest.mock import Mock, patch

import probatio
import pytest

from homeassistant.components.hue.const import DOMAIN, HueService
from homeassistant.components.hue.v2.light import GRADIENT_COALESCE_DELAY
from homeassistant.components.light import ColorMode
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import color as color_util
from homeassistant.util.json import JsonArrayType

from .conftest import replace_resources, setup_platform
from .const import (
    FAKE_DEVICE,
    FAKE_GRADIENT_LIGHT,
    FAKE_LIGHT,
    FAKE_ZIGBEE_CONNECTIVITY,
)

GRADIENT_LIGHT_ID = "8015b17f-8336-415b-966a-b364bd082397"
GRADIENT_LIGHT_ENTITY_ID = "light.hue_light_with_color_and_color_temperature_gradient"
GRADIENT_SEGMENT_ENTITY_IDS = [
    f"{GRADIENT_LIGHT_ENTITY_ID}_segment_{number}" for number in range(1, 6)
]
# the gradient points of the gradient light in the test data
GRADIENT_POINTS = [
    (0.5022, 0.4466),
    (0.4806, 0.4484),
    (0.5022, 0.4466),
    (0.5614, 0.4058),
    (0.5022, 0.4466),
]


def gradient_json(points: list[tuple[float, float]]) -> dict[str, Any]:
    """Return the gradient part of a light PUT request for the given points."""
    return {
        "points": [{"color": {"xy": {"x": x, "y": y}}} for x, y in points],
        "mode": "interpolated_palette",
    }


COLOR_LIGHT_ID = "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1"
COLOR_LIGHT_ENTITY_ID = "light.hue_light_with_color_and_color_temperature_1"
WHITE_LIGHT_ID = "3a6710fa-4474-4eba-b533-5e6e72968feb"
WHITE_LIGHT_ENTITY_ID = "light.test_room_hue_light_with_color_temperature_only"
# A light which does not report the signaling feature
NO_SIGNALING_LIGHT_ENTITY_ID = "light.hue_light_with_color_only"
ZONE_GROUPED_LIGHT_ID = "f2416154-9607-43ab-a684-4453108a200e"
ZONE_ENTITY_ID = "light.test_zone"

ALL_SIGNALS = ["no_signal", "on_off", "on_off_color", "alternating"]
SIGNAL_VALUES = {
    COLOR_LIGHT_ID: ALL_SIGNALS,
    WHITE_LIGHT_ID: ["no_signal", "on_off"],
    ZONE_GROUPED_LIGHT_ID: ALL_SIGNALS,
}


@pytest.fixture
def v2_resources_with_signaling(
    v2_resources_test_data: JsonArrayType,
) -> JsonArrayType:
    """Return the V2 resources mock data with the signaling feature added."""
    return replace_resources(
        v2_resources_test_data,
        [
            {**resource, "signaling": {"signal_values": SIGNAL_VALUES[resource["id"]]}}
            for resource in v2_resources_test_data
            if resource["id"] in SIGNAL_VALUES
        ],
    )


async def test_lights(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
) -> None:
    """Test if all v2 lights get created with correct features."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)
    # there shouldn't have been any requests at this point
    assert len(mock_bridge_v2.mock_requests) == 0
    # 13 entities should be created from test data
    assert len(hass.states.async_all()) == 13

    # test light which supports color and color temperature
    light_1 = hass.states.get("light.hue_light_with_color_and_color_temperature_1")
    assert light_1 is not None
    assert (
        light_1.attributes["friendly_name"]
        == "Hue light with color and color temperature 1"
    )
    assert light_1.state == "on"
    assert light_1.attributes["brightness"] == int(46.85 / 100 * 255)
    assert light_1.attributes["mode"] == "normal"
    assert light_1.attributes["color_mode"] == ColorMode.XY
    assert set(light_1.attributes["supported_color_modes"]) == {
        ColorMode.COLOR_TEMP,
        ColorMode.XY,
    }
    assert light_1.attributes["xy_color"] == (0.5614, 0.4058)
    assert light_1.attributes["max_color_temp_kelvin"] == 6535
    assert light_1.attributes["min_color_temp_kelvin"] == 2000
    assert light_1.attributes["dynamics"] == "dynamic_palette"
    assert light_1.attributes["effect_list"] == ["off", "candle", "fire"]
    assert light_1.attributes["effect"] == "off"

    # test light which supports color temperature only
    light_2 = hass.states.get("light.test_room_hue_light_with_color_temperature_only")
    assert light_2 is not None
    assert (
        light_2.attributes["friendly_name"] == "Hue light with color temperature only"
    )
    assert light_2.state == "off"
    assert light_2.attributes["mode"] == "normal"
    assert light_2.attributes["supported_color_modes"] == [ColorMode.COLOR_TEMP]
    assert light_2.attributes["max_color_temp_kelvin"] == 6535
    assert light_2.attributes["min_color_temp_kelvin"] == 2202
    assert light_2.attributes["dynamics"] == "none"
    assert light_2.attributes["effect_list"] == ["off", "candle", "sunrise"]

    # test light which supports color only
    light_3 = hass.states.get("light.hue_light_with_color_only")
    assert light_3 is not None
    assert light_3.attributes["friendly_name"] == "Hue light with color only"
    assert light_3.state == "on"
    assert light_3.attributes["brightness"] == 128
    assert light_3.attributes["mode"] == "normal"
    assert light_3.attributes["supported_color_modes"] == [ColorMode.XY]
    assert light_3.attributes["color_mode"] == ColorMode.XY
    assert light_3.attributes["dynamics"] == "dynamic_palette"

    # test light which supports on/off only
    light_4 = hass.states.get("light.test_room_hue_on_off_light")
    assert light_4 is not None
    assert light_4.attributes["friendly_name"] == "Hue on/off light"
    assert light_4.state == "off"
    assert light_4.attributes["mode"] == "normal"
    assert light_4.attributes["supported_color_modes"] == [ColorMode.ONOFF]

    # test gradient light, which groups a segment light per gradient point
    light_5 = hass.states.get(GRADIENT_LIGHT_ENTITY_ID)
    assert light_5 is not None
    assert light_5.attributes["group_entities"] == GRADIENT_SEGMENT_ENTITY_IDS
    segment_1 = hass.states.get(GRADIENT_SEGMENT_ENTITY_IDS[0])
    assert segment_1 is not None
    assert (
        segment_1.attributes["friendly_name"]
        == "Hue light with color and color temperature gradient Segment 1"
    )
    assert segment_1.state == "on"
    assert segment_1.attributes["brightness"] == light_5.attributes["brightness"]
    assert segment_1.attributes["supported_color_modes"] == [ColorMode.XY]
    assert segment_1.attributes["color_mode"] == ColorMode.XY
    assert segment_1.attributes["xy_color"] == GRADIENT_POINTS[0]
    segment_5 = hass.states.get(GRADIENT_SEGMENT_ENTITY_IDS[4])
    assert segment_5 is not None
    assert (
        segment_5.attributes["friendly_name"]
        == "Hue light with color and color temperature gradient Segment 5"
    )
    assert segment_5.attributes["xy_color"] == GRADIENT_POINTS[4]
    assert (
        entity_registry.async_get(GRADIENT_SEGMENT_ENTITY_IDS[0]).unique_id
        == f"{GRADIENT_LIGHT_ID}_segment_1"
    )
    assert (
        entity_registry.async_get(GRADIENT_SEGMENT_ENTITY_IDS[4]).unique_id
        == f"{GRADIENT_LIGHT_ID}_segment_5"
    )
    assert entity_registry.async_get(GRADIENT_LIGHT_ENTITY_ID).hidden_by is None
    assert (
        entity_registry.async_get(GRADIENT_SEGMENT_ENTITY_IDS[0]).hidden_by
        == er.RegistryEntryHider.INTEGRATION
    )


async def test_light_turn_on_service(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test calling the turn on service on a light."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    test_light_id = "light.test_room_hue_light_with_color_temperature_only"

    # verify the light is off before we start
    assert hass.states.get(test_light_id).state == "off"

    # now call the HA turn_on service
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "brightness_pct": 100, "color_temp_kelvin": 3333},
        blocking=True,
    )

    # PUT request should have been sent to device with correct params
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["method"] == "put"
    assert mock_bridge_v2.mock_requests[0]["json"]["on"]["on"] is True
    assert mock_bridge_v2.mock_requests[0]["json"]["dimming"]["brightness"] == 100
    assert mock_bridge_v2.mock_requests[0]["json"]["color_temperature"]["mirek"] == 300

    # Now generate update event by emitting the json we've sent as incoming event
    event = {
        "id": "3a6710fa-4474-4eba-b533-5e6e72968feb",
        "type": "light",
        **mock_bridge_v2.mock_requests[0]["json"],
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # the light should now be on
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["mode"] == "normal"
    assert test_light.attributes["supported_color_modes"] == [ColorMode.COLOR_TEMP]
    assert test_light.attributes["color_mode"] == ColorMode.COLOR_TEMP
    assert test_light.attributes["brightness"] == 255

    # test again with sending transition with 250ms which should round up to 200ms
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "brightness_pct": 50, "transition": 0.25},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 2
    assert mock_bridge_v2.mock_requests[1]["json"]["on"]["on"] is True
    assert mock_bridge_v2.mock_requests[1]["json"]["dynamics"]["duration"] == 200

    # test again with sending long flash
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "flash": "long"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 3
    assert mock_bridge_v2.mock_requests[2]["json"]["alert"]["action"] == "breathe"

    # test again with sending short flash
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "flash": "short"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 4
    assert mock_bridge_v2.mock_requests[3]["json"]["identify"]["action"] == "identify"

    # test again with sending a colortemperature which is out of range
    # which should be normalized to the upper/lower bounds Hue can handle
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "color_temp_kelvin": 20000},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 5
    assert mock_bridge_v2.mock_requests[4]["json"]["color_temperature"]["mirek"] == 153
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "color_temp_kelvin": 1818},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 6
    assert mock_bridge_v2.mock_requests[5]["json"]["color_temperature"]["mirek"] == 454

    # test enable an effect
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "effect": "candle"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 7
    assert mock_bridge_v2.mock_requests[6]["json"]["effects"]["effect"] == "candle"
    # fire event to update effect in HA state
    event = {
        "id": "3a6710fa-4474-4eba-b533-5e6e72968feb",
        "type": "light",
        "effects": {"status": "candle"},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.attributes["effect"] == "candle"

    # test disable effect
    # it should send a request with effect set to "no_effect"
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "effect": "off"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 8
    assert mock_bridge_v2.mock_requests[7]["json"]["effects"]["effect"] == "no_effect"
    # fire event to update effect in HA state
    event = {
        "id": "3a6710fa-4474-4eba-b533-5e6e72968feb",
        "type": "light",
        "effects": {"status": "no_effect"},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.attributes["effect"] == "off"

    # test turn on with useless effect
    # it should send a effect in the request if the device has no effect active
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "effect": "off"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 9
    assert "effects" not in mock_bridge_v2.mock_requests[8]["json"]

    # test timed effect
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id, "effect": "sunrise", "transition": 6},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 10
    assert (
        mock_bridge_v2.mock_requests[9]["json"]["timed_effects"]["effect"] == "sunrise"
    )
    assert mock_bridge_v2.mock_requests[9]["json"]["timed_effects"]["duration"] == 6000


@pytest.mark.parametrize(
    ("entity_id", "resource_id", "effect_status", "service_data", "expected_json"),
    [
        pytest.param(
            "light.hue_light_with_color_and_color_temperature_1",
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "no_effect",
            {"effect": "candle", "xy_color": [0.123, 0.456]},
            {
                "on": {"on": True},
                "color": {"xy": {"x": 0.123, "y": 0.456}},
                "effects_v2": {
                    "action": {
                        "effect": "candle",
                        "parameters": {"color": {"xy": {"x": 0.123, "y": 0.456}}},
                    }
                },
            },
            id="effect_with_xy_color",
        ),
        pytest.param(
            "light.hue_light_with_color_and_color_temperature_1",
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "no_effect",
            {"effect": "fire", "color_temp_kelvin": 2500},
            {
                "on": {"on": True},
                "color_temperature": {"mirek": 400},
                "effects_v2": {
                    "action": {
                        "effect": "fire",
                        "parameters": {"color_temperature": {"mirek": 400}},
                    }
                },
            },
            id="effect_with_color_temp",
        ),
        pytest.param(
            "light.hue_light_with_color_and_color_temperature_1",
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "no_effect",
            {"effect": "candle"},
            {"on": {"on": True}, "effects": {"effect": "candle"}},
            id="effect_without_color",
        ),
        pytest.param(
            "light.hue_light_with_color_and_color_temperature_1",
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "candle",
            {"effect": "off", "xy_color": [0.123, 0.456]},
            {
                "on": {"on": True},
                "color": {"xy": {"x": 0.123, "y": 0.456}},
                "effects_v2": {
                    "action": {
                        "effect": "no_effect",
                        "parameters": {"color": {"xy": {"x": 0.123, "y": 0.456}}},
                    }
                },
            },
            id="effect_off_with_xy_color",
        ),
        pytest.param(
            "light.hue_light_with_color_and_color_temperature_1",
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "no_effect",
            {"xy_color": [0.123, 0.456]},
            {"on": {"on": True}, "color": {"xy": {"x": 0.123, "y": 0.456}}},
            id="xy_color_without_effect",
        ),
        pytest.param(
            "light.test_room_hue_light_with_color_temperature_only",
            "3a6710fa-4474-4eba-b533-5e6e72968feb",
            "no_effect",
            {"effect": "sunrise", "color_temp_kelvin": 2500, "transition": 6},
            {
                "on": {"on": True},
                "timed_effects": {"effect": "sunrise", "duration": 6000},
            },
            id="timed_effect_ignores_color_temp",
        ),
    ],
)
async def test_light_turn_on_effect(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    entity_id: str,
    resource_id: str,
    effect_status: str,
    service_data: dict[str, Any],
    expected_json: dict[str, Any],
) -> None:
    """Test the request sent when turning on a light with an effect and/or color."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)
    mock_bridge_v2.api.emit_event(
        "update",
        {"id": resource_id, "type": "light", "effects": {"status": effect_status}},
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, **service_data},
        blocking=True,
    )

    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"] == expected_json


async def test_light_turn_off_service(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test calling the turn off service on a light."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    test_light_id = "light.hue_light_with_color_and_color_temperature_1"

    # verify the light is on before we start
    assert hass.states.get(test_light_id).state == "on"
    brightness_pct = hass.states.get(test_light_id).attributes["brightness"] / 255 * 100

    # now call the HA turn_off service
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": test_light_id},
        blocking=True,
    )

    # PUT request should have been sent to device with correct params
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["method"] == "put"
    assert mock_bridge_v2.mock_requests[0]["json"]["on"]["on"] is False

    # Now generate update event by emitting the json we've sent as incoming event
    event = {
        "id": "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
        "type": "light",
        **mock_bridge_v2.mock_requests[0]["json"],
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # the light should now be off
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "off"

    # test again with sending transition
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": test_light_id, "transition": 0.25},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 2
    assert mock_bridge_v2.mock_requests[1]["json"]["on"]["on"] is False
    assert mock_bridge_v2.mock_requests[1]["json"]["dynamics"]["duration"] == 200

    # test turn_on resets brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 3
    assert mock_bridge_v2.mock_requests[2]["json"]["on"]["on"] is True
    assert (
        round(
            mock_bridge_v2.mock_requests[2]["json"]["dimming"]["brightness"]
            - brightness_pct
        )
        == 0
    )

    # test again with sending long flash
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": test_light_id, "flash": "long"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 4
    assert mock_bridge_v2.mock_requests[3]["json"]["alert"]["action"] == "breathe"

    # test again with sending short flash
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": test_light_id, "flash": "short"},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 5
    assert mock_bridge_v2.mock_requests[4]["json"]["identify"]["action"] == "identify"


@pytest.mark.parametrize(
    ("service_data", "expected_json"),
    [
        pytest.param({}, {}, id="color_only"),
        pytest.param(
            {"brightness": 51, "transition": 0.25},
            {"dimming": {"brightness": 20.0}, "dynamics": {"duration": 200}},
            id="color_brightness_transition",
        ),
    ],
)
async def test_gradient_segment_turn_on_color(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    service_data: dict[str, Any],
    expected_json: dict[str, Any],
) -> None:
    """Test setting the color of one segment sends the full gradient."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": GRADIENT_SEGMENT_ENTITY_IDS[2],
            "xy_color": (0.123, 0.456),
            **service_data,
        },
        blocking=True,
    )

    # a single PUT request should have been sent to the light with all points
    expected_points = list(GRADIENT_POINTS)
    expected_points[2] = (0.123, 0.456)
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["method"] == "put"
    assert (
        mock_bridge_v2.mock_requests[0]["path"]
        == f"clip/v2/resource/light/{GRADIENT_LIGHT_ID}"
    )
    assert mock_bridge_v2.mock_requests[0]["json"] == {
        "on": {"on": True},
        "gradient": gradient_json(expected_points),
        **expected_json,
    }


async def test_gradient_segments_turn_on_coalesced(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test concurrent color writes to several segments result in one request."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    colors = {0: (0.1, 0.2), 1: (0.3, 0.4), 4: (0.5, 0.6)}
    await asyncio.gather(
        *(
            hass.services.async_call(
                "light",
                "turn_on",
                {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[index], "xy_color": xy},
                blocking=True,
            )
            for index, xy in colors.items()
        )
    )

    expected_points = [
        colors.get(index, point) for index, point in enumerate(GRADIENT_POINTS)
    ]
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"] == {
        "on": {"on": True},
        "gradient": gradient_json(expected_points),
    }


@pytest.mark.parametrize(
    ("service", "service_data", "expected_json"),
    [
        pytest.param(
            "turn_on",
            {"brightness": 51},
            {"on": {"on": True}, "dimming": {"brightness": 20.0}},
            id="turn_on_brightness",
        ),
        pytest.param(
            "turn_off",
            {"transition": 0.25},
            {"on": {"on": False}, "dynamics": {"duration": 200}},
            id="turn_off_transition",
        ),
    ],
)
async def test_gradient_segment_passthrough(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    service: str,
    service_data: dict[str, Any],
    expected_json: dict[str, Any],
) -> None:
    """Test on/off and brightness of a segment are sent to the whole light."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await hass.services.async_call(
        "light",
        service,
        {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[1], **service_data},
        blocking=True,
    )

    assert len(mock_bridge_v2.mock_requests) == 1
    assert (
        mock_bridge_v2.mock_requests[0]["path"]
        == f"clip/v2/resource/light/{GRADIENT_LIGHT_ID}"
    )
    assert mock_bridge_v2.mock_requests[0]["json"] == expected_json


async def test_gradient_segment_color_fallback(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test segments use the color of the light while no gradient is active."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    mock_bridge_v2.api.emit_event(
        "update",
        {"id": GRADIENT_LIGHT_ID, "type": "light", "gradient": {"points": []}},
    )
    await hass.async_block_till_done()

    light_color = hass.states.get(GRADIENT_LIGHT_ENTITY_ID).attributes["xy_color"]
    for entity_id in GRADIENT_SEGMENT_ENTITY_IDS:
        assert hass.states.get(entity_id).attributes["xy_color"] == light_color

    # a segment write fills the other points with the color of the light
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[1], "xy_color": (0.123, 0.456)},
        blocking=True,
    )

    expected_points = [light_color] * 5
    expected_points[1] = (0.123, 0.456)
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"] == {
        "on": {"on": True},
        "gradient": gradient_json(expected_points),
    }


async def test_gradient_segments_sequential_writes(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test a write keeps the points of a previous write the bridge has not echoed."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    for index, xy_color in ((0, (0.1, 0.2)), (1, (0.3, 0.4))):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[index], "xy_color": xy_color},
            blocking=True,
        )

    # the second request carries both new colors
    expected_points = list(GRADIENT_POINTS)
    expected_points[0] = (0.1, 0.2)
    expected_points[1] = (0.3, 0.4)
    assert len(mock_bridge_v2.mock_requests) == 2
    assert mock_bridge_v2.mock_requests[1]["json"]["gradient"] == gradient_json(
        expected_points
    )

    # once the bridge reports its points those are the baseline again
    reported_points = [(0.5, 0.5), (0.6, 0.6), (0.7, 0.7), (0.8, 0.8), (0.9, 0.9)]
    mock_bridge_v2.api.emit_event(
        "update",
        {
            "id": GRADIENT_LIGHT_ID,
            "type": "light",
            "gradient": {
                "points": [
                    {"color": {"xy": {"x": x, "y": y}}} for x, y in reported_points
                ]
            },
        },
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[2], "xy_color": (0.123, 0.456)},
        blocking=True,
    )

    expected_points = list(reported_points)
    expected_points[2] = (0.123, 0.456)
    assert len(mock_bridge_v2.mock_requests) == 3
    assert mock_bridge_v2.mock_requests[2]["json"]["gradient"] == gradient_json(
        expected_points
    )


async def test_gradient_segments_write_in_flight(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test a write made while another one is in flight builds on that write."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    request_started = asyncio.Event()
    release_request = asyncio.Event()
    original_request_call = mock_bridge_v2.async_request_call

    async def held_request_call(task: Any, *args: Any, **kwargs: Any) -> None:
        if not request_started.is_set():
            request_started.set()
            await release_request.wait()
        await original_request_call(task, *args, **kwargs)

    with patch.object(
        mock_bridge_v2, "async_request_call", side_effect=held_request_call
    ):
        first = hass.async_create_task(
            hass.services.async_call(
                "light",
                "turn_on",
                {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[0], "xy_color": (0.1, 0.2)},
                blocking=True,
            )
        )
        await request_started.wait()
        second = hass.async_create_task(
            hass.services.async_call(
                "light",
                "turn_on",
                {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[1], "xy_color": (0.3, 0.4)},
                blocking=True,
            )
        )
        # let the second write pass its coalescing window while the first is held
        await asyncio.sleep(GRADIENT_COALESCE_DELAY * 3)
        release_request.set()
        await asyncio.gather(first, second)

    # the second request carries the colors of both writes
    expected_points = list(GRADIENT_POINTS)
    expected_points[0] = (0.1, 0.2)
    expected_points[1] = (0.3, 0.4)
    assert len(mock_bridge_v2.mock_requests) == 2
    assert mock_bridge_v2.mock_requests[1]["json"]["gradient"] == gradient_json(
        expected_points
    )


async def test_gradient_segments_write_failure(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test a failed request reaches all merged callers and leaves no stale state."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    with patch.object(
        mock_bridge_v2, "async_request_call", side_effect=HomeAssistantError
    ):
        results = await asyncio.gather(
            *(
                hass.services.async_call(
                    "light",
                    "turn_on",
                    {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[index], "xy_color": xy},
                    blocking=True,
                )
                for index, xy in ((0, (0.1, 0.2)), (1, (0.3, 0.4)))
            ),
            return_exceptions=True,
        )
    assert len(results) == 2
    for result in results:
        assert isinstance(result, HomeAssistantError)

    # the failed colors are dropped, the next write starts from the light state
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": GRADIENT_SEGMENT_ENTITY_IDS[2], "xy_color": (0.123, 0.456)},
        blocking=True,
    )

    expected_points = list(GRADIENT_POINTS)
    expected_points[2] = (0.123, 0.456)
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"] == {
        "on": {"on": True},
        "gradient": gradient_json(expected_points),
    }


async def test_gradient_segments_turn_off_coalesced(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test turning off several segments at once results in one request."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await asyncio.gather(
        *(
            hass.services.async_call(
                "light", "turn_off", {"entity_id": entity_id}, blocking=True
            )
            for entity_id in GRADIENT_SEGMENT_ENTITY_IDS[:3]
        )
    )

    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"] == {"on": {"on": False}}


async def test_gradient_light_added(hass: HomeAssistant, mock_bridge_v2: Mock) -> None:
    """Test a gradient light added to the bridge gets its segment lights."""
    await mock_bridge_v2.api.load_test_data([FAKE_DEVICE, FAKE_ZIGBEE_CONNECTIVITY])

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    mock_bridge_v2.api.emit_event("add", FAKE_GRADIENT_LIGHT)
    await hass.async_block_till_done()

    segment_entity_ids = [
        f"light.hue_mocked_device_segment_{number}" for number in range(1, 4)
    ]
    test_entity = hass.states.get("light.hue_mocked_device")
    assert test_entity is not None
    assert test_entity.attributes["group_entities"] == segment_entity_ids
    segment_1 = hass.states.get(segment_entity_ids[0])
    assert segment_1 is not None
    assert segment_1.attributes["friendly_name"] == "Hue mocked device Segment 1"
    assert segment_1.state == "on"
    assert segment_1.attributes["brightness"] == 128
    assert segment_1.attributes["xy_color"] == (0.1, 0.2)
    # the light reports fewer points than it is capable of, the rest shows its color
    segment_3 = hass.states.get(segment_entity_ids[2])
    assert segment_3 is not None
    assert segment_3.attributes["xy_color"] == (0.3127, 0.329)


async def test_light_added(hass: HomeAssistant, mock_bridge_v2: Mock) -> None:
    """Test new light added to bridge."""
    await mock_bridge_v2.api.load_test_data([FAKE_DEVICE, FAKE_ZIGBEE_CONNECTIVITY])

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    test_entity_id = "light.hue_mocked_device"

    # verify entity does not exist before we start
    assert hass.states.get(test_entity_id) is None

    # Add new fake entity (and attached device and zigbee_connectivity) by emitting
    # events
    mock_bridge_v2.api.emit_event("add", FAKE_LIGHT)
    await hass.async_block_till_done()

    # the entity should now be available
    test_entity = hass.states.get(test_entity_id)
    assert test_entity is not None
    assert test_entity.state == "off"
    assert test_entity.attributes["friendly_name"] == FAKE_DEVICE["metadata"]["name"]


async def test_light_availability(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test light availability property."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    test_light_id = "light.hue_light_with_color_and_color_temperature_1"

    # verify entity does exist and is available before we start
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"

    # Change availability by modifying the zigbee_connectivity status
    for status in ("connectivity_issue", "disconnected", "connected"):
        mock_bridge_v2.api.emit_event(
            "update",
            {
                "id": "1987ba66-c21d-48d0-98fb-121d939a71f3",
                "status": status,
                "type": "zigbee_connectivity",
            },
        )
        await hass.async_block_till_done()

        # the entity should now be available only when zigbee is connected
        test_light = hass.states.get(test_light_id)
        assert test_light.state == "on" if status == "connected" else "unavailable"


async def test_grouped_lights(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
) -> None:
    """Test if all v2 grouped lights get created with correct features."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    # test if entities for hue groups are created and enabled by default
    for entity_id in ("light.test_zone", "light.test_room_test_room"):
        entity_entry = entity_registry.async_get(entity_id)

        assert entity_entry
        # scene entities should have be assigned to the room/zone device/service
        assert entity_entry.device_id is not None

    # test light created for hue zone
    test_entity = hass.states.get("light.test_zone")
    assert test_entity is not None
    assert test_entity.attributes["friendly_name"] == "Test Zone"
    assert test_entity.state == "on"
    assert test_entity.attributes["brightness"] == 119
    assert test_entity.attributes["color_mode"] == ColorMode.XY
    assert set(test_entity.attributes["supported_color_modes"]) == {
        ColorMode.COLOR_TEMP,
        ColorMode.XY,
    }
    assert test_entity.attributes["max_color_temp_kelvin"] == 6535
    assert test_entity.attributes["min_color_temp_kelvin"] == 2000
    assert test_entity.attributes["is_hue_group"] is True
    assert test_entity.attributes["hue_scenes"] == ["Dynamic Test Scene"]
    assert test_entity.attributes["hue_type"] == "zone"
    assert test_entity.attributes["lights"] == [
        "Hue light with color and color temperature 1",
        "Hue light with color and color temperature 2",
        "Hue light with color and color temperature gradient",
    ]
    assert test_entity.attributes["entity_id"] == [
        "light.hue_light_with_color_and_color_temperature_1",
        "light.hue_light_with_color_and_color_temperature_2",
        "light.hue_light_with_color_and_color_temperature_gradient",
    ]

    # test light created for hue room
    test_entity = hass.states.get("light.test_room_test_room")
    assert test_entity is not None
    assert test_entity.attributes["friendly_name"] == "Test Room"
    assert test_entity.state == "off"
    assert test_entity.attributes["supported_color_modes"] == [ColorMode.COLOR_TEMP]
    assert test_entity.attributes["max_color_temp_kelvin"] == 6535
    assert test_entity.attributes["min_color_temp_kelvin"] == 2202
    assert test_entity.attributes["is_hue_group"] is True
    assert test_entity.attributes["hue_scenes"] == [
        "Regular Test Scene",
        "Smart Test Scene",
    ]
    assert test_entity.attributes["hue_type"] == "room"
    assert test_entity.attributes["lights"] == [
        "Hue light with color temperature only",
        "Hue on/off light",
    ]
    assert test_entity.attributes["entity_id"] == [
        "light.test_room_hue_light_with_color_temperature_only",
        "light.test_room_hue_on_off_light",
    ]

    # Test calling the turn on service on a grouped light
    test_light_id = "light.test_zone"
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": test_light_id,
            "brightness_pct": 100,
            "xy_color": (0.123, 0.123),
            "transition": 0.25,
        },
        blocking=True,
    )

    # PUT request should have been sent to group_light with correct params
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"]["on"]["on"] is True
    assert mock_bridge_v2.mock_requests[0]["json"]["dimming"]["brightness"] == 100
    assert mock_bridge_v2.mock_requests[0]["json"]["color"]["xy"]["x"] == 0.123
    assert mock_bridge_v2.mock_requests[0]["json"]["color"]["xy"]["y"] == 0.123
    assert mock_bridge_v2.mock_requests[0]["json"]["dynamics"]["duration"] == 200

    # Now generate update events by emitting the json we've sent as incoming events
    for light_id in (
        "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
        "b3fe71ef-d0ef-48de-9355-d9e604377df0",
        "8015b17f-8336-415b-966a-b364bd082397",
    ):
        event = {
            "id": light_id,
            "type": "light",
            **mock_bridge_v2.mock_requests[0]["json"],
        }
        mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # The light should now be on and have the properties we've set
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["color_mode"] == ColorMode.XY
    assert test_light.attributes["brightness"] == 255
    assert test_light.attributes["xy_color"] == (0.123, 0.123)

    # While we have a group on, test the color aggregation logic, XY first

    # Turn off one of the bulbs in the group
    # "hue_light_with_color_and_color_temperature_1" corresponds to
    # "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1"
    mock_bridge_v2.mock_requests.clear()
    single_light_id = "light.hue_light_with_color_and_color_temperature_1"
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": single_light_id},
        blocking=True,
    )
    event = {
        "id": "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
        "type": "light",
        "on": {"on": False},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # The group should still show the same XY color since other lights maintain their
    # color
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["xy_color"] == (0.123, 0.123)

    # Turn the light back on with a white XY color (different from the rest of the
    # group)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": single_light_id, "xy_color": [0.3127, 0.3290]},
        blocking=True,
    )
    event = {
        "id": "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
        "type": "light",
        "on": {"on": True},
        "color": {"xy": {"x": 0.3127, "y": 0.3290}},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # Now the group XY color should be the average of all three lights:
    # Light 1: (0.3127, 0.3290) - white
    # Light 2: (0.123, 0.123)
    # Light 3: (0.123, 0.123)
    # Average: ((0.3127 + 0.123 + 0.123) / 3, (0.3290 + 0.123 + 0.123) / 3)
    # Average: (0.1862, 0.1917) rounded to 4 decimal places
    expected_x = round((0.3127 + 0.123 + 0.123) / 3, 4)
    expected_y = round((0.3290 + 0.123 + 0.123) / 3, 4)

    # Check that the group XY color is now the average of all lights
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    group_x, group_y = test_light.attributes["xy_color"]
    assert abs(group_x - expected_x) < 0.001  # Allow small floating point differences
    assert abs(group_y - expected_y) < 0.001

    # Test turning off another light in the group, leaving only two lights on - one
    # white and one original color
    # "hue_light_with_color_and_color_temperature_2" corresponds to
    # "b3fe71ef-d0ef-48de-9355-d9e604377df0"
    second_light_id = "light.hue_light_with_color_and_color_temperature_2"
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": second_light_id},
        blocking=True,
    )

    # Simulate the second light turning off
    event = {
        "id": "b3fe71ef-d0ef-48de-9355-d9e604377df0",
        "type": "light",
        "on": {"on": False},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # Now only two lights are on:
    # Light 1: (0.3127, 0.3290) - white
    # Light 3: (0.123, 0.123) - original color
    # Average of remaining lights: ((0.3127 + 0.123) / 2, (0.3290 + 0.123) / 2)
    expected_x_two_lights = round((0.3127 + 0.123) / 2, 4)
    expected_y_two_lights = round((0.3290 + 0.123) / 2, 4)

    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    # Check that the group color is now the average of only the two remaining lights
    group_x, group_y = test_light.attributes["xy_color"]
    assert abs(group_x - expected_x_two_lights) < 0.001
    assert abs(group_y - expected_y_two_lights) < 0.001

    # Test colour temperature aggregation
    # Set all three lights to colour temperature mode with different mirek values
    for mirek, light_name, light_id in zip(
        [300, 250, 200],
        [
            "light.hue_light_with_color_and_color_temperature_1",
            "light.hue_light_with_color_and_color_temperature_2",
            "light.hue_light_with_color_and_color_temperature_gradient",
        ],
        [
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "b3fe71ef-d0ef-48de-9355-d9e604377df0",
            "8015b17f-8336-415b-966a-b364bd082397",
        ],
        strict=True,
    ):
        await hass.services.async_call(
            "light",
            "turn_on",
            {
                "entity_id": light_name,
                "color_temp_kelvin": color_util.color_temperature_mired_to_kelvin(
                    mirek
                ),
            },
            blocking=True,
        )
        # Emit update event with matching mirek value
        mock_bridge_v2.api.emit_event(
            "update",
            {
                "id": light_id,
                "type": "light",
                "on": {"on": True},
                "color_temperature": {"mirek": mirek, "mirek_valid": True},
            },
        )
    await hass.async_block_till_done()

    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["color_mode"] == ColorMode.COLOR_TEMP

    # Expected average kelvin calculation:
    # 300 mirek ≈ 3333K, 250 mirek ≈ 4000K, 200 mirek ≈ 5000K
    expected_avg_kelvin = round((3333 + 4000 + 5000) / 3)
    assert abs(test_light.attributes["color_temp_kelvin"] - expected_avg_kelvin) <= 5

    # Switch light 3 off and check average kelvin temperature of remaining two lights
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": "light.hue_light_with_color_and_color_temperature_gradient"},
        blocking=True,
    )
    event = {
        "id": "8015b17f-8336-415b-966a-b364bd082397",
        "type": "light",
        "on": {"on": False},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["color_mode"] == ColorMode.COLOR_TEMP

    # Expected average kelvin calculation:
    # 300 mirek ≈ 3333K, 250 mirek ≈ 4000K
    expected_avg_kelvin = round((3333 + 4000) / 2)
    assert abs(test_light.attributes["color_temp_kelvin"] - expected_avg_kelvin) <= 5

    # Turn light 3 back on in XY mode and verify majority still favours COLOR_TEMP
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": "light.hue_light_with_color_and_color_temperature_gradient",
            "xy_color": [0.123, 0.123],
        },
        blocking=True,
    )
    mock_bridge_v2.api.emit_event(
        "update",
        {
            "id": "8015b17f-8336-415b-966a-b364bd082397",
            "type": "light",
            "on": {"on": True},
            "color": {"xy": {"x": 0.123, "y": 0.123}},
            "color_temperature": {
                "mirek": None,
                "mirek_valid": False,
            },
        },
    )
    await hass.async_block_till_done()

    test_light = hass.states.get(test_light_id)
    assert test_light.attributes["color_mode"] == ColorMode.COLOR_TEMP

    # Switch light 2 to XY mode to flip the majority
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": "light.hue_light_with_color_and_color_temperature_2",
            "xy_color": [0.321, 0.321],
        },
        blocking=True,
    )
    mock_bridge_v2.api.emit_event(
        "update",
        {
            "id": "b3fe71ef-d0ef-48de-9355-d9e604377df0",
            "type": "light",
            "on": {"on": True},
            "color": {"xy": {"x": 0.321, "y": 0.321}},
            "color_temperature": {
                "mirek": None,
                "mirek_valid": False,
            },
        },
    )
    await hass.async_block_till_done()

    test_light = hass.states.get(test_light_id)
    assert test_light.attributes["color_mode"] == ColorMode.XY

    # Test brightness aggregation with different brightness levels
    mock_bridge_v2.mock_requests.clear()

    # Set all three lights to different brightness levels
    for brightness, light_name, light_id in zip(
        [90.0, 60.0, 30.0],
        [
            "light.hue_light_with_color_and_color_temperature_1",
            "light.hue_light_with_color_and_color_temperature_2",
            "light.hue_light_with_color_and_color_temperature_gradient",
        ],
        [
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "b3fe71ef-d0ef-48de-9355-d9e604377df0",
            "8015b17f-8336-415b-966a-b364bd082397",
        ],
        strict=True,
    ):
        await hass.services.async_call(
            "light",
            "turn_on",
            {
                "entity_id": light_name,
                "brightness": brightness,
            },
            blocking=True,
        )
        # Emit update event with matching brightness value
        mock_bridge_v2.api.emit_event(
            "update",
            {
                "id": light_id,
                "type": "light",
                "on": {"on": True},
                "dimming": {"brightness": brightness},
            },
        )
    await hass.async_block_till_done()

    # Check that the group brightness is the average of all three lights
    # Expected average: (90 + 60 + 30) / 3 = 60% -> 153 (60% of 255)
    expected_brightness = round(((90 + 60 + 30) / 3 / 100) * 255)

    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["brightness"] == expected_brightness

    # Turn off the dimmest light 3 (30% brightness) while keeping the other two on
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": "light.hue_light_with_color_and_color_temperature_gradient"},
        blocking=True,
    )
    event = {
        "id": "8015b17f-8336-415b-966a-b364bd082397",
        "type": "light",
        "on": {"on": False},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # Check that the group brightness is now the average of the two remaining lights
    # Expected average: (90 + 60) / 2 = 75% -> 191 (75% of 255)
    expected_brightness_two_lights = round(((90 + 60) / 2 / 100) * 255)

    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["brightness"] == expected_brightness_two_lights

    # Turn off light 2 (60% brightness), leaving only the brightest one
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": "light.hue_light_with_color_and_color_temperature_2"},
        blocking=True,
    )
    event = {
        "id": "b3fe71ef-d0ef-48de-9355-d9e604377df0",
        "type": "light",
        "on": {"on": False},
    }
    mock_bridge_v2.api.emit_event("update", event)
    await hass.async_block_till_done()

    # Check that the group brightness is now just the remaining light's brightness
    # Expected brightness: 90% -> 230 (round(90 / 100 * 255))
    expected_brightness_one_light = round((90 / 100) * 255)

    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["brightness"] == expected_brightness_one_light

    # Set all three lights back to 100% brightness for consistency with later tests
    for light_name, light_id in zip(
        [
            "light.hue_light_with_color_and_color_temperature_1",
            "light.hue_light_with_color_and_color_temperature_2",
            "light.hue_light_with_color_and_color_temperature_gradient",
        ],
        [
            "02cba059-9c2c-4d45-97e4-4f79b1bfbaa1",
            "b3fe71ef-d0ef-48de-9355-d9e604377df0",
            "8015b17f-8336-415b-966a-b364bd082397",
        ],
        strict=True,
    ):
        await hass.services.async_call(
            "light",
            "turn_on",
            {
                "entity_id": light_name,
                "brightness": 100.0,
            },
            blocking=True,
        )
        # Emit update event with matching brightness value
        mock_bridge_v2.api.emit_event(
            "update",
            {
                "id": light_id,
                "type": "light",
                "on": {"on": True},
                "dimming": {"brightness": 100.0},
            },
        )
    await hass.async_block_till_done()

    # Verify group is back to 100% brightness
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["brightness"] == 255

    # Test calling the turn off service on a grouped light.
    mock_bridge_v2.mock_requests.clear()
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": test_light_id},
        blocking=True,
    )

    # PUT request should have been sent to ONLY the grouped_light resource with correct
    # params
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["method"] == "put"
    assert mock_bridge_v2.mock_requests[0]["json"]["on"]["on"] is False

    # Now generate update event by emitting the json we've sent as incoming event
    event = {
        "id": "f2416154-9607-43ab-a684-4453108a200e",
        "type": "grouped_light",
        **mock_bridge_v2.mock_requests[0]["json"],
    }
    mock_bridge_v2.api.emit_event("update", event)
    mock_bridge_v2.api.emit_event("update", mock_bridge_v2.mock_requests[0]["json"])
    await hass.async_block_till_done()

    # the light should now be off
    test_light = hass.states.get(test_light_id)
    assert test_light is not None
    assert test_light.state == "off"

    # Test calling the turn off service on a grouped light with transition
    mock_bridge_v2.mock_requests.clear()
    test_light_id = "light.test_zone"
    await hass.services.async_call(
        "light",
        "turn_off",
        {
            "entity_id": test_light_id,
            "transition": 0.25,
        },
        blocking=True,
    )

    # PUT request should have been sent to group_light with correct params
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"]["on"]["on"] is False
    assert mock_bridge_v2.mock_requests[0]["json"]["dynamics"]["duration"] == 200

    # Test turn_on resets brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": test_light_id},
        blocking=True,
    )
    assert len(mock_bridge_v2.mock_requests) == 2
    assert mock_bridge_v2.mock_requests[1]["json"]["on"]["on"] is True
    assert mock_bridge_v2.mock_requests[1]["json"]["dimming"]["brightness"] == 100

    # Test sending short flash effect to a grouped light
    mock_bridge_v2.mock_requests.clear()
    test_light_id = "light.test_zone"
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": test_light_id,
            "flash": "short",
        },
        blocking=True,
    )

    # PUT request should have been sent to ALL group lights with correct params
    assert len(mock_bridge_v2.mock_requests) == 3
    for index in range(3):
        assert (
            mock_bridge_v2.mock_requests[index]["json"]["identify"]["action"]
            == "identify"
        )

    # Test sending long flash effect to a grouped light
    mock_bridge_v2.mock_requests.clear()
    test_light_id = "light.test_zone"
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": test_light_id,
            "flash": "long",
        },
        blocking=True,
    )

    # PUT request should have been sent to grouped_light with correct params
    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"]["alert"]["action"] == "breathe"

    # Test sending flash effect in turn_off call
    mock_bridge_v2.mock_requests.clear()
    test_light_id = "light.test_zone"
    await hass.services.async_call(
        "light",
        "turn_off",
        {
            "entity_id": test_light_id,
            "flash": "short",
        },
        blocking=True,
    )

    # PUT request should have been sent to ALL group lights with correct params
    assert len(mock_bridge_v2.mock_requests) == 3
    for index in range(3):
        assert (
            mock_bridge_v2.mock_requests[index]["json"]["identify"]["action"]
            == "identify"
        )


TARGETS = pytest.mark.parametrize(
    ("entity_id", "path"),
    [
        pytest.param(
            COLOR_LIGHT_ENTITY_ID,
            f"clip/v2/resource/light/{COLOR_LIGHT_ID}",
            id="light",
        ),
        pytest.param(
            ZONE_ENTITY_ID,
            f"clip/v2/resource/grouped_light/{ZONE_GROUPED_LIGHT_ID}",
            id="grouped_light",
        ),
    ],
)


@TARGETS
@pytest.mark.parametrize(
    ("service_data", "signaling"),
    [
        pytest.param(
            {"duration": 1},
            {"signal": "on_off", "duration": 1000},
            id="min_duration",
        ),
        pytest.param(
            {"duration": 65534},
            {"signal": "on_off", "duration": 65534000},
            id="max_duration",
        ),
        pytest.param(
            {"duration": {"minutes": 1, "seconds": 30}},
            {"signal": "on_off", "duration": 90000},
            id="duration_from_selector",
        ),
        pytest.param(
            {"duration": 5, "rgb_color": [255, 0, 0]},
            {
                "signal": "on_off_color",
                "duration": 5000,
                "colors": [{"xy": {"x": 0.701, "y": 0.299}}],
            },
            id="color",
        ),
        pytest.param(
            {
                "duration": 5,
                "rgb_color": [255, 0, 0],
                "second_rgb_color": [0, 0, 255],
            },
            {
                "signal": "alternating",
                "duration": 5000,
                "colors": [
                    {"xy": {"x": 0.701, "y": 0.299}},
                    {"xy": {"x": 0.136, "y": 0.04}},
                ],
            },
            id="two_colors",
        ),
    ],
)
async def test_flash(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_with_signaling: JsonArrayType,
    entity_id: str,
    path: str,
    service_data: dict[str, Any],
    signaling: dict[str, Any],
) -> None:
    """Test flashing a light and a grouped light."""
    await mock_bridge_v2.api.load_test_data(v2_resources_with_signaling)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await hass.services.async_call(
        DOMAIN,
        HueService.FLASH,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )

    assert mock_bridge_v2.mock_requests == [
        {"method": "put", "path": path, "json": {"signaling": signaling}}
    ]


@TARGETS
async def test_stop_flash(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_with_signaling: JsonArrayType,
    entity_id: str,
    path: str,
) -> None:
    """Test stopping the flash of a light and a grouped light."""
    await mock_bridge_v2.api.load_test_data(v2_resources_with_signaling)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await hass.services.async_call(
        DOMAIN, HueService.STOP_FLASH, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )

    assert mock_bridge_v2.mock_requests == [
        {
            "method": "put",
            "path": path,
            "json": {"signaling": {"signal": "no_signal", "duration": 0}},
        }
    ]


async def test_flash_multiple_targets(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_with_signaling: JsonArrayType,
) -> None:
    """Test only the targets which support flashing in a color are flashed."""
    await mock_bridge_v2.api.load_test_data(v2_resources_with_signaling)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await hass.services.async_call(
        DOMAIN,
        HueService.FLASH,
        {
            TargetKey.ENTITY_ID: [
                COLOR_LIGHT_ENTITY_ID,
                NO_SIGNALING_LIGHT_ENTITY_ID,
                WHITE_LIGHT_ENTITY_ID,
                ZONE_ENTITY_ID,
            ],
            "duration": 5,
            "rgb_color": [255, 0, 0],
        },
        blocking=True,
    )

    assert {request["path"] for request in mock_bridge_v2.mock_requests} == {
        f"clip/v2/resource/light/{COLOR_LIGHT_ID}",
        f"clip/v2/resource/grouped_light/{ZONE_GROUPED_LIGHT_ID}",
    }
    assert len(mock_bridge_v2.mock_requests) == 2


async def test_flash_waits_for_all_requests_on_error(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_with_signaling: JsonArrayType,
) -> None:
    """Test an error is only raised after all requests have finished."""
    await mock_bridge_v2.api.load_test_data(v2_resources_with_signaling)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)
    failed_request = hass.loop.create_future()
    failed_request.set_exception(HomeAssistantError("Request failed"))
    pending_request = hass.loop.create_future()

    with patch.object(
        mock_bridge_v2,
        "async_request_call",
        new=Mock(side_effect=[failed_request, pending_request]),
    ) as mock_request_call:
        flash = hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                HueService.FLASH,
                {
                    TargetKey.ENTITY_ID: [COLOR_LIGHT_ENTITY_ID, ZONE_ENTITY_ID],
                    "duration": 5,
                },
                blocking=True,
            )
        )
        done, _ = await asyncio.wait([flash], timeout=0.1)
        assert not done
        assert mock_request_call.call_count == 2

        pending_request.set_result(None)
        with pytest.raises(HomeAssistantError, match="Request failed"):
            await flash


@pytest.mark.parametrize(
    ("service", "service_data", "translation_key", "translation_placeholders"),
    [
        pytest.param(
            HueService.FLASH,
            {TargetKey.ENTITY_ID: NO_SIGNALING_LIGHT_ENTITY_ID, "duration": 5},
            "flash_not_supported",
            {"entities": NO_SIGNALING_LIGHT_ENTITY_ID},
            id="no_signaling_feature",
        ),
        pytest.param(
            HueService.FLASH,
            {
                TargetKey.ENTITY_ID: WHITE_LIGHT_ENTITY_ID,
                "duration": 5,
                "rgb_color": [255, 0, 0],
            },
            "flash_color_not_supported",
            {"entities": WHITE_LIGHT_ENTITY_ID},
            id="color_not_supported",
        ),
        pytest.param(
            HueService.FLASH,
            {
                TargetKey.ENTITY_ID: [
                    WHITE_LIGHT_ENTITY_ID,
                    NO_SIGNALING_LIGHT_ENTITY_ID,
                ],
                "duration": 5,
                "rgb_color": [255, 0, 0],
                "second_rgb_color": [0, 0, 255],
            },
            "flash_two_colors_not_supported",
            {"entities": f"{NO_SIGNALING_LIGHT_ENTITY_ID}, {WHITE_LIGHT_ENTITY_ID}"},
            id="two_colors_not_supported_by_any_target",
        ),
        pytest.param(
            HueService.FLASH,
            {
                TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID,
                "duration": 5,
                "second_rgb_color": [0, 0, 255],
            },
            "second_color_without_color",
            None,
            id="second_color_without_color",
        ),
        pytest.param(
            HueService.STOP_FLASH,
            {TargetKey.ENTITY_ID: NO_SIGNALING_LIGHT_ENTITY_ID},
            "stop_flash_not_supported",
            {"entities": NO_SIGNALING_LIGHT_ENTITY_ID},
            id="stop_not_supported",
        ),
    ],
)
async def test_flash_validation(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_with_signaling: JsonArrayType,
    service: str,
    service_data: dict[str, Any],
    translation_key: str,
    translation_placeholders: dict[str, str] | None,
) -> None:
    """Test nothing is sent if none of the targets support the request."""
    await mock_bridge_v2.api.load_test_data(v2_resources_with_signaling)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(DOMAIN, service, service_data, blocking=True)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == translation_placeholders
    assert len(mock_bridge_v2.mock_requests) == 0


@pytest.mark.parametrize(
    "service_data",
    [
        pytest.param({}, id="missing_duration"),
        pytest.param({"duration": 0}, id="duration_too_short"),
        pytest.param({"duration": 65535}, id="duration_too_long"),
        pytest.param({"duration": 5, "rgb_color": [255, 0]}, id="invalid_color"),
    ],
)
async def test_flash_invalid_schema(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_with_signaling: JsonArrayType,
    service_data: dict[str, Any],
) -> None:
    """Test action data which does not match the schema is rejected."""
    await mock_bridge_v2.api.load_test_data(v2_resources_with_signaling)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    with pytest.raises(probatio.MultipleInvalid):
        await hass.services.async_call(
            DOMAIN,
            HueService.FLASH,
            {TargetKey.ENTITY_ID: COLOR_LIGHT_ENTITY_ID, **service_data},
            blocking=True,
        )

    assert len(mock_bridge_v2.mock_requests) == 0


async def test_grouped_light_attribute_order(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test group attributes follow the order of the bridge without duplicates."""
    test_data = deepcopy(v2_resources_test_data)
    for resource in test_data:
        if resource["type"] in ("room", "zone"):
            resource["children"].reverse()
    zone_scene = next(
        resource
        for resource in test_data
        if resource["type"] == "scene" and resource["group"]["rtype"] == "zone"
    )
    test_data.extend(
        {**zone_scene, "id": f"scene_{index}", "metadata": {"name": name}}
        for index, name in enumerate(("Relax", "Energize", "Dynamic Test Scene"))
    )
    await mock_bridge_v2.api.load_test_data(test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    zone = hass.states.get("light.test_zone")
    assert zone is not None
    assert zone.attributes["lights"] == [
        "Hue light with color and color temperature gradient",
        "Hue light with color and color temperature 2",
        "Hue light with color and color temperature 1",
    ]
    assert zone.attributes["entity_id"] == [
        "light.hue_light_with_color_and_color_temperature_gradient",
        "light.hue_light_with_color_and_color_temperature_2",
        "light.hue_light_with_color_and_color_temperature_1",
    ]
    assert zone.attributes["hue_scenes"] == ["Dynamic Test Scene", "Relax", "Energize"]

    room = hass.states.get("light.test_room_test_room")
    assert room is not None
    assert room.attributes["lights"] == [
        "Hue on/off light",
        "Hue light with color temperature only",
    ]
    assert room.attributes["entity_id"] == [
        "light.test_room_hue_on_off_light",
        "light.test_room_hue_light_with_color_temperature_only",
    ]


async def test_grouped_light_members_sharing_name(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test a name shared by two lights of a group is listed once."""
    test_data = deepcopy(v2_resources_test_data)
    resources = {resource["id"]: resource for resource in test_data}
    zone = next(resource for resource in test_data if resource["type"] == "zone")
    first_light, _, last_light = (resources[x["rid"]] for x in zone["children"])
    for light in (first_light, last_light):
        resources[light["owner"]["rid"]]["metadata"]["name"] = "Ceiling spot"
    await mock_bridge_v2.api.load_test_data(test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    state = hass.states.get("light.test_zone")
    assert state is not None
    assert state.attributes["lights"] == [
        "Ceiling spot",
        "Hue light with color and color temperature 2",
    ]
    assert state.attributes["entity_id"] == [
        "light.ceiling_spot",
        "light.hue_light_with_color_and_color_temperature_2",
        "light.ceiling_spot_2",
    ]


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param("light.hue_light_with_color_and_color_temperature_1", id="light"),
        pytest.param("light.test_zone", id="grouped_light"),
    ],
)
async def test_light_with_zero_mirek(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    entity_id: str,
) -> None:
    """Test lights don't crash when the bridge reports zero mirek values.

    A light may report both a zeroed mirek schema and a zeroed current mirek,
    each of which used to reach a mired -> kelvin conversion unguarded.

    Regression test for https://github.com/home-assistant/core/issues/116258
    and https://github.com/home-assistant/core/issues/181168
    """
    # Patch the fixture data to have zero mirek values before loading
    for resource in v2_resources_test_data:
        if resource.get("type") == "light" and "color_temperature" in resource:
            resource["color_temperature"]["mirek"] = 0
            resource["color_temperature"]["mirek_valid"] = True
            resource["color_temperature"]["mirek_schema"]["mirek_minimum"] = 0
            resource["color_temperature"]["mirek_schema"]["mirek_maximum"] = 0

    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    # Should not raise ZeroDivisionError during setup
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    test_light = hass.states.get(entity_id)
    assert test_light is not None
    # Should fall back to defaults instead of crashing
    assert test_light.attributes["max_color_temp_kelvin"] == 6535
    assert test_light.attributes["min_color_temp_kelvin"] == 2000
    # A zeroed mirek is not a usable color temperature, so it is not reported
    assert test_light.attributes["color_temp_kelvin"] is None


async def test_light_with_null_mirek(
    hass: HomeAssistant, mock_bridge_v2: Mock, v2_resources_test_data: JsonArrayType
) -> None:
    """Test a color temperature only light doesn't crash without a mirek value."""
    for resource in v2_resources_test_data:
        if resource["id"] == "3a6710fa-4474-4eba-b533-5e6e72968feb":
            resource["on"]["on"] = True
            resource["color_temperature"]["mirek"] = None
            resource["color_temperature"]["mirek_valid"] = False
            break

    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)

    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    test_light = hass.states.get(
        "light.test_room_hue_light_with_color_temperature_only"
    )
    assert test_light is not None
    assert test_light.state == "on"
    assert test_light.attributes["color_mode"] == ColorMode.COLOR_TEMP
    # Falls back instead of converting the missing mirek value
    assert test_light.attributes["color_temp_kelvin"] == 5800


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param("light.hue_light_with_color_and_color_temperature_1", id="light"),
        pytest.param("light.test_zone", id="grouped_light"),
    ],
)
async def test_turn_on_with_brightness_clears_restore_brightness(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    entity_id: str,
) -> None:
    """Test brightness kept after a transition turn_off is not applied later."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 0.25},
        blocking=True,
    )
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness_pct": 100},
        blocking=True,
    )
    mock_bridge_v2.mock_requests.clear()

    # A color only call must not bring back the brightness from before turn_off
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "color_temp_kelvin": 2210},
        blocking=True,
    )

    assert len(mock_bridge_v2.mock_requests) == 1
    assert "dimming" not in mock_bridge_v2.mock_requests[0]["json"]


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param("light.hue_light_with_color_and_color_temperature_1", id="light"),
        pytest.param("light.test_zone", id="grouped_light"),
    ],
)
async def test_flash_keeps_restore_brightness(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    entity_id: str,
) -> None:
    """Test a flash, which sends no brightness, keeps the brightness to restore."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)
    brightness_pct = hass.states.get(entity_id).attributes["brightness"] / 255 * 100

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 0.25},
        blocking=True,
    )
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "flash": "short"},
        blocking=True,
    )
    mock_bridge_v2.mock_requests.clear()

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )

    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"]["dimming"][
        "brightness"
    ] == pytest.approx(brightness_pct, abs=0.5)


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param("light.hue_light_with_color_and_color_temperature_1", id="light"),
        pytest.param("light.test_zone", id="grouped_light"),
    ],
)
async def test_restore_brightness_before_off_is_reported(
    hass: HomeAssistant,
    mock_bridge_v2: Mock,
    v2_resources_test_data: JsonArrayType,
    entity_id: str,
) -> None:
    """Test brightness is restored when the bridge has not reported the off state yet."""
    await mock_bridge_v2.api.load_test_data(v2_resources_test_data)
    await setup_platform(hass, mock_bridge_v2, Platform.LIGHT)
    brightness_pct = hass.states.get(entity_id).attributes["brightness"] / 255 * 100

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 0.25},
        blocking=True,
    )
    # The bridge reports the off state with a delay
    assert hass.states.get(entity_id).state == "on"
    mock_bridge_v2.mock_requests.clear()

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id}, blocking=True
    )

    assert len(mock_bridge_v2.mock_requests) == 1
    assert mock_bridge_v2.mock_requests[0]["json"]["dimming"][
        "brightness"
    ] == pytest.approx(brightness_pct, abs=0.5)
