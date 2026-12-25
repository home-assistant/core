"""Test Qbus light entities."""

from collections.abc import Awaitable, Callable
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    snapshot_platform,
)
from pytest_homeassistant.typing import MqttMockHAClient
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    EFFECT_OFF,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.qbus.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

# 186 = 73% (rounded)
_BRIGHTNESS = 186
_BRIGHTNESS_PCT = 73
_EFFECT = "Summer"
_HS_COLOR = (243.0, 92.0)
# 3822 K = 50.2% on the Qbus WWCW temperature scale (2700 K - 6500 K, linear in mired)
_COLOR_TEMP_KELVIN = 3822
_WWCW_TEMPERATURE = 50.2
_WWCW_EFFECT = "Sunset"

_PAYLOAD_DIMMER_STATE_ON = '{"id":"UL15","properties":{"value":60},"type":"state"}'
_PAYLOAD_DIMMER_STATE_BRIGHTNESS = (
    '{"id":"UL15","properties":{"value":' + str(_BRIGHTNESS_PCT) + '},"type":"state"}'
)
_PAYLOAD_DIMMER_STATE_EVENT = '{"id":"UL15","action":"on","type":"event"}'
_PAYLOAD_DIMMER_STATE_OFF = '{"id":"UL15","properties":{"value":0},"type":"state"}'

_PAYLOAD_DIMMER_SET_STATE_ON = '{"id": "UL15", "type": "action", "action": "on"}'
_PAYLOAD_DIMMER_SET_STATE_BRIGHTNESS = (
    '{"id": "UL15", "type": "state", "properties": {"value": '
    + str(_BRIGHTNESS_PCT)
    + "}}"
)
_PAYLOAD_DIMMER_SET_STATE_OFF = '{"id": "UL15", "type": "action", "action": "off"}'

_PAYLOAD_COLOR_STATE_ON = '{"id":"UL100","properties":{"brightness":60},"type":"state"}'
_PAYLOAD_COLOR_STATE_BRIGHTNESS = (
    '{"id": "UL100", "properties":{ "brightness":'
    + str(_BRIGHTNESS_PCT)
    + '},"type":"state"}'
)
_PAYLOAD_COLOR_STATE_COLOR = (
    '{"id": "UL100", "properties":{ "hue":'
    + str(_HS_COLOR[0])
    + ', "saturation":'
    + str(_HS_COLOR[1])
    + '},"type":"state"}'
)
_PAYLOAD_COLOR_STATE_EFFECT = '{"id": "UL100", "properties":{ "presetMovie": 1, "currRegime": "MovieSelect" },"type":"state"}'
_PAYLOAD_COLOR_STATE_EFFECT_OFF = (
    '{"id": "UL100", "properties":{ "currRegime": "ColorWheel" },"type":"state"}'
)
_PAYLOAD_COLOR_STATE_OFF = '{"id":"UL100","properties":{"brightness":0},"type":"state"}'

_PAYLOAD_COLOR_SET_STATE_ON = (
    '{"id": "UL100", "type": "state", "properties": {"on": true}}'
)
_PAYLOAD_COLOR_SET_STATE_BRIGHTNESS = (
    '{"id": "UL100", "type": "state", "properties": {"brightness": '
    + str(_BRIGHTNESS_PCT)
    + "}}"
)
_PAYLOAD_COLOR_SET_STATE_COLOR = (
    '{"id": "UL100", "type": "state", "properties": {"hue": '
    + str(_HS_COLOR[0])
    + ', "saturation": '
    + str(_HS_COLOR[1])
    + "}}"
)
_PAYLOAD_COLOR_SET_STATE_EFFECT = (
    '{"id": "UL100", "type": "state", "properties": {"presetMovie": 1}}'
)
_PAYLOAD_COLOR_SET_STATE_EFFECT_OFF = (
    '{"id": "UL100", "type": "state", "properties": {"currRegime": "ColorWheel"}}'
)
_PAYLOAD_COLOR_SET_STATE_OFF = (
    '{"id": "UL100", "type": "state", "properties": {"on": false}}'
)

