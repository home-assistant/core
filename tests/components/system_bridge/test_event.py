"""Tests for the System Bridge event platform."""

import asyncio
from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, _Call, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.components.common import arm_trigger
from syrupy.assertion import SnapshotAssertion
from systembridgeconnector.const import EventType
from systembridgeconnector.exceptions import (
    ConnectionClosedException,
    ConnectionErrorException,
)
from systembridgeconnector.models.fixtures.modules.system import FIXTURE_SYSTEM
from systembridgeconnector.models.modules import Module
from systembridgeconnector.models.modules.system import System
from systembridgeconnector.models.notification import (
    NotificationButton,
    NotificationEvent,
)
from systembridgeconnector.models.system_control import PowerState, PowerStateEvent

from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

ENTITY_ID = "event.hostname_notification"
POWER_ENTITY_ID = "event.hostname_power"


@pytest.fixture(autouse=True)
def event_only() -> Generator[None]:
    """Enable only the event platform."""
    with patch(
        "homeassistant.components.system_bridge.PLATFORMS",
        [Platform.EVENT],
    ):
        yield


async def _setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    version: str,
) -> None:
    """Set up the integration with a backend of the given version."""
    system = replace(FIXTURE_SYSTEM, version=version)
    mock_websocket_client.get_data.return_value = replace(
        mock_websocket_client.get_data.return_value, system=system
    )
    mock_config_entry.add_to_hass(hass)
    # The mocked listener sends the system data again before the platforms load
    with patch("tests.components.system_bridge.FIXTURE_SYSTEM", system):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_version")
async def test_event_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup of the event platform."""
    await _setup(hass, mock_config_entry, mock_websocket_client, "5.20.0")

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_version")
async def test_no_event_entity_before_5_20(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
) -> None:
    """Test backends that don't report notification events get no event entity."""
    await _setup(hass, mock_config_entry, mock_websocket_client, "5.19.0")

    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.usefixtures("mock_version")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
@pytest.mark.parametrize(
    ("event", "event_type", "attributes"),
    [
        pytest.param(
            NotificationEvent(id=12, action="default"),
            "clicked",
            {"notification_id": 12, "action": "default"},
            id="clicked",
        ),
        pytest.param(
            NotificationEvent(id=12, action="yes"),
            "clicked",
            {"notification_id": 12, "action": "yes"},
            id="button",
        ),
        pytest.param(
            NotificationEvent(id=12, reason="expired"),
            "closed",
            {"notification_id": 12, "reason": "expired"},
            id="closed",
        ),
        pytest.param(
            NotificationEvent(
                id=12,
                title="Backup finished",
                message="All files were copied",
                buttons=[NotificationButton(id="open", label="Open")],
            ),
            "sent",
            {
                "notification_id": 12,
                "title": "Backup finished",
                "message": "All files were copied",
                "buttons": [{"id": "open", "label": "Open"}],
            },
            id="sent",
        ),
    ],
)
async def test_notification_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    event: NotificationEvent,
    event_type: str,
    attributes: dict[str, Any],
) -> None:
    """Test a notification event from the WebSocket fires the event entity."""
    await _setup(hass, mock_config_entry, mock_websocket_client, "5.20.0")

    notification_event_callback = mock_websocket_client.listen.call_args.kwargs[
        "notification_event_callback"
    ]
    await notification_event_callback(event)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "2009-02-13T23:31:30.000+00:00"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == event_type
    assert attributes.items() <= state.attributes.items()


async def _listen_quietly(**_: Any) -> None:
    """Listen without any data arriving."""
    await asyncio.Event().wait()


async def _setup_power(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
) -> tuple[dict[str, list[str]], list[Event[EventStateChangedData]]]:
    """Set up, returning the triggers fired per event type and the state changes."""
    await _setup(hass, mock_config_entry, mock_websocket_client, "5.28.6")
    mock_websocket_client.listen.side_effect = _listen_quietly

    fired: dict[str, list[str]] = {
        "sleeping": [],
        "shutting_down": [],
        "resumed": [],
    }
    for event_type, calls in fired.items():
        await arm_trigger(
            hass,
            "event.received",
            {"event_type": [event_type]},
            {"entity_id": POWER_ENTITY_ID},
            calls,
        )
    return fired, async_capture_events(hass, EVENT_STATE_CHANGED)


def _event_types(events: list[Event[EventStateChangedData]]) -> list[str | None]:
    """Return the event type of each state the power event had."""
    return [
        event.data["new_state"].attributes.get(EventEntityStateAttribute.EVENT_TYPE)
        for event in events
        if event.data["entity_id"] == POWER_ENTITY_ID and event.data["new_state"]
    ]


async def _send_power_state(
    hass: HomeAssistant, mock_websocket_client: AsyncMock, state: PowerState
) -> None:
    """Send a power state from the WebSocket."""
    await mock_websocket_client.listen.call_args.kwargs["power_state_callback"](
        PowerStateEvent(state=state)
    )
    await hass.async_block_till_done()


async def _send_system(mock_websocket_client: AsyncMock, system: System) -> None:
    """Send the system data from the WebSocket."""
    await mock_websocket_client.listen.call_args.kwargs["callback"](
        Module.SYSTEM, system
    )


