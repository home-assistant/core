"""Test KNX activity attribution."""

import asyncio
from datetime import timedelta
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_capture_events,
    mock_restore_cache,
)
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import WebSocketGenerator
from xknx.dpt import DPTBinary
from xknx.telegram import Telegram, TelegramDirection
from xknx.telegram.address import GroupAddress, IndividualAddress
from xknx.telegram.apci import GroupValueResponse, GroupValueWrite

from homeassistant.components.knx.const import EVENT_KNX_STATE_CHANGED, KNX_MODULE_KEY
from homeassistant.components.knx.logbook import async_describe_events
from homeassistant.const import STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import Context, Event, HomeAssistant, State
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import KnxEntityGenerator
from .conftest import KNXTestKit

LIGHT_ENTITY_ID = "light.test"
SWITCH_ENTITY_ID = "switch.test"
COVER_ENTITY_ID = "cover.test"


@pytest.mark.parametrize(
    ("address", "telegram_type"),
    [
        pytest.param("1/1/1", GroupValueWrite, id="command"),
        pytest.param("1/1/2", GroupValueWrite, id="status-write"),
        pytest.param("1/1/2", GroupValueResponse, id="status-response"),
    ],
)
@pytest.mark.parametrize("platform", ["light", "switch"])
async def test_telegram_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    platform: str,
    address: str,
    telegram_type: type[GroupValueWrite | GroupValueResponse],
) -> None:
    """Attribute a switch value to the actual sender, including status senders."""
    await knx.setup_integration(
        {platform: {"name": "test", "address": "1/1/1", "state_address": "1/1/2"}},
        state_updater=False,
    )
    await knx.receive_response("1/1/2", False)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    knx.xknx.telegrams.put_nowait(
        Telegram(
            destination_address=GroupAddress(address),
            source_address=IndividualAddress("1.1.23"),
            direction=TelegramDirection.INCOMING,
            payload=telegram_type(DPTBinary(True)),
        )
    )
    await knx.xknx.telegrams.join()
    await hass.async_block_till_done()

    state = hass.states.get(f"{platform}.test")
    assert state.state == STATE_ON
    assert len(events) == 1
    assert events[0].data == {
        "source": "1.1.23",
        "source_name": "",
        "destination": address,
        "destination_name": "",
        "telegramtype": telegram_type.__name__,
    }
    assert state.context is events[0].context
    assert state.context.user_id is None

    # A matching status telegram must not replace the command's attribution.
    await knx.receive_write("1/1/2", True, source="1.1.40")
    assert len(events) == 1
    assert hass.states.get(f"{platform}.test").context is state.context

    await knx.receive_write("1/1/1", False, source="1.1.24")
    assert len(events) == 2
    assert hass.states.get(f"{platform}.test").context is events[1].context
    assert events[1].context.id != events[0].context.id
    assert events[1].data["source"] == "1.1.24"