_PAYLOAD_WWCW_STATE_ON = '{"id":"UL102","properties":{"brightness":60},"type":"state"}'
_PAYLOAD_WWCW_STATE_BRIGHTNESS = (
    '{"id": "UL102", "properties":{ "brightness":'
    + str(_BRIGHTNESS_PCT)
    + '},"type":"state"}'
)
_PAYLOAD_WWCW_STATE_COLOR_TEMP = (
    '{"id": "UL102", "properties":{ "temperature":'
    + str(_WWCW_TEMPERATURE)
    + '},"type":"state"}'
)
_PAYLOAD_WWCW_STATE_EFFECT = '{"id": "UL102", "properties":{ "presetMovie": 2, "currRegime": "MovieSelect" },"type":"state"}'
_PAYLOAD_WWCW_STATE_EFFECT_OFF = (
    '{"id": "UL102", "properties":{ "currRegime": "ColorWheel" },"type":"state"}'
)
_PAYLOAD_WWCW_STATE_OFF = '{"id":"UL102","properties":{"brightness":0},"type":"state"}'

_PAYLOAD_WWCW_SET_STATE_ON = (
    '{"id": "UL102", "type": "state", "properties": {"on": true}}'
)
_PAYLOAD_WWCW_SET_STATE_BRIGHTNESS = (
    '{"id": "UL102", "type": "state", "properties": {"brightness": '
    + str(_BRIGHTNESS_PCT)
    + "}}"
)
_PAYLOAD_WWCW_SET_STATE_COLOR_TEMP = (
    '{"id": "UL102", "type": "state", "properties": {"temperature": '
    + str(_WWCW_TEMPERATURE)
    + "}}"
)
_PAYLOAD_WWCW_SET_STATE_EFFECT = (
    '{"id": "UL102", "type": "state", "properties": {"presetMovie": 2}}'
)
_PAYLOAD_WWCW_SET_STATE_EFFECT_OFF = (
    '{"id": "UL102", "type": "state", "properties": {"currRegime": "ColorWheel"}}'
)
_PAYLOAD_WWCW_SET_STATE_OFF = (
    '{"id": "UL102", "type": "state", "properties": {"on": false}}'
)

_TOPIC_DIMMER_STATE = "cloudapp/QBUSMQTTGW/UL1/UL15/state"
_TOPIC_DIMMER_SET_STATE = "cloudapp/QBUSMQTTGW/UL1/UL15/setState"

_TOPIC_COLOR_STATE = "cloudapp/QBUSMQTTGW/UL1/UL100/state"
_TOPIC_COLOR_SET_STATE = "cloudapp/QBUSMQTTGW/UL1/UL100/setState"

_TOPIC_WWCW_STATE = "cloudapp/QBUSMQTTGW/UL1/UL102/state"
_TOPIC_WWCW_SET_STATE = "cloudapp/QBUSMQTTGW/UL1/UL102/setState"

_TOPIC_GET_STATE = "cloudapp/QBUSMQTTGW/getState"

_DIMMER_ENTITY_ID = "light.media_room_media_room"
_COLOR_ENTITY_ID = "light.media_room_tv"
_WWCW_ENTITY_ID = "light.living_spots"

_CONTROLLER_MAC = "001122334455"


async def test_light(
    hass: HomeAssistant,
    setup_integration_deferred: Callable[[], Awaitable],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test light."""

    with patch("homeassistant.components.qbus.PLATFORMS", [Platform.LIGHT]):
        await setup_integration_deferred()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("setup_integration")
async def test_light_via_device_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the light's device links to the controller device via via_device_id."""
    entity_entry = entity_registry.async_get(_DIMMER_ENTITY_ID)
    assert entity_entry
    assert entity_entry.device_id

    device = device_registry.async_get(entity_entry.device_id)
    assert device

    controller_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dr.format_mac(_CONTROLLER_MAC)), mock_config_entry.entry_id
    )
    assert controller_device

    assert device.via_device_id == controller_device.id


