"""Tests for the Cambridge Audio RS-232 media_player platform."""

import pytest

from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    SERVICE_SELECT_SOURCE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    SERVICE_VOLUME_DOWN,
    SERVICE_VOLUME_MUTE,
    SERVICE_VOLUME_UP,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import MockReceiver

ENTITY_ID = "media_player.cambridge_audio_azur_640r"


@pytest.mark.usefixtures("init_components")
async def test_initial_state(hass: HomeAssistant) -> None:
    """The entity reflects the receiver's initial state."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_MEDIA_VOLUME_MUTED] is False


@pytest.mark.usefixtures("init_components")
async def test_becomes_unavailable_on_disconnect(
    hass: HomeAssistant, mock_receiver: MockReceiver
) -> None:
    """A disconnect push marks the entity unavailable."""
    mock_receiver.mock_state(None)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_components")
async def test_turn_on(hass: HomeAssistant, mock_receiver: MockReceiver) -> None:
    """Turning on sends the power-on command."""
    mock_receiver.replies["1,01,1"] = "06,01,1"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert "1,01,1" in mock_receiver.sent
    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.usefixtures("init_components")
async def test_turn_off(hass: HomeAssistant, mock_receiver: MockReceiver) -> None:
    """Turning off sends the power-standby command."""
    mock_receiver.replies["1,01,0"] = "06,01,0"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert "1,01,0" in mock_receiver.sent
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.usefixtures("init_components")
async def test_volume_up_and_down(
    hass: HomeAssistant, mock_receiver: MockReceiver
) -> None:
    """Volume step services translate to the up/down protocol commands."""
    mock_receiver.replies["1,02"] = "06,02,-28"
    mock_receiver.replies["1,03"] = "06,03,-30"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_VOLUME_UP,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes[
        ATTR_MEDIA_VOLUME_LEVEL
    ] == pytest.approx((-28 + 90) / 90)

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_VOLUME_DOWN,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes[
        ATTR_MEDIA_VOLUME_LEVEL
    ] == pytest.approx((-30 + 90) / 90)


@pytest.mark.usefixtures("init_components")
async def test_mute(hass: HomeAssistant, mock_receiver: MockReceiver) -> None:
    """Mute/unmute send the correct command for each direction."""
    mock_receiver.replies["1,11,01"] = "06,11,1"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_VOLUME_MUTE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_MEDIA_VOLUME_MUTED: True},
        blocking=True,
    )

    assert "1,11,01" in mock_receiver.sent
    assert hass.states.get(ENTITY_ID).attributes[ATTR_MEDIA_VOLUME_MUTED] is True

    mock_receiver.replies["1,11,00"] = "06,11,0"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_VOLUME_MUTE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_MEDIA_VOLUME_MUTED: False},
        blocking=True,
    )

    assert "1,11,00" in mock_receiver.sent
    assert hass.states.get(ENTITY_ID).attributes[ATTR_MEDIA_VOLUME_MUTED] is False


@pytest.mark.usefixtures("init_components")
async def test_select_source(hass: HomeAssistant, mock_receiver: MockReceiver) -> None:
    """Selecting a source sends the matching command code."""
    mock_receiver.replies["2,01,07"] = "07,01,07"

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_SELECT_SOURCE,
        {ATTR_ENTITY_ID: ENTITY_ID, ATTR_INPUT_SOURCE: "cd"},
        blocking=True,
    )

    assert "2,01,07" in mock_receiver.sent
    assert hass.states.get(ENTITY_ID).attributes[ATTR_INPUT_SOURCE] == "cd"


@pytest.mark.usefixtures("init_components")
async def test_select_invalid_source_raises(hass: HomeAssistant) -> None:
    """An unknown source string is rejected before touching the receiver."""
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            SERVICE_SELECT_SOURCE,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_INPUT_SOURCE: "not-a-real-source"},
            blocking=True,
        )