@pytest.mark.parametrize("platform", ["light", "switch"])
async def test_service_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_admin_user: MockUser,
    platform: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Preserve HA causes and replace them when a physical switch takes over."""
    await knx.setup_integration({platform: {"name": "test", "address": "1/1/1"}})
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    service_context = Context(user_id=hass_admin_user.id, parent_id=Context().id)

    await hass.services.async_call(
        platform,
        "turn_on",
        {"entity_id": f"{platform}.test"},
        blocking=True,
        context=service_context,
    )
    await knx.assert_write("1/1/1", True)
    assert hass.states.get(f"{platform}.test").context is service_context
    assert not events

    # Outside HA's recent-context window, the physical sender takes over.
    freezer.tick(timedelta(seconds=6))
    await knx.receive_write("1/1/1", False, source="1.1.23")
    assert hass.states.get(f"{platform}.test").context is events[0].context
    assert events[0].context.user_id is None
    assert events[0].context.parent_id is None

    next_context = Context(parent_id=Context().id)
    await hass.services.async_call(
        platform,
        "turn_on",
        {"entity_id": f"{platform}.test"},
        blocking=True,
        context=next_context,
    )
    await knx.assert_write("1/1/1", True)
    assert hass.states.get(f"{platform}.test").context is next_context
    assert len(events) == 1


async def test_light_brightness_does_not_reuse_sender(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Attribute switching on dimmable lights without reusing stale switch telegrams."""
    await knx.setup_integration(
        {
            "light": {
                "name": "test",
                "address": "1/1/1",
                "brightness_address": "1/1/3",
            }
        }
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("1/1/1", True, source="1.1.23")
    context = hass.states.get(LIGHT_ENTITY_ID).context
    assert context is events[0].context

    await knx.receive_write("1/1/3", (128,), source="1.1.40")
    state = hass.states.get(LIGHT_ENTITY_ID)
    assert state.attributes["brightness"] == 128
    assert state.context.id != context.id
    assert len(events) == 1

    await knx.receive_read("1/1/1")
    await knx.receive_write("1/1/9", False, source="1.1.24")
    assert len(events) == 1


async def test_shared_telegram_context(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """One telegram affecting multiple lights has one originating event."""
    await knx.setup_integration(
        {
            "light": [
                {"name": "one", "unique_id": "one", "address": "1/1/1"},
                {"name": "two", "unique_id": "two", "address": "1/1/1"},
            ]
        }
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("1/1/1", True, source="1.1.23")

    assert len(events) == 1
    assert hass.states.get("light.one").context is events[0].context
    assert hass.states.get("light.two").context is events[0].context


async def test_ui_light_telegram_context(
    hass: HomeAssistant,
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Apply the same attribution to lights configured in the UI."""
    await knx.setup_integration()
    entry = await create_ui_entity(
        platform=Platform.LIGHT,
        knx_data={"ga_switch": {"write": "1/1/1"}},
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("1/1/1", True, source="1.1.23")

    assert len(events) == 1
    assert hass.states.get(entry.entity_id).context is events[0].context


@pytest.mark.usefixtures("recorder_mock")
async def test_light_live_activity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Resolve the sender in a live activity subscription filtered to the light."""
    assert await async_setup_component(hass, "logbook", {})
    await knx.setup_integration({"light": {"name": "test", "address": "1/1/1"}})
    await async_wait_recording_done(hass)
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/event_stream",
            "start_time": (dt_util.utcnow() - timedelta(seconds=1)).isoformat(),
            "entity_ids": [LIGHT_ENTITY_ID],
        }
    )
    result = await asyncio.wait_for(client.receive_json(), 2)
    assert result["success"]
    # Consume the recent-history and backfill batches before the live change.
    for _ in range(2):
        history = await asyncio.wait_for(client.receive_json(), 2)
        assert history["type"] == "event"

    await knx.receive_write("1/1/1", True, source="1.1.23")
    message = await asyncio.wait_for(client.receive_json(), 2)
    assert message["type"] == "event"
    entries = message["event"]["events"]
    assert len(entries) == 1
    assert entries[0]["entity_id"] == LIGHT_ENTITY_ID
    assert entries[0]["context_name"] == "1.1.23"
    assert entries[0]["context_event_type"] == EVENT_KNX_STATE_CHANGED


@pytest.mark.usefixtures("recorder_mock", "load_knxproj")
@pytest.mark.parametrize(
    ("source", "expected_name"),
    [
        pytest.param("1.1.23", "1.1.23", id="individual-address"),
        pytest.param(
            "1.0.0",
            "Weinzierl Engineering GmbH KNX IP Router 752 secure (1.0.0)",
            id="project-name",
        ),
    ],
)
async def test_light_recorded_activity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    source: str,
    expected_name: str,
) -> None:
    """Resolve the sender from recorded events in entity-filtered activity."""
    start = dt_util.utcnow() - timedelta(seconds=1)
    assert await async_setup_component(hass, "logbook", {})
    await knx.setup_integration({"light": {"name": "test", "address": "1/1/1"}})
    await knx.receive_write("1/1/1", True, source=source)
    await async_wait_recording_done(hass)

    # Historical names must survive removal of the ETS project.
    hass.data[KNX_MODULE_KEY].project.devices.clear()
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": start.isoformat(),
            "entity_ids": [LIGHT_ENTITY_ID],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    entries = [entry for entry in response["result"] if entry.get("state") == STATE_ON]
    assert len(entries) == 1
    assert entries[0]["entity_id"] == LIGHT_ENTITY_ID
    assert entries[0]["context_name"] == expected_name
    assert entries[0]["context_domain"] == "knx"
    assert entries[0]["context_event_type"] == EVENT_KNX_STATE_CHANGED
    assert "context_user_id" not in entries[0]


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("platform", "config", "expected_state"),
    [
        pytest.param("switch", {"address": "1/1/1"}, "on", id="switch"),
        pytest.param("cover", {"move_long_address": "1/1/1"}, "closed", id="cover"),
    ],
)
async def test_first_command_sender(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    platform: str,
    config: ConfigType,
    expected_state: str,
) -> None:
    """A first bus command has a sender even before the initial state is known."""
    start = dt_util.utcnow() - timedelta(seconds=1)
    assert await async_setup_component(hass, "logbook", {})
    await knx.setup_integration(
        {platform: {"name": "test", **config}}, state_updater=False
    )
    entity_id = f"{platform}.test"
    assert hass.states.get(entity_id).state == STATE_UNKNOWN
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)

    await knx.receive_write("1/1/1", True, source="1.1.23")

    state = hass.states.get(entity_id)
    assert state.state == expected_state
    assert len(events) == 1
    assert events[0].data["source"] == "1.1.23"
    assert state.context is events[0].context

    await async_wait_recording_done(hass)
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": start.isoformat(),
            "entity_ids": [entity_id],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    entries = [
        entry for entry in response["result"] if entry.get("state") == expected_state
    ]
    assert len(entries) == 1
    assert entries[0]["context_name"] == "1.1.23"
    assert entries[0]["context_event_type"] == EVENT_KNX_STATE_CHANGED


