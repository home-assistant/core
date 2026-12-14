"""Test Snooz fan entity."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import Mock, PropertyMock, patch

from pysnooz import SnoozDeviceState, UnknownSnoozState
from pysnooz.commands import (
    SnoozCommandData,
    SnoozCommandResult,
    SnoozCommandResultStatus,
    turn_off,
    turn_on,
)
from pysnooz.testing import MockSnoozDevice
import pytest

from homeassistant.components import fan
from homeassistant.components.snooz.const import DOMAIN
from homeassistant.components.snooz.services import SnoozService, SnoozServiceArgument
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import SnoozFixture, create_mock_snooz, create_mock_snooz_config_entry


async def test_turn_on(hass: HomeAssistant, snooz_fan_entity_id: str) -> None:
    """Test turning on the device."""
    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.TURN_ON,
        {TargetKey.ENTITY_ID: [snooz_fan_entity_id]},
        blocking=True,
    )

    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == STATE_ON
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


@pytest.mark.parametrize(
    ("service", "command_name", "command", "expected_call", "expected_state"),
    [
        pytest.param(
            SnoozService.TRANSITION_ON,
            "turn_on",
            turn_on,
            {"volume": None, "duration": timedelta(seconds=1)},
            STATE_ON,
            id="on",
        ),
        pytest.param(
            SnoozService.TRANSITION_OFF,
            "turn_off",
            turn_off,
            {"duration": timedelta(seconds=1)},
            STATE_OFF,
            id="off",
        ),
    ],
)
async def test_transition(
    hass: HomeAssistant,
    snooz_fan_entity_id: str,
    service: str,
    command_name: str,
    command: Callable[..., SnoozCommandData],
    expected_call: dict[str, Any],
    expected_state: str,
) -> None:
    """Test transitioning the device on and off."""
    # Zero duration makes pysnooz send a plain state write instead of a real-time transition
    with patch(
        f"homeassistant.components.snooz.fan.{command_name}",
        side_effect=lambda **kwargs: command(**kwargs | {"duration": None}),
    ) as mock_command:
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: [snooz_fan_entity_id],
                SnoozServiceArgument.DURATION: 1,
            },
            blocking=True,
        )

    mock_command.assert_called_once_with(**expected_call)

    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == expected_state
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


@pytest.mark.parametrize("percentage", [1, 22, 50, 99, 100])
async def test_turn_on_with_percentage(
    hass: HomeAssistant, snooz_fan_entity_id: str, percentage: int
) -> None:
    """Test turning on the device with a percentage."""
    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.TURN_ON,
        {
            TargetKey.ENTITY_ID: [snooz_fan_entity_id],
            fan.FanServiceArgument.PERCENTAGE: percentage,
        },
        blocking=True,
    )

    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == STATE_ON
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == percentage
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


@pytest.mark.parametrize("percentage", [1, 22, 50, 99, 100])
async def test_set_percentage(
    hass: HomeAssistant, snooz_fan_entity_id: str, percentage: int
) -> None:
    """Test setting the fan percentage."""
    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.SET_PERCENTAGE,
        {
            TargetKey.ENTITY_ID: [snooz_fan_entity_id],
            fan.FanServiceArgument.PERCENTAGE: percentage,
        },
        blocking=True,
    )

    state = hass.states.get(snooz_fan_entity_id)
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == percentage
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


async def test_set_0_percentage_turns_off(
    hass: HomeAssistant, snooz_fan_entity_id: str
) -> None:
    """Test turning off the device by setting the percentage/volume to 0."""
    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.TURN_ON,
        {
            TargetKey.ENTITY_ID: [snooz_fan_entity_id],
            fan.FanServiceArgument.PERCENTAGE: 66,
        },
        blocking=True,
    )

    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.SET_PERCENTAGE,
        {
            TargetKey.ENTITY_ID: [snooz_fan_entity_id],
            fan.FanServiceArgument.PERCENTAGE: 0,
        },
        blocking=True,
    )

    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == STATE_OFF
    # doesn't overwrite percentage when turning off
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == 66
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


async def test_turn_off(hass: HomeAssistant, snooz_fan_entity_id: str) -> None:
    """Test turning off the device."""
    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.TURN_OFF,
        {TargetKey.ENTITY_ID: [snooz_fan_entity_id]},
        blocking=True,
    )

    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == STATE_OFF
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes


async def test_push_events(
    hass: HomeAssistant, mock_connected_snooz: SnoozFixture, snooz_fan_entity_id: str
) -> None:
    """Test state update events from snooz device."""
    mock_connected_snooz.device.trigger_state(SnoozDeviceState(False, 64))

    state = hass.states.get(snooz_fan_entity_id)
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.state == STATE_OFF
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == 64

    mock_connected_snooz.device.trigger_state(SnoozDeviceState(True, 12))

    state = hass.states.get(snooz_fan_entity_id)
    assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
    assert state.state == STATE_ON
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == 12

    mock_connected_snooz.device.trigger_disconnect()

    state = hass.states.get(snooz_fan_entity_id)
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True

    # Don't attempt to reconnect
    await mock_connected_snooz.device.async_disconnect()


async def test_restore_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Tests restoring entity state."""
    device = await create_mock_snooz(connected=False, initial_state=UnknownSnoozState)

    entry = await create_mock_snooz_config_entry(hass, device)
    entity_id = get_fan_entity_id(hass, device, entity_registry)

    # call service to store state
    await hass.services.async_call(
        fan.DOMAIN,
        fan.FanService.TURN_ON,
        {TargetKey.ENTITY_ID: [entity_id], fan.FanServiceArgument.PERCENTAGE: 33},
        blocking=True,
    )

    # unload entry
    await hass.config_entries.async_unload(entry.entry_id)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNAVAILABLE

    # reload entry
    with patch("homeassistant.components.snooz.SnoozDevice", return_value=device):
        await hass.config_entries.async_setup(entry.entry_id)

    # should match last known state
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == 33
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True