async def test_dimmer(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    setup_integration: None,
) -> None:
    """Test turning on and off."""

    # Switch ON
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: _DIMMER_ENTITY_ID},
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_DIMMER_SET_STATE, _PAYLOAD_DIMMER_SET_STATE_ON)
    await _async_simulate_qbus_response(
        hass, _TOPIC_DIMMER_STATE, _PAYLOAD_DIMMER_STATE_ON
    )

    assert hass.states.get(_DIMMER_ENTITY_ID).state == STATE_ON

    # Set brightness
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _DIMMER_ENTITY_ID,
            LightServiceArgument.BRIGHTNESS: _BRIGHTNESS,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_DIMMER_SET_STATE, _PAYLOAD_DIMMER_SET_STATE_BRIGHTNESS
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_DIMMER_STATE, _PAYLOAD_DIMMER_STATE_BRIGHTNESS
    )

    entity = hass.states.get(_DIMMER_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS) == _BRIGHTNESS

    # Switch OFF
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: _DIMMER_ENTITY_ID},
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_DIMMER_SET_STATE, _PAYLOAD_DIMMER_SET_STATE_OFF)
    await _async_simulate_qbus_response(
        hass, _TOPIC_DIMMER_STATE, _PAYLOAD_DIMMER_STATE_OFF
    )

    assert hass.states.get(_DIMMER_ENTITY_ID).state == STATE_OFF


async def test_dimmer_ignore_missing_percentage(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    setup_integration: None,
) -> None:
    """Test ignoring events without percentage."""

    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: _DIMMER_ENTITY_ID},
        blocking=True,
    )

    await _async_simulate_qbus_response(
        hass, _TOPIC_DIMMER_STATE, _PAYLOAD_DIMMER_STATE_ON
    )

    entity = hass.states.get(_DIMMER_ENTITY_ID)
    brightness = entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
    assert entity.state == STATE_ON
    assert brightness > 0

    await _async_simulate_qbus_response(
        hass, _TOPIC_DIMMER_STATE, _PAYLOAD_DIMMER_STATE_EVENT
    )

    entity = hass.states.get(_DIMMER_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS) == brightness


async def test_color(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    setup_integration: None,
) -> None:
    """Test turning on and off."""

    # Switch ON
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: _COLOR_ENTITY_ID},
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_COLOR_SET_STATE, _PAYLOAD_COLOR_SET_STATE_ON)
    await _async_simulate_qbus_response(
        hass, _TOPIC_COLOR_STATE, _PAYLOAD_COLOR_STATE_ON
    )

    assert hass.states.get(_COLOR_ENTITY_ID).state == STATE_ON

    # Set brightness
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _COLOR_ENTITY_ID,
            LightServiceArgument.BRIGHTNESS: _BRIGHTNESS,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_COLOR_SET_STATE, _PAYLOAD_COLOR_SET_STATE_BRIGHTNESS
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_COLOR_STATE, _PAYLOAD_COLOR_STATE_BRIGHTNESS
    )

    entity = hass.states.get(_COLOR_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS) == _BRIGHTNESS

    # Set effect
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _COLOR_ENTITY_ID,
            LightServiceArgument.EFFECT: _EFFECT,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_COLOR_SET_STATE, _PAYLOAD_COLOR_SET_STATE_EFFECT
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_COLOR_STATE, _PAYLOAD_COLOR_STATE_EFFECT
    )

    entity = hass.states.get(_COLOR_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightEntityStateAttribute.EFFECT) == _EFFECT

    # Stop effect
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _COLOR_ENTITY_ID,
            LightServiceArgument.EFFECT: EFFECT_OFF,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_COLOR_SET_STATE, _PAYLOAD_COLOR_SET_STATE_EFFECT_OFF
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_COLOR_STATE, _PAYLOAD_COLOR_STATE_EFFECT_OFF
    )

    entity = hass.states.get(_COLOR_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightEntityStateAttribute.EFFECT) == EFFECT_OFF

    # Set color
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _COLOR_ENTITY_ID,
            LightServiceArgument.HS_COLOR: _HS_COLOR,
        },
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_COLOR_SET_STATE, _PAYLOAD_COLOR_SET_STATE_COLOR)
    await _async_simulate_qbus_response(
        hass, _TOPIC_COLOR_STATE, _PAYLOAD_COLOR_STATE_COLOR
    )

    entity = hass.states.get(_COLOR_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightEntityStateAttribute.HS_COLOR) == _HS_COLOR

    # Switch OFF
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: _COLOR_ENTITY_ID},
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_COLOR_SET_STATE, _PAYLOAD_COLOR_SET_STATE_OFF)
    await _async_simulate_qbus_response(
        hass, _TOPIC_COLOR_STATE, _PAYLOAD_COLOR_STATE_OFF
    )

    assert hass.states.get(_COLOR_ENTITY_ID).state == STATE_OFF