async def test_initial_response_has_no_sender_event(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Learning an initial state from a read response is not an actor action."""
    await knx.setup_integration(
        {"switch": {"name": "test", "address": "1/1/1"}}, state_updater=False
    )
    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_UNKNOWN
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)

    await knx.receive_response("1/1/1", True)

    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_ON
    assert not events


async def test_initial_light_response_has_no_sender_event(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """An initial light read response must not be recorded as an action."""
    await knx.setup_integration(
        {
            "light": {
                "name": "test",
                "address": "1/1/1",
                "brightness_address": "1/1/2",
            }
        },
        state_updater=False,
    )
    assert hass.states.get(LIGHT_ENTITY_ID).state == "off"
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)

    # Learning brightness does not establish the switch state.
    await knx.receive_response("1/1/2", (0,))
    assert not events

    await knx.receive_response("1/1/1", True)

    assert hass.states.get(LIGHT_ENTITY_ID).state == STATE_ON
    assert not events

    await knx.receive_response("1/1/1", False)
    assert len(events) == 1
    assert hass.states.get(LIGHT_ENTITY_ID).context is events[0].context


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "order", [pytest.param(1, id="learning-first"), pytest.param(-1, id="known-first")]
)
async def test_shared_response_live_activity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    order: int,
) -> None:
    """Initialization of one entity must not claim another entity's sender context."""
    assert await async_setup_component(hass, "logbook", {})
    await knx.setup_integration(
        {
            "switch": [
                {
                    "name": "learning",
                    "unique_id": "learning",
                    "address": "1/1/1",
                    "state_address": "1/1/2",
                },
                {
                    "name": "known",
                    "unique_id": "known",
                    "address": "1/1/1",
                    "state_address": "1/1/3",
                },
            ][::order]
        },
        state_updater=False,
    )
    await knx.receive_response("1/1/3", False)
    assert hass.states.get("switch.learning").state == STATE_UNKNOWN
    assert hass.states.get("switch.known").state == "off"
    await async_wait_recording_done(hass)
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/event_stream",
            "start_time": (dt_util.utcnow() - timedelta(seconds=1)).isoformat(),
            "entity_ids": ["switch.learning", "switch.known"],
        }
    )
    assert (await client.receive_json())["success"]
    for _ in range(2):
        assert (await client.receive_json())["type"] == "event"
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)

    await knx.receive_response("1/1/1", True, source="1.1.23")

    assert hass.states.get("switch.learning").state == STATE_ON
    assert hass.states.get("switch.known").state == STATE_ON
    assert len(events) == 1
    assert hass.states.get("switch.learning").context.id != events[0].context.id
    assert hass.states.get("switch.known").context is events[0].context
    message = await asyncio.wait_for(client.receive_json(), 2)
    entries = {entry["entity_id"]: entry for entry in message["event"]["events"]}
    assert len(entries) == 2
    assert "context_name" not in entries["switch.learning"]
    assert "context_event_type" not in entries["switch.learning"]
    assert entries["switch.known"]["context_name"] == "1.1.23"
    assert entries["switch.known"]["context_event_type"] == EVENT_KNX_STATE_CHANGED


