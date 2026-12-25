"""Test Qbus cover entities."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import async_fire_mqtt_message
from qbusmqttapi.state.shutter import QbusMqttShutterState

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityCapabilityAttribute,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

_PAYLOAD_UDS_STATE_CLOSED = '{"id":"UL30","properties":{"state":"down"},"type":"state"}'
_PAYLOAD_UDS_STATE_OPENED = '{"id":"UL30","properties":{"state":"up"},"type":"state"}'
_PAYLOAD_UDS_STATE_STOPPED = (
    '{"id":"UL30","properties":{"state":"stop"},"type":"state"}'
)

_PAYLOAD_POS_STATE_CLOSED = (
    '{"id":"UL32","properties":{"shutterPosition":0},"type":"event"}'
)
_PAYLOAD_POS_STATE_OPENED = (
    '{"id":"UL32","properties":{"shutterPosition":100},"type":"event"}'
)
_PAYLOAD_POS_STATE_POSITION = (
    '{"id":"UL32","properties":{"shutterPosition":50},"type":"event"}'
)

_PAYLOAD_SLAT_STATE_CLOSED = (
    '{"id":"UL31","properties":{"slatPosition":100},"type":"event"}'
)
_PAYLOAD_SLAT_STATE_FULLY_CLOSED = (
    '{"id":"UL31","properties":{"slatPosition":0,"shutterPosition":0},"type":"event"}'
)
_PAYLOAD_SLAT_STATE_OPENED = (
    '{"id":"UL31","properties":{"slatPosition":50},"type":"event"}'
)
_PAYLOAD_SLAT_STATE_POSITION = (
    '{"id":"UL31","properties":{"slatPosition":75},"type":"event"}'
)

_TOPIC_UDS_STATE = "cloudapp/QBUSMQTTGW/UL1/UL30/state"
_TOPIC_POS_STATE = "cloudapp/QBUSMQTTGW/UL1/UL32/state"
_TOPIC_SLAT_STATE = "cloudapp/QBUSMQTTGW/UL1/UL31/state"

_ENTITY_ID_UDS = "cover.guest_bedroom_curtains"
_ENTITY_ID_POS = "cover.kitchen_blinds"
_ENTITY_ID_SLAT = "cover.living_slats"


async def test_cover_up_down_stop(
    hass: HomeAssistant, setup_integration: None, mock_publish_state: AsyncMock
) -> None:
    """Test cover up, down and stop."""

    attributes = hass.states.get(_ENTITY_ID_UDS).attributes
    assert attributes.get("supported_features") == (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )

    # Cover open
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: _ENTITY_ID_UDS},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_state() == "up"

    # Simulate response
    async_fire_mqtt_message(hass, _TOPIC_UDS_STATE, _PAYLOAD_UDS_STATE_OPENED)
    await hass.async_block_till_done()

    assert hass.states.get(_ENTITY_ID_UDS).state == CoverState.OPEN

    # Cover close
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: _ENTITY_ID_UDS},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_state() == "down"

    # Simulate response
    async_fire_mqtt_message(hass, _TOPIC_UDS_STATE, _PAYLOAD_UDS_STATE_CLOSED)
    await hass.async_block_till_done()

    assert hass.states.get(_ENTITY_ID_UDS).state == CoverState.OPEN

    # Cover stop
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: _ENTITY_ID_UDS},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_state() == "stop"

    # Simulate response
    async_fire_mqtt_message(hass, _TOPIC_UDS_STATE, _PAYLOAD_UDS_STATE_STOPPED)
    await hass.async_block_till_done()

    assert hass.states.get(_ENTITY_ID_UDS).state == CoverState.CLOSED


async def test_cover_position(
    hass: HomeAssistant, setup_integration: None, mock_publish_state: AsyncMock
) -> None:
    """Test cover positions."""

    attributes = hass.states.get(_ENTITY_ID_POS).attributes
    assert attributes.get("supported_features") == (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.SET_POSITION
    )

    # Cover open
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: _ENTITY_ID_POS},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_position() == 100

    async_fire_mqtt_message(hass, _TOPIC_POS_STATE, _PAYLOAD_POS_STATE_OPENED)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_POS)
    assert entity_state.state == CoverState.OPEN
    assert entity_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    # Cover position
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: _ENTITY_ID_POS, CoverServiceArgument.POSITION: 50},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_position() == 50

    async_fire_mqtt_message(hass, _TOPIC_POS_STATE, _PAYLOAD_POS_STATE_POSITION)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_POS)
    assert entity_state.state == CoverState.OPEN
    assert entity_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    # Cover close
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: _ENTITY_ID_POS},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_position() == 0

    async_fire_mqtt_message(hass, _TOPIC_POS_STATE, _PAYLOAD_POS_STATE_CLOSED)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_POS)
    assert entity_state.state == CoverState.CLOSED
    assert entity_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0


async def test_cover_slats(
    hass: HomeAssistant, setup_integration: None, mock_publish_state: AsyncMock
) -> None:
    """Test cover slats."""

    attributes = hass.states.get(_ENTITY_ID_SLAT).attributes
    assert attributes.get("supported_features") == (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.CLOSE_TILT
        | CoverEntityFeature.SET_TILT_POSITION
    )
    assert attributes[CoverEntityCapabilityAttribute.OPEN_TILT_POSITION] == 50
    assert attributes[CoverEntityCapabilityAttribute.CLOSED_TILT_POSITIONS] == [0, 100]
    assert attributes[CoverEntityCapabilityAttribute.TILT_START_ANGLE] == -90
    assert attributes[CoverEntityCapabilityAttribute.TILT_END_ANGLE] == 90

    # Start with a fully closed cover
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_position() == 0
    assert publish_state.read_slat_position() == 0

    async_fire_mqtt_message(hass, _TOPIC_SLAT_STATE, _PAYLOAD_SLAT_STATE_FULLY_CLOSED)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_SLAT)
    assert entity_state.state == CoverState.CLOSED
    assert entity_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert entity_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    # Slat open
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_slat_position() == 50

    async_fire_mqtt_message(hass, _TOPIC_SLAT_STATE, _PAYLOAD_SLAT_STATE_OPENED)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_SLAT)
    assert entity_state.state == CoverState.OPEN
    assert (
        entity_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50
    )

    # SLat position
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT, CoverServiceArgument.TILT_POSITION: 75},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_slat_position() == 75

    async_fire_mqtt_message(hass, _TOPIC_SLAT_STATE, _PAYLOAD_SLAT_STATE_POSITION)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_SLAT)
    assert entity_state.state == CoverState.OPEN
    assert (
        entity_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 75
    )

    # Slat close
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    publish_state = _get_publish_state(mock_publish_state)
    assert publish_state.read_slat_position() == 100

    async_fire_mqtt_message(hass, _TOPIC_SLAT_STATE, _PAYLOAD_SLAT_STATE_CLOSED)
    await hass.async_block_till_done()

    entity_state = hass.states.get(_ENTITY_ID_SLAT)
    assert entity_state.state == CoverState.CLOSED
    assert (
        entity_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100
    )


@pytest.mark.parametrize(
    ("slat_position", "sent_slat_position"),
    [
        pytest.param(30, 0, id="nearest_0"),
        pytest.param(50, 0, id="open"),
        pytest.param(70, 100, id="nearest_100"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_cover_slats_close_tilt(
    hass: HomeAssistant,
    mock_publish_state: AsyncMock,
    slat_position: int,
    sent_slat_position: int,
) -> None:
    """Test closing the slats moves them to the nearest closed end."""
    _fire_slat_position(hass, slat_position)
    await hass.async_block_till_done()

    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    assert _get_publish_state(mock_publish_state).read_slat_position() == (
        sent_slat_position
    )


@pytest.mark.parametrize("slat_position", [0, 100])
@pytest.mark.usefixtures("setup_integration")
async def test_cover_slats_close_tilt_already_closed(
    hass: HomeAssistant, mock_publish_state: AsyncMock, slat_position: int
) -> None:
    """Test closing slats that are already closed leaves them where they are."""
    _fire_slat_position(hass, slat_position)
    await hass.async_block_till_done()

    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    mock_publish_state.assert_not_called()


@pytest.mark.usefixtures("setup_integration")
async def test_cover_slats_close_tilt_unknown_position(
    hass: HomeAssistant, mock_publish_state: AsyncMock
) -> None:
    """Test closing slats with an unknown position closes them at 0."""
    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    assert _get_publish_state(mock_publish_state).read_slat_position() == 0


@pytest.mark.parametrize(
    ("slat_position", "sent_slat_position"),
    [
        pytest.param(0, 50, id="closed_at_0"),
        pytest.param(100, 50, id="closed_at_100"),
        pytest.param(50, 0, id="open"),
        pytest.param(75, 100, id="open_nearest_100"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_cover_slats_toggle_tilt(
    hass: HomeAssistant,
    mock_publish_state: AsyncMock,
    slat_position: int,
    sent_slat_position: int,
) -> None:
    """Test toggling the slats opens them at both closed ends."""
    _fire_slat_position(hass, slat_position)
    await hass.async_block_till_done()

    mock_publish_state.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE_TILT,
        {TargetKey.ENTITY_ID: _ENTITY_ID_SLAT},
        blocking=True,
    )

    assert _get_publish_state(mock_publish_state).read_slat_position() == (
        sent_slat_position
    )


def _fire_slat_position(hass: HomeAssistant, slat_position: int) -> None:
    async_fire_mqtt_message(
        hass,
        _TOPIC_SLAT_STATE,
        f'{{"id":"UL31","properties":{{"slatPosition":{slat_position}}},"type":"event"}}',
    )


def _get_publish_state(mock_publish_state: AsyncMock) -> QbusMqttShutterState:
    assert mock_publish_state.call_count == 1
    state = mock_publish_state.call_args.args[0]
    assert isinstance(state, QbusMqttShutterState)
    return state
