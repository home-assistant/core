"""Tradfri lights platform tests."""

import json
from typing import Any

import pytest
from pytest_homeassistant.common import load_fixture
from pytradfri.const import (
    ATTR_DEVICE_STATE,
    ATTR_ID,
    ATTR_LIGHT_CONTROL,
    ATTR_REACHABLE_STATE,
)
from pytradfri.device import Device

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.tradfri.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant

from .common import CommandStore, setup_integration


@pytest.fixture(scope="module")
def bulb_w() -> str:
    """Return a bulb W response."""
    return load_fixture("bulb_w.json", DOMAIN)


@pytest.fixture(scope="module")
def bulb_ws() -> str:
    """Return a bulb WS response."""
    return load_fixture("bulb_ws.json", DOMAIN)


@pytest.fixture(scope="module")
def bulb_ws_without_values(bulb_ws: str) -> str:
    """Return a bulb WS response whose control reports no values."""
    response = json.loads(bulb_ws)
    response[ATTR_LIGHT_CONTROL] = [{ATTR_ID: 0}]
    return json.dumps(response)


@pytest.fixture(scope="module")
def bulb_ws_philips(bulb_ws: str) -> str:
    """Return a white spectrum response supporting combined commands."""
    response = json.loads(bulb_ws)
    response["3"]["0"] = "Philips"
    return json.dumps(response)


@pytest.fixture(scope="module")
def bulb_cws() -> str:
    """Return a bulb CWS response."""
    return load_fixture("bulb_cws.json", DOMAIN)


@pytest.fixture(scope="module")
def bulb_cws_color_temp() -> str:
    """Return a color bulb that also reports a color temperature."""
    return load_fixture("bulb_cws_color_temp.json", DOMAIN)