@pytest.mark.parametrize(
    "responses",
    [
        pytest.param((("1/0/4", 128), ("1/0/2", 0)), id="tilt-first"),
        pytest.param((("1/0/2", 0), ("1/0/4", 128)), id="position-first"),
    ],
)
async def test_restored_cover_initial_responses(
    hass: HomeAssistant,
    knx: KNXTestKit,
    responses: tuple[tuple[str, int], ...],
) -> None:
    """Initial position discovery is not an action, regardless of tilt response order."""
    mock_restore_cache(
        hass,
        (
            State(
                COVER_ENTITY_ID,
                "closed",
                {"current_position": 0, "current_tilt_position": 0},
            ),
        ),
    )
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "1/0/0",
                "position_state_address": "1/0/2",
                "angle_state_address": "1/0/4",
            }
        },
        state_updater=False,
    )
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).attributes["assumed_state"]
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)

    for address, value in responses:
        await knx.receive_response(address, (value,), source="1.1.40")
        assert not events

    assert hass.states.get(COVER_ENTITY_ID).state == "open"
    assert not hass.states.get(COVER_ENTITY_ID).attributes.get("assumed_state")

    await knx.receive_response("1/0/2", (255,), source="1.1.40")
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert len(events) == 1
    assert events[0].data["source"] == "1.1.40"
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context


@pytest.mark.parametrize(
    ("telegram_type", "action"),
    [("GroupValueWrite", "wrote to"), ("GroupValueResponse", "responded to")],
)
@pytest.mark.parametrize("destination_name", ["", "Living room light"])
async def test_activity_message(
    hass: HomeAssistant, telegram_type: str, action: str, destination_name: str
) -> None:
    """Describe writes and responses without exposing protocol class names."""
    describe = Mock()
    async_describe_events(hass, describe)
    render = describe.call_args.args[2]
    result = render(
        Event(
            EVENT_KNX_STATE_CHANGED,
            {
                "source": "1.1.23",
                "source_name": "Wall switch",
                "destination": "1/1/1",
                "destination_name": destination_name,
                "telegramtype": telegram_type,
            },
        )
    )
    assert result == {
        "name": "Wall switch (1.1.23)",
        "message": f"{action} {destination_name or '1/1/1'}",
    }