async def _update(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int = 30
) -> None:
    """Move on to the next update."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_version")
@pytest.mark.parametrize(
    "power_state",
    [
        pytest.param(PowerState.SLEEPING, id="sleeping"),
        pytest.param(PowerState.SHUTTING_DOWN, id="shutting_down"),
    ],
)
async def test_power_event_before_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    power_state: PowerState,
) -> None:
    """Test going to sleep or shutting down fires once, then is unavailable."""
    fired, events = await _setup_power(hass, mock_config_entry, mock_websocket_client)

    await _send_power_state(hass, mock_websocket_client, power_state)
    await _send_power_state(hass, mock_websocket_client, power_state)

    assert _event_types(events) == [power_state, None]
    state = hass.states.get(POWER_ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE
    assert fired == {
        "sleeping": [],
        "shutting_down": [],
        "resumed": [],
        power_state: [POWER_ENTITY_ID],
    }


@pytest.mark.usefixtures("mock_version")
@pytest.mark.parametrize(
    ("replies_during", "requests"),
    [
        pytest.param("register_data_listener", [], id="while_registering"),
        pytest.param(
            "send_message",
            [
                call(
                    EventType.GET_DATA,
                    None,
                    {"modules": ["system"]},
                    wait_for_response=False,
                )
            ],
            id="when_asked",
        ),
    ],
)
async def test_resumed_after_sleep(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    replies_during: str,
    requests: list[_Call],
) -> None:
    """Test waking fires once, after the entity has recovered."""
    fired, events = await _setup_power(hass, mock_config_entry, mock_websocket_client)
    await _send_power_state(hass, mock_websocket_client, PowerState.SLEEPING)

    async def reply(*_: Any, **__: Any) -> None:
        await _send_system(mock_websocket_client, FIXTURE_SYSTEM)

    getattr(mock_websocket_client, replies_during).side_effect = reply
    await _update(hass, freezer)
    await _send_system(mock_websocket_client, FIXTURE_SYSTEM)
    await hass.async_block_till_done()

    assert _event_types(events) == ["sleeping", None, "sleeping", "resumed"]
    assert fired == {
        "sleeping": [POWER_ENTITY_ID],
        "shutting_down": [],
        "resumed": [POWER_ENTITY_ID],
    }
    assert mock_websocket_client.send_message.await_args_list == requests


@pytest.mark.usefixtures("mock_version")
async def test_resumed_after_failed_request(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the next system data fires resumed when asking for it failed."""
    fired, events = await _setup_power(hass, mock_config_entry, mock_websocket_client)
    await _send_power_state(hass, mock_websocket_client, PowerState.SLEEPING)

    mock_websocket_client.send_message.side_effect = ConnectionClosedException
    await _update(hass, freezer)
    assert _event_types(events) == ["sleeping", None, "sleeping"]

    await _send_system(mock_websocket_client, FIXTURE_SYSTEM)
    await hass.async_block_till_done()
    assert _event_types(events) == ["sleeping", None, "sleeping", "resumed"]
    assert fired["resumed"] == [POWER_ENTITY_ID]


@pytest.mark.usefixtures("mock_version")
@pytest.mark.parametrize(
    ("power_state", "boots_after"),
    [
        pytest.param(PowerState.SHUTTING_DOWN, timedelta(seconds=-60), id="shutdown"),
        pytest.param(PowerState.SLEEPING, timedelta(seconds=10), id="sleep_then_boot"),
    ],
)
async def test_not_resumed_after_boot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    power_state: PowerState,
    boots_after: timedelta,
) -> None:
    """Test a computer that shut down or lost power doesn't fire resumed."""
    fired, events = await _setup_power(hass, mock_config_entry, mock_websocket_client)
    system = replace(
        FIXTURE_SYSTEM, boot_time=int((dt_util.utcnow() + boots_after).timestamp())
    )
    await _send_power_state(hass, mock_websocket_client, power_state)

    await _update(hass, freezer)
    await _send_system(mock_websocket_client, system)
    await hass.async_block_till_done()

    assert _event_types(events) == [power_state, None, power_state]
    assert fired["resumed"] == []


@pytest.mark.usefixtures("mock_version")
async def test_not_resumed_after_dropped_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test reconnecting after a dropped connection doesn't fire resumed."""
    fired, _ = await _setup_power(hass, mock_config_entry, mock_websocket_client)

    mock_websocket_client.register_data_listener.side_effect = ConnectionErrorException
    await _update(hass, freezer)
    state = hass.states.get(POWER_ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE

    mock_websocket_client.register_data_listener.side_effect = None
    await _update(hass, freezer, 60)
    await _send_system(mock_websocket_client, FIXTURE_SYSTEM)
    await hass.async_block_till_done()

    state = hass.states.get(POWER_ENTITY_ID)
    assert state
    assert state.state == STATE_UNKNOWN
    assert fired["resumed"] == []
    mock_websocket_client.send_message.assert_not_called()


@pytest.mark.usefixtures("mock_version")
async def test_resumed_while_connected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_websocket_client: AsyncMock,
) -> None:
    """Test waking fires when the message about going to sleep was missed."""
    fired, events = await _setup_power(hass, mock_config_entry, mock_websocket_client)

    await _send_power_state(hass, mock_websocket_client, PowerState.RESUMED)

    assert _event_types(events) == ["resumed"]
    assert fired["resumed"] == [POWER_ENTITY_ID]
