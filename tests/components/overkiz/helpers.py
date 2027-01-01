"""Shared helpers for Overkiz integration tests."""

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import DataType, EventName, ExecutionState
from pyoverkiz.models import (
    Action,
    Command,
    DeviceAvailableEvent,
    DeviceCreatedEvent,
    DeviceRemovedEvent,
    DeviceStateChangedEvent,
    DeviceUnavailableEvent,
    DeviceUpdatedEvent,
    Event,
    EventState,
    ExecutionRegisteredEvent,
    ExecutionStateChangedEvent,
    GatewayAliveEvent,
    GatewayDownEvent,
)
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.overkiz.const import UPDATE_INTERVAL
from homeassistant.core import HomeAssistant

from .conftest import MockOverkizClient


def assert_command_call(
    mock_client: MockOverkizClient,
    *,
    device_url: str,
    command_name: str,
    parameters: list[Any] | None = None,
) -> None:
    """Assert the latest command sent through the mocked Overkiz client."""
    assert mock_client.execute_action_group.await_count == 1
    kwargs = mock_client.execute_action_group.await_args.kwargs
    assert kwargs["label"] == "Home Assistant"
    actions = kwargs["actions"]
    assert len(actions) == 1
    assert actions[0].device_url == device_url
    assert actions[0].commands[0].name == command_name
    assert actions[0].commands[0].parameters == (parameters or [])


def assert_commands_call(
    mock_client: MockOverkizClient,
    *,
    device_url: str,
    commands: list[tuple[str, list[Any] | None]],
) -> None:
    """Assert the latest batch of commands sent through the mocked client.

    A batch is a single action group holding one action for the device with
    its commands in order. Each entry in commands is a
    (command_name, parameters) tuple.
    """
    assert mock_client.execute_action_group.await_count == 1
    kwargs = mock_client.execute_action_group.await_args.kwargs
    assert kwargs["label"] == "Home Assistant"
    actions = kwargs["actions"]
    assert len(actions) == 1
    assert actions[0].device_url == device_url
    assert [
        (command.name, command.parameters or []) for command in actions[0].commands
    ] == [(name, parameters or []) for name, parameters in commands]


def device_state_changed_event(
    device_url: str, device_states: list[dict[str, Any]]
) -> DeviceStateChangedEvent:
    """Build a DEVICE_STATE_CHANGED event with the given device states."""
    return DeviceStateChangedEvent(
        name=EventName.DEVICE_STATE_CHANGED,
        device_url=device_url,
        device_states=[
            EventState(
                name=state["name"], type=DataType(state["type"]), value=state["value"]
            )
            for state in device_states
        ],
    )


def oven_local_control_event(device_url: str) -> DeviceStateChangedEvent:
    """Build an event where the oven blocks remote control (localControl)."""
    return device_state_changed_event(
        device_url,
        [
            {
                "name": "ogp:UnavailableFeaturesState",
                "type": 10,
                "value": [
                    {
                        "feature": "*",
                        "commands": ["*"],
                        "states": ["*"],
                        "cause": "localControl",
                    }
                ],
            }
        ],
    )


def oven_remote_control_event(device_url: str) -> DeviceStateChangedEvent:
    """Build an event where the oven only advertises modeConstraint blocks."""
    return device_state_changed_event(
        device_url,
        [
            {
                "name": "ogp:UnavailableFeaturesState",
                "type": 10,
                "value": [
                    {
                        "feature": "recipeControl",
                        "commands": ["*"],
                        "states": ["*"],
                        "cause": "modeConstraint",
                    }
                ],
            }
        ],
    )


def device_available_event(device_url: str) -> DeviceAvailableEvent:
    """Build a DEVICE_AVAILABLE event for the given device."""
    return DeviceAvailableEvent(name=EventName.DEVICE_AVAILABLE, device_url=device_url)


def device_unavailable_event(device_url: str) -> DeviceUnavailableEvent:
    """Build a DEVICE_UNAVAILABLE event for the given device."""
    return DeviceUnavailableEvent(
        name=EventName.DEVICE_UNAVAILABLE, device_url=device_url
    )


def device_removed_event(device_url: str) -> DeviceRemovedEvent:
    """Build a DEVICE_REMOVED event for the given device."""
    return DeviceRemovedEvent(name=EventName.DEVICE_REMOVED, device_url=device_url)


def device_created_event(device_url: str) -> DeviceCreatedEvent:
    """Build a DEVICE_CREATED event for the given device."""
    return DeviceCreatedEvent(name=EventName.DEVICE_CREATED, device_url=device_url)


def device_updated_event(device_url: str) -> DeviceUpdatedEvent:
    """Build a DEVICE_UPDATED event for the given device."""
    return DeviceUpdatedEvent(name=EventName.DEVICE_UPDATED, device_url=device_url)


def execution_registered_event(
    exec_id: str,
    device_url: str,
    command_name: str,
    *,
    label: str = "Home Assistant",
    source: str | None = None,
) -> ExecutionRegisteredEvent:
    """Build an EXECUTION_REGISTERED event for a single device command."""
    return ExecutionRegisteredEvent(
        name=EventName.EXECUTION_REGISTERED,
        exec_id=exec_id,
        label=label,
        source=source,
        actions=[Action(device_url=device_url, commands=[Command(name=command_name)])],
    )


def execution_state_changed_event(
    exec_id: str,
    new_state: ExecutionState,
    old_state: ExecutionState,
    failed_commands: list[dict[str, Any]] | None = None,
) -> ExecutionStateChangedEvent:
    """Build an EXECUTION_STATE_CHANGED event."""
    return ExecutionStateChangedEvent(
        name=EventName.EXECUTION_STATE_CHANGED,
        exec_id=exec_id,
        new_state=new_state,
        old_state=old_state,
        failed_commands=failed_commands,
    )


def gateway_down_event(gateway_id: str) -> GatewayDownEvent:
    """Build a GATEWAY_DOWN event for the given gateway."""
    return GatewayDownEvent(name=EventName.GATEWAY_DOWN, gateway_id=gateway_id)


def gateway_alive_event(gateway_id: str) -> GatewayAliveEvent:
    """Build a GATEWAY_ALIVE event for the given gateway."""
    return GatewayAliveEvent(name=EventName.GATEWAY_ALIVE, gateway_id=gateway_id)


async def async_deliver_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    *event_batches: list[Event],
    update_interval: timedelta = UPDATE_INTERVAL,
) -> None:
    """Queue event batches and advance time to trigger a coordinator refresh."""
    mock_client.queue_events(*event_batches)
    freezer.tick(update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