async def test_read_has_no_sender_context(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Reads need no sender context, including when HA responds to them."""
    await knx.setup_integration(
        {"switch": {"name": "test", "address": "1/1/1", "respond_to_read": True}},
        state_updater=False,
    )
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    await knx.receive_write("1/1/1", True, source="1.1.23")
    previous = hass.states.get(SWITCH_ENTITY_ID).context
    telegrams: list[Telegram] = []
    knx.xknx.telegram_queue.register_telegram_received_cb(
        telegrams.append, match_for_outgoing=True
    )
    await knx.receive_read("1/1/1", source="1.1.40")
    await knx.assert_response("1/1/1", True)
    assert len(telegrams) == 2
    assert all(telegram.context is None for telegram in telegrams)
    assert hass.states.get(SWITCH_ENTITY_ID).context is previous
    assert len(events) == 1


@pytest.mark.usefixtures("recorder_mock")
async def test_cover_late_feedback_recorded_activity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Recorded final position retains the wall switch rather than the actuator."""
    # Advance travel time without freezing recorder timestamps to identical values.
    clock = Mock()
    clock.time.return_value = 1000.0
    with (
        patch("homeassistant.components.knx.cover.time", clock),
        patch("homeassistant.components.knx.entity.time", clock),
        patch("xknx.devices.travelcalculator.time", clock),
    ):
        start = dt_util.utcnow() - timedelta(seconds=1)
        assert await async_setup_component(hass, "logbook", {})
        await knx.setup_integration(
            {
                "cover": {
                    "name": "test",
                    "move_long_address": "2/0/1",
                    "position_state_address": "2/0/4",
                    "travelling_time_down": 60,
                }
            },
            state_updater=False,
        )
        await knx.receive_response("2/0/4", (0,))
        await knx.receive_write("2/0/1", True, source="1.1.23")
        clock.time.return_value += 59.5
        await knx.receive_write("2/0/4", (255,), source="1.1.40")
        await async_wait_recording_done(hass)
        client = await hass_ws_client(hass)
        await client.send_json(
            {
                "id": 1,
                "type": "logbook/get_events",
                "start_time": start.isoformat(),
                "entity_ids": [COVER_ENTITY_ID],
            }
        )
        response = await client.receive_json()
        assert response["success"]
        entries = [
            entry for entry in response["result"] if entry.get("state") == "closed"
        ]
        assert len(entries) == 1, response
        assert entries[0]["context_name"] == "1.1.23"
        assert entries[0]["context_event_type"] == EVENT_KNX_STATE_CHANGED


@pytest.mark.parametrize("first_entity", ["cover.test", "light.test"])
async def test_shared_telegram_attribute_only_context(
    hass: HomeAssistant, knx: KNXTestKit, first_entity: str
) -> None:
    """Another entity's event must not attribute an attribute-only update."""
    await knx.setup_integration(
        {
            "cover": {
                "name": "test",
                "move_long_address": "2/0/1",
                "position_state_address": "1/1/3",
            },
            "light": {
                "name": "test",
                "address": "1/1/1",
                "brightness_address": "1/1/3",
            },
        },
        state_updater=False,
    )
    await knx.receive_response("1/1/3", (0,))
    await knx.receive_response("1/1/1", True)
    events = async_capture_events(hass, EVENT_KNX_STATE_CHANGED)
    devices = sorted(
        knx.xknx.devices.devices_by_group_address(GroupAddress("1/1/3")),
        key=lambda device: device.name != first_entity,
    )
    with patch.object(
        type(knx.xknx.devices), "devices_by_group_address", return_value=devices
    ):
        await knx.receive_write("1/1/3", (255,), source="1.1.23")
    assert len(events) == 1
    assert hass.states.get(COVER_ENTITY_ID).state == "closed"
    assert hass.states.get(COVER_ENTITY_ID).context is events[0].context
    light = hass.states.get(LIGHT_ENTITY_ID)
    assert light.state == "on"
    assert light.attributes["brightness"] == 255
    assert light.context is not events[0].context
    assert light.context.user_id is None
    assert light.context.parent_id is None