@pytest.mark.parametrize(
    ("device", "entity_id", "state_attributes"),
    [
        (
            "bulb_w",
            "light.test_w",
            {
                LightEntityStateAttribute.BRIGHTNESS: 250,
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                    ColorMode.BRIGHTNESS
                ],
                LightEntityStateAttribute.COLOR_MODE: ColorMode.BRIGHTNESS,
            },
        ),
        (
            "bulb_ws",
            "light.test_ws",
            {
                LightEntityStateAttribute.BRIGHTNESS: 250,
                LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2500,
                LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 4000,
                LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2202,
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                    ColorMode.COLOR_TEMP
                ],
                LightEntityStateAttribute.COLOR_MODE: ColorMode.COLOR_TEMP,
            },
        ),
        (
            "bulb_cws",
            "light.test_cws",
            {
                LightEntityStateAttribute.BRIGHTNESS: 250,
                LightEntityStateAttribute.HS_COLOR: (29.812, 65.252),
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.HS],
                LightEntityStateAttribute.COLOR_MODE: ColorMode.HS,
            },
        ),
        (
            "bulb_cws_color_temp",
            "light.test_cws_color_temp",
            {
                LightEntityStateAttribute.BRIGHTNESS: 250,
                LightEntityStateAttribute.HS_COLOR: (29.812, 65.252),
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                    ColorMode.COLOR_TEMP,
                    ColorMode.HS,
                ],
                LightEntityStateAttribute.COLOR_MODE: ColorMode.HS,
            },
        ),
    ],
    indirect=["device"],
)
async def test_light_state(
    hass: HomeAssistant,
    device: Device,
    entity_id: str,
    state_attributes: dict[str, Any],
) -> None:
    """Test light state."""
    await setup_integration(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    for key, value in state_attributes.items():
        assert state.attributes[key] == value


@pytest.mark.parametrize("device", ["bulb_w"], indirect=True)
async def test_light_available(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
) -> None:
    """Test light available property."""
    entity_id = "light.test_w"
    await setup_integration(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON

    await command_store.trigger_observe_callback(
        hass, device, {ATTR_REACHABLE_STATE: 0}
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "transition",
    [{}, {"transition": 0}, {"transition": 1}],
    ids=["transition_none", "transition_0", "transition_1"],
)
@pytest.mark.parametrize(
    ("device", "entity_id", "service_data", "state_attributes"),
    [
        # turn_on
        (
            "bulb_w",
            "light.test_w",
            {},
            {},
        ),
        # brightness > 0
        (
            "bulb_w",
            "light.test_w",
            {"brightness": 100},
            {"brightness": 100},
        ),
        # brightness == 1
        (
            "bulb_w",
            "light.test_w",
            {"brightness": 1},
            {"brightness": 1},
        ),
        # brightness > 254
        (
            "bulb_w",
            "light.test_w",
            {"brightness": 1000},
            {"brightness": 254},
        ),
        # color_temp
        (
            "bulb_ws",
            "light.test_ws",
            {"color_temp_kelvin": 4000},
            {"color_temp_kelvin": 4000},
        ),
        # color_temp_kelvin > 4000
        (
            "bulb_ws",
            "light.test_ws",
            {"color_temp_kelvin": 1000000},
            {"color_temp_kelvin": 4000},
        ),
        # color_temp_kelvin < 2202
        (
            "bulb_ws",
            "light.test_ws",
            {"color_temp_kelvin": 1000},
            {"color_temp_kelvin": 2202},
        ),
        # hs_color
        (
            "bulb_cws",
            "light.test_cws",
            {"hs_color": [300, 100]},
            {"hs_color": [300, 100]},
        ),
        # hs_color on a color bulb that also reports a color temperature
        (
            "bulb_cws_color_temp",
            "light.test_cws_color_temp",
            {"hs_color": [300, 100]},
            {"hs_color": [300, 100]},
        ),
        # ct + brightness
        (
            "bulb_ws",
            "light.test_ws",
            {"color_temp_kelvin": 4000, "brightness": 200},
            {"color_temp_kelvin": 4000, "brightness": 200},
        ),
        # ct + brightness (no temp support)
        (
            "bulb_cws",
            "light.test_cws",
            {"color_temp_kelvin": 4000, "brightness": 200},
            {"hs_color": [26.807, 34.869], "brightness": 200},
        ),
        # ct + brightness (no temp or color support)
        (
            "bulb_w",
            "light.test_w",
            {"color_temp_kelvin": 4000, "brightness": 200},
            {"brightness": 200},
        ),
        # hs + brightness
        (
            "bulb_cws",
            "light.test_cws",
            {"hs_color": [300, 100], "brightness": 200},
            {"hs_color": [300, 100], "brightness": 200},
        ),
    ],
    indirect=["device"],
    ids=[
        "turn_on",
        "brightness > 0",
        "brightness == 1",
        "brightness > 254",
        "color_temp_kelvin",
        "color_temp_kelvin > 4000",
        "color_temp_kelvin < 2202",
        "hs_color",
        "hs_color (color bulb with color temp)",
        "ct + brightness",
        "ct + brightness (no temp support)",
        "ct + brightness (no temp or color support)",
        "hs + brightness",
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
    entity_id: str,
    service_data: dict[str, Any],
    transition: dict[str, int],
    state_attributes: dict[str, Any],
) -> None:
    """Test turning on a light."""
    await setup_integration(hass)

    await command_store.trigger_observe_callback(
        hass, device, {ATTR_LIGHT_CONTROL: [{ATTR_DEVICE_STATE: 0}]}
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": entity_id, **service_data, **transition},
        blocking=True,
    )
    await hass.async_block_till_done()

    await command_store.trigger_observe_callback(
        hass, device, {ATTR_LIGHT_CONTROL: [{ATTR_DEVICE_STATE: 1}]}
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    for key, value in state_attributes.items():
        # Allow some rounding error in color conversions.
        assert state.attributes[key] == pytest.approx(value, abs=0.01)


@pytest.mark.parametrize(
    "transition",
    [{}, {"transition": 0}, {"transition": 1}],
    ids=["transition_none", "transition_0", "transition_1"],
)
@pytest.mark.parametrize(
    ("device", "entity_id"),
    [
        ("bulb_w", "light.test_w"),
        ("bulb_ws", "light.test_ws"),
        ("bulb_cws", "light.test_cws"),
    ],
    indirect=["device"],
)
async def test_turn_off(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
    entity_id: str,
    transition: dict[str, int],
) -> None:
    """Test turning off a light."""
    await setup_integration(hass)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {"entity_id": entity_id, **transition},
        blocking=True,
    )
    await hass.async_block_till_done()

    await command_store.trigger_observe_callback(
        hass, device, {ATTR_LIGHT_CONTROL: [{ATTR_DEVICE_STATE: 0}]}
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("transition", "transition_payload"),
    [
        pytest.param({}, {}, id="no_transition"),
        pytest.param(
            {LightServiceArgument.TRANSITION: 0}, {"5712": 0}, id="transition_0"
        ),
        pytest.param(
            {LightServiceArgument.TRANSITION: 0.5}, {"5712": 5}, id="transition_0.5"
        ),
        pytest.param(
            {LightServiceArgument.TRANSITION: 1}, {"5712": 10}, id="transition_1"
        ),
        pytest.param(
            {LightServiceArgument.TRANSITION: 1.5}, {"5712": 15}, id="transition_1.5"
        ),
    ],
)
@pytest.mark.parametrize(
    ("device", "entity_id", "service_data", "preceding_payloads", "light_payload"),
    [
        pytest.param(
            "bulb_ws",
            "light.test_ws",
            {LightServiceArgument.COLOR_TEMP_KELVIN: 4000},
            [{"3311": [{"5711": 250}]}],
            {"5851": 200},
            id="ikea_white_spectrum",
        ),
        pytest.param(
            "bulb_ws_philips",
            "light.test_ws",
            {LightServiceArgument.COLOR_TEMP_KELVIN: 4000},
            [],
            {"5851": 200, "5711": 250},
            id="philips_white_spectrum",
        ),
        pytest.param(
            "bulb_cws",
            "light.test_cws",
            {LightServiceArgument.HS_COLOR: [0, 100]},
            [],
            {"5851": 200, "5707": 0, "5708": 65279},
            id="ikea_color",
        ),
    ],
    indirect=["device"],
)
async def test_turn_on_commands(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
    entity_id: str,
    service_data: dict[str, int | list[int]],
    transition: dict[str, float],
    transition_payload: dict[str, int],
    preceding_payloads: list[dict[str, list[dict[str, int]]]],
    light_payload: dict[str, int],
) -> None:
    """Test transition values, command combination and ordering sent to the gateway."""
    await setup_integration(hass)
    command_store.sent_commands.clear()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            "entity_id": entity_id,
            LightServiceArgument.BRIGHTNESS: 200,
            **service_data,
            **transition,
        },
        blocking=True,
    )

    expected_payloads = [
        *preceding_payloads,
        {"3311": [{**light_payload, **transition_payload}]},
    ]
    assert [
        (command.method, command.path, command.data)
        for command in command_store.sent_commands
    ] == [("put", device.path, payload) for payload in expected_payloads]


@pytest.mark.parametrize("device", ["bulb_w"], indirect=True)
@pytest.mark.parametrize(
    ("transition", "light_payload"),
    [
        pytest.param({}, {"5850": 0}, id="no_transition"),
        pytest.param(
            {LightServiceArgument.TRANSITION: 0},
            {"5851": 0, "5712": 0},
            id="transition_0",
        ),
        pytest.param(
            {LightServiceArgument.TRANSITION: 0.5},
            {"5851": 0, "5712": 5},
            id="transition_0.5",
        ),
        pytest.param(
            {LightServiceArgument.TRANSITION: 1},
            {"5851": 0, "5712": 10},
            id="transition_1",
        ),
        pytest.param(
            {LightServiceArgument.TRANSITION: 1.5},
            {"5851": 0, "5712": 15},
            id="transition_1.5",
        ),
    ],
)
async def test_turn_off_commands(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
    transition: dict[str, float],
    light_payload: dict[str, int],
) -> None:
    """Test transition values sent to the gateway when turning off."""
    await setup_integration(hass)
    command_store.sent_commands.clear()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {"entity_id": "light.test_w", **transition},
        blocking=True,
    )

    assert [
        (command.method, command.path, command.data)
        for command in command_store.sent_commands
    ] == [("put", device.path, {"3311": [light_payload]})]


@pytest.mark.parametrize("device", ["bulb_ws_without_values"], indirect=True)
async def test_light_without_values(
    hass: HomeAssistant,
    command_store: CommandStore,
    device: Device,
    bulb_ws: str,
) -> None:
    """Test a light whose control reports no values and later recovers."""
    entity_id = "light.test_ws"
    await setup_integration(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.ONOFF
    ]

    await command_store.trigger_observe_callback(
        hass,
        device,
        {ATTR_LIGHT_CONTROL: json.loads(bulb_ws)[ATTR_LIGHT_CONTROL]},
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP
    ]
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 250
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 2500