async def test_wwcw(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    setup_integration: None,
) -> None:
    """Test turning on and off."""

    # Switch ON
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: _WWCW_ENTITY_ID},
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_WWCW_SET_STATE, _PAYLOAD_WWCW_SET_STATE_ON)
    await _async_simulate_qbus_response(hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_ON)

    assert hass.states.get(_WWCW_ENTITY_ID).state == STATE_ON

    # Set brightness
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _WWCW_ENTITY_ID,
            LightServiceArgument.BRIGHTNESS: _BRIGHTNESS,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_WWCW_SET_STATE, _PAYLOAD_WWCW_SET_STATE_BRIGHTNESS
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_BRIGHTNESS
    )

    entity = hass.states.get(_WWCW_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightServiceArgument.BRIGHTNESS) == _BRIGHTNESS

    # Set effect
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _WWCW_ENTITY_ID,
            LightServiceArgument.EFFECT: _WWCW_EFFECT,
        },
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_WWCW_SET_STATE, _PAYLOAD_WWCW_SET_STATE_EFFECT)
    await _async_simulate_qbus_response(
        hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_EFFECT
    )

    entity = hass.states.get(_WWCW_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightServiceArgument.EFFECT) == _WWCW_EFFECT

    # Stop effect
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _WWCW_ENTITY_ID,
            LightServiceArgument.EFFECT: EFFECT_OFF,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_WWCW_SET_STATE, _PAYLOAD_WWCW_SET_STATE_EFFECT_OFF
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_EFFECT_OFF
    )

    entity = hass.states.get(_WWCW_ENTITY_ID)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightServiceArgument.EFFECT) == EFFECT_OFF

    # Set color temperature
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _WWCW_ENTITY_ID,
            LightServiceArgument.COLOR_TEMP_KELVIN: _COLOR_TEMP_KELVIN,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock, _TOPIC_WWCW_SET_STATE, _PAYLOAD_WWCW_SET_STATE_COLOR_TEMP
    )
    await _async_simulate_qbus_response(
        hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_COLOR_TEMP
    )

    entity = hass.states.get(_WWCW_ENTITY_ID)
    assert entity.state == STATE_ON
    assert (
        entity.attributes.get(LightServiceArgument.COLOR_TEMP_KELVIN)
        == _COLOR_TEMP_KELVIN
    )

    # Switch OFF
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: _WWCW_ENTITY_ID},
        blocking=True,
    )

    _assert_set_state(mqtt_mock, _TOPIC_WWCW_SET_STATE, _PAYLOAD_WWCW_SET_STATE_OFF)
    await _async_simulate_qbus_response(
        hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_OFF
    )

    assert hass.states.get(_WWCW_ENTITY_ID).state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "output_id", "topic", "payload_on"),
    [
        pytest.param(
            _COLOR_ENTITY_ID,
            "UL100",
            _TOPIC_COLOR_STATE,
            _PAYLOAD_COLOR_STATE_ON,
            id="multicolor",
        ),
        pytest.param(
            _WWCW_ENTITY_ID,
            "UL102",
            _TOPIC_WWCW_STATE,
            _PAYLOAD_WWCW_STATE_ON,
            id="wwcw",
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_color_light_event_requests_full_state(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    entity_id: str,
    output_id: str,
    topic: str,
    payload_on: str,
) -> None:
    """Test an event requests the full state instead of updating the entity."""
    await _async_simulate_qbus_response(hass, topic, payload_on)

    entity = hass.states.get(entity_id)
    brightness = entity.attributes.get(LightServiceArgument.BRIGHTNESS)
    assert entity.state == STATE_ON

    mqtt_mock.reset_mock()
    await _async_simulate_qbus_response(
        hass,
        topic,
        '{"id": "'
        + output_id
        + '", "properties": {"brightness": 10}, "type": "event"}',
    )

    _assert_set_state(mqtt_mock, _TOPIC_GET_STATE, '["' + output_id + '"]')

    entity = hass.states.get(entity_id)
    assert entity.state == STATE_ON
    assert entity.attributes.get(LightServiceArgument.BRIGHTNESS) == brightness


@pytest.mark.parametrize(
    ("color_temp_kelvin", "temperature"),
    [
        pytest.param(2000, 0.0, id="below_min"),
        pytest.param(10000, 100.0, id="above_max"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_wwcw_color_temp_out_of_range(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    color_temp_kelvin: int,
    temperature: float,
) -> None:
    """Test out-of-range color temperatures are clamped to the supported range."""
    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _WWCW_ENTITY_ID,
            LightServiceArgument.COLOR_TEMP_KELVIN: color_temp_kelvin,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock,
        _TOPIC_WWCW_SET_STATE,
        '{"id": "UL102", "type": "state", "properties": {"temperature": '
        + str(temperature)
        + "}}",
    )


@pytest.mark.parametrize(
    ("temperature", "color_temp_kelvin"),
    [
        pytest.param(0.0, 2700, id="warm_end"),
        pytest.param(33.3, 3353, id="third"),
        pytest.param(50.2, 3822, id="middle"),
        pytest.param(95.0, 6073, id="near_cold_end"),
        pytest.param(100.0, 6500, id="cold_end"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_wwcw_color_temp_round_trip(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    temperature: float,
    color_temp_kelvin: int,
) -> None:
    """Test restoring the reported color temperature keeps the saved mix."""
    await _async_simulate_qbus_response(hass, _TOPIC_WWCW_STATE, _PAYLOAD_WWCW_STATE_ON)
    await _async_simulate_qbus_response(
        hass,
        _TOPIC_WWCW_STATE,
        '{"id": "UL102", "properties": {"temperature": ' + str(temperature) + "}}",
    )

    entity = hass.states.get(_WWCW_ENTITY_ID)
    reported_kelvin = entity.attributes.get(LightServiceArgument.COLOR_TEMP_KELVIN)
    assert reported_kelvin == color_temp_kelvin

    mqtt_mock.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: _WWCW_ENTITY_ID,
            LightServiceArgument.COLOR_TEMP_KELVIN: reported_kelvin,
        },
        blocking=True,
    )

    _assert_set_state(
        mqtt_mock,
        _TOPIC_WWCW_SET_STATE,
        '{"id": "UL102", "type": "state", "properties": {"temperature": '
        + str(temperature)
        + "}}",
    )


def _assert_set_state(mqtt_mock: MqttMockHAClient, topic: str, payload: str) -> None:
    mqtt_mock.async_publish.assert_called_once_with(
        topic,
        payload,
        0,
        False,
        message_expiry_interval=None,
    )


async def _async_simulate_qbus_response(
    hass: HomeAssistant, topic: str, payload: str
) -> None:
    async_fire_mqtt_message(hass, topic, payload)
    await hass.async_block_till_done()