async def test_restore_unknown_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Tests restoring entity state that was unknown."""
    device = await create_mock_snooz(connected=False, initial_state=UnknownSnoozState)

    entry = await create_mock_snooz_config_entry(hass, device)
    entity_id = get_fan_entity_id(hass, device, entity_registry)

    # unload entry
    await hass.config_entries.async_unload(entry.entry_id)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNAVAILABLE

    # reload entry
    with patch("homeassistant.components.snooz.SnoozDevice", return_value=device):
        await hass.config_entries.async_setup(entry.entry_id)

    # should match last known state
    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN


async def test_command_results(
    hass: HomeAssistant, mock_connected_snooz: SnoozFixture, snooz_fan_entity_id: str
) -> None:
    """Test device command results."""
    mock_execute = Mock(spec=mock_connected_snooz.device.async_execute_command)

    mock_connected_snooz.device.async_execute_command = mock_execute

    mock_execute.return_value = SnoozCommandResult(
        SnoozCommandResultStatus.SUCCESSFUL, timedelta()
    )

    with patch.object(
        MockSnoozDevice,
        "state",
        new_callable=PropertyMock,
        return_value=SnoozDeviceState(on=True, volume=56),
    ):
        await hass.services.async_call(
            fan.DOMAIN,
            fan.FanService.TURN_ON,
            {TargetKey.ENTITY_ID: [snooz_fan_entity_id]},
            blocking=True,
        )

    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == STATE_ON
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == 56

    mock_execute.return_value = SnoozCommandResult(
        SnoozCommandResultStatus.CANCELLED, timedelta()
    )

    with patch.object(
        MockSnoozDevice,
        "state",
        new_callable=PropertyMock,
        return_value=SnoozDeviceState(on=False, volume=15),
    ):
        await hass.services.async_call(
            fan.DOMAIN,
            fan.FanService.TURN_ON,
            {TargetKey.ENTITY_ID: [snooz_fan_entity_id]},
            blocking=True,
        )

    # the device state shouldn't be written when cancelled
    state = hass.states.get(snooz_fan_entity_id)
    assert state.state == STATE_ON
    assert state.attributes[fan.FanEntityStateAttribute.PERCENTAGE] == 56

    mock_execute.return_value = SnoozCommandResult(
        SnoozCommandResultStatus.UNEXPECTED_ERROR, timedelta()
    )

    with pytest.raises(HomeAssistantError) as failure:
        await hass.services.async_call(
            fan.DOMAIN,
            fan.FanService.TURN_ON,
            {TargetKey.ENTITY_ID: [snooz_fan_entity_id]},
            blocking=True,
        )

    assert failure.match("failed with status")


@pytest.fixture(name="snooz_fan_entity_id")
async def fixture_snooz_fan_entity_id(
    hass: HomeAssistant,
    mock_connected_snooz: SnoozFixture,
    entity_registry: er.EntityRegistry,
) -> str:
    """Mock a Snooz fan entity and config entry."""

    return get_fan_entity_id(hass, mock_connected_snooz.device, entity_registry)


def get_fan_entity_id(
    hass: HomeAssistant, device: MockSnoozDevice, entity_registry: er.EntityRegistry
) -> str:
    """Get the entity ID for a mock device."""

    return entity_registry.async_get_entity_id(Platform.FAN, DOMAIN, device.address)
