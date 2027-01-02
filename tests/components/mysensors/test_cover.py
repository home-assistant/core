"""Provide tests for mysensors cover platform."""

from collections.abc import Callable
from unittest.mock import MagicMock, call

from mysensors.sensor import Sensor
import pytest

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant


async def test_cover_node_percentage(
    hass: HomeAssistant,
    cover_node_percentage: Sensor,
    receive_message: Callable[[str], None],
    transport_write: MagicMock,
) -> None:
    """Test a cover percentage node."""
    entity_id = "cover.cover_node_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert state.attributes["battery_level"] == 0

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;29;1\n")

    receive_message("1;1;1;0;29;1\n")
    receive_message("1;1;1;0;3;50\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPENING
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;31;1\n")

    receive_message("1;1;1;0;31;1\n")
    receive_message("1;1;1;0;3;50\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;29;1\n")

    receive_message("1;1;1;0;31;0\n")
    receive_message("1;1;1;0;29;1\n")
    receive_message("1;1;1;0;3;75\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPENING
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 75

    receive_message("1;1;1;0;29;0\n")
    receive_message("1;1;1;0;3;100\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;30;1\n")

    receive_message("1;1;1;0;30;1\n")
    receive_message("1;1;1;0;3;50\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSING
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    receive_message("1;1;1;0;30;0\n")
    receive_message("1;1;1;0;3;0\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.POSITION: 25},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;3;25\n")

    receive_message("1;1;1;0;3;25\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 25


async def test_cover_node_binary(
    hass: HomeAssistant,
    cover_node_binary: Sensor,
    receive_message: Callable[[str], None],
    transport_write: MagicMock,
) -> None:
    """Test a cover binary node."""
    entity_id = "cover.cover_node_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSED

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;29;1\n")

    receive_message("1;1;1;0;29;1\n")
    receive_message("1;1;1;0;2;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPENING

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;31;1\n")

    receive_message("1;1;1;0;31;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPEN

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;29;1\n")

    receive_message("1;1;1;0;31;0\n")
    receive_message("1;1;1;0;29;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPENING

    receive_message("1;1;1;0;29;0\n")
    receive_message("1;1;1;0;2;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.OPEN

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;30;1\n")

    receive_message("1;1;1;0;30;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSING

    receive_message("1;1;1;0;30;0\n")
    receive_message("1;1;1;0;2;0\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize("config_entry", ["2.4"], indirect=True)
async def test_cover_node_tilt(
    hass: HomeAssistant,
    cover_node_tilt: Sensor,
    receive_message: Callable[[str], None],
    transport_write: MagicMock,
) -> None:
    """Test a cover tilt node."""
    entity_id = "cover.cover_tilt_node_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert hass.states.async_entity_ids(COVER_DOMAIN) == [entity_id]
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_TILT_POSITION,
        {TargetKey.ENTITY_ID: entity_id, CoverServiceArgument.TILT_POSITION: 25},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;58;25\n")
    receive_message("1;1;1;0;58;25\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 25

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;58;100\n")

    receive_message("1;1;1;0;58;100\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;58;0\n")

    receive_message("1;1;1;0;58;0\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    transport_write.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.STOP_TILT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert transport_write.call_count == 1
    assert transport_write.call_args == call("1;1;1;1;31;1\n")

    receive_message("1;1;1;0;31;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == CoverState.CLOSED


@pytest.mark.usefixtures("cover_node_binary", "integration")
async def test_cover_node_binary_and_percentage(
    hass: HomeAssistant,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a cover that sends V_STATUS and V_PERCENTAGE has an entity for each."""
    status_entity_id = "cover.cover_node_1_1"
    percentage_entity_id = "cover.cover_node_1_1_2"
    assert hass.states.async_entity_ids(COVER_DOMAIN) == [status_entity_id]

    receive_message("1;1;1;0;3;50\n")
    await hass.async_block_till_done()

    state = hass.states.get(percentage_entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50
    state = hass.states.get(status_entity_id)
    assert state
    assert state.state == CoverState.CLOSED

    # V_UP is an extra value of both entities.
    receive_message("1;1;1;0;29;1\n")
    await hass.async_block_till_done()

    for entity_id in (status_entity_id, percentage_entity_id):
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPENING

    assert "Child type 5 is not supported" not in caplog.text
    assert "does not generate unique IDs" not in caplog.text
